import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

import httpx
from anyio import fail_after
from bs4 import BeautifulSoup
from ddgs import DDGS

from rag.performance import logger, record


MAX_RESULTS = 5
logging.getLogger("ddgs").setLevel(logging.WARNING)
PM_PROFILE = "https://www.pmindia.gov.in/en/pms-profile/"
_PM_VERIFIED = date(2026, 12, 3)
_PM_QUERY = re.compile(
    r"(?:(?:who is|who's|name of|tell me the name of) (?:the )?)?(?:the )?"
    r"(?:current )?(?:prime minister of india|india(?:'s|’s) (?:current )?prime minister)(?: (?:now|today))?[?.!]*",
    re.I,
)
_PM_NAME = re.compile(r"\bShri ([A-Z][A-Za-z-]+(?: [A-Z][A-Za-z-]+){0,4}) was sworn[- ]in as India[’']s Prime Minister\b")
_STOP = set("a about an and are at did does for from how in is me of on please search tell the to was what when where which who why with".split())
_PLACEMENT_PAGE = "https://www.ldrp.ac.in/placement/index.html"
_COMPUTER_PAGE = "https://www.ldrp.ac.in/computer-3/index.html"


async def _official_page_text(client, url):
    try:
        with fail_after(4):
            async with client.stream("GET", url, follow_redirects=False) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 1_500_000:
                        return ""
        content = BeautifulSoup(bytes(body), "html.parser")
        return " ".join(" ".join(content.stripped_strings).split())
    except (httpx.HTTPError, TimeoutError) as error:
        logger.info("official_placement_fetch_failed kind=%s", type(error).__name__)
        return ""


async def official_placement_history(client):
    placement, computer = await asyncio.gather(
        _official_page_text(client, _PLACEMENT_PAGE),
        _official_page_text(client, _COMPUTER_PAGE),
    )
    reports, sources = [], []
    if example := re.search(r"\bplaced with (?:a )?package of (?:Rs\.?|₹)\s*([\d,]+)", computer, re.I):
        reports.append(f"The Computer Engineering department reports placements at **₹{example[1]}**. "
                       "Its page lists this as a placement example. [1]")
        sources.append({"title": "LDRP Computer Engineering placement example", "url": _COMPUTER_PAGE, "source_type": "web"})
    year = re.search(r"\bYear\s+(20\d{2})\s*[-–]\s*(20\d{2})\b", placement, re.I)
    average = re.search(r"\bAverage Package\s*([\d.]+)\s*LPA\b", placement, re.I)
    if year and average:
        reports.append(f"The Placement Cell reports an **average of ₹{average[1]} lakh per year** "
                       f"for **{year[1]}–{year[2]}**. [{len(sources) + 1}]")
        sources.append({"title": "LDRP Placement Cell report", "url": _PLACEMENT_PAGE, "source_type": "web"})
    if not reports:
        return None
    return "I couldn't verify LDRP-ITR’s all-time highest placement package from its published records.\n\n" + "\n\n".join(reports), sources


def search_web(query, max_results=MAX_RESULTS):
    """Retrieve a bounded set of distinct public sources."""
    client = DDGS(timeout=3)
    for backends in ("bing", "yahoo", "duckduckgo,brave,google"):
        try:
            results = client.text(
                query, region="wt-wt", safesearch="moderate", max_results=max_results,
                backend=backends,
            )
        except Exception as error:
            logger.info("web_search_attempt_failed backends=%s kind=%s", backends, type(error).__name__)
            continue
        if sources := normalize_results(results, max_results):
            return sources
    record("web_search_failed", True)
    return []


def normalize_results(results, max_results):
    sources = []
    seen = set()
    for result in results:
        url = result.get("href") or ""
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or url in seen:
            continue
        seen.add(url)
        sources.append({
            "title": (result.get("title") or parsed.netloc)[:160],
            "url": url,
            "snippet": (result.get("body") or "")[:650],
        })
        if len(sources) >= max_results:
            break
    return sources


def build_web_context(results):
    return "\n\n".join(
        f"[{idx}] {item['title']} ({item['url']})\n{item['snippet']}"
        for idx, item in enumerate(results, start=1)
    )


def source_cards(results):
    return [{"title": item["title"], "url": item["url"], "source_type": "web"} for item in results]


def browser_search(question):
    return {"title": "Search in your browser", "source_type": "web",
            "url": "https://www.google.com/search?" + urlencode({"q": question})}


def _terms(text):
    return set(re.findall(r"[a-z0-9]+", text.casefold())) - _STOP


def select_evidence_sentence(question, results):
    """Return one relevant sentence and the evidence record it came from."""
    terms = _terms(question)
    best = None
    for item in results:
        snippet = " ".join(item["snippet"].split())
        for sentence in re.split(r"(?<=[.!?])\s+", snippet):
            if not 20 <= len(sentence) <= 255 or not sentence.endswith(".") or sentence.endswith("..."):
                continue
            if len(re.findall(r"\b\d+\b", sentence)) >= max(4, len(sentence.split()) / 6):
                continue
            overlap = terms & _terms(sentence)
            if not overlap or len(overlap) < (len(terms) + 1) // 2:
                continue
            score = len(overlap), len(terms & _terms(item["title"]))
            if best is None or score > best[0]:
                best = score, sentence, item
    return (best[1], best[2]) if best else None


def short_web_answer(question, results):
    if selected := select_evidence_sentence(question, results):
        sentence, source = selected
        return sentence, source_cards([source])
    return None


async def official_officeholder(client, question):
    if not _PM_QUERY.fullmatch(" ".join(question.split())):
        return None
    sources = [{"title": "Prime Minister’s Office profile", "url": PM_PROFILE, "source_type": "web"}]
    try:
        with fail_after(3):
            response = await client.get(PM_PROFILE, follow_redirects=False)
            response.raise_for_status()
            profile = BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)
            if match := _PM_NAME.search(" ".join(profile.split())):
                return f"**{match[1]}** is the Prime Minister of India.", sources
    except (httpx.HTTPError, TimeoutError) as error:
        record("official_lookup_failed", True)
        logger.info("official_lookup_failed source=pmindia kind=%s", type(error).__name__)
        # The saved PMO fact expires if the live site remains unavailable.
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        if timedelta(0) <= today - _PM_VERIFIED <= timedelta(days=7):
            checked = f"{_PM_VERIFIED.day} {_PM_VERIFIED:%B %Y}"
            return f"As of {checked}, **Narendra Modi** was the Prime Minister of India.", sources
    return None
