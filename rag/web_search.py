import asyncio
import ipaddress
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
from anyio import fail_after
from bs4 import BeautifulSoup
from ddgs import DDGS

from rag.performance import logger, record
from rag.knowledge_sources import Crawler, INJECTION, SourceError, normalize_url, parse_html, parse_pdf


MAX_RESULTS = 5
BRAVE_SEARCH = "https://api.search.brave.com/res/v1/web/search"
WIKIMEDIA_SEARCH = "https://en.wikipedia.org/w/api.php"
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


class PublicPageCrawler(Crawler):
    max_bytes = 800_000

    def __init__(self, host):
        super().__init__(client=httpx.Client(trust_env=False, timeout=2.5), delay=0.5)
        self.host = host.removeprefix("www.")
        self.deadline = monotonic() + 5

    def normalize_url(self, value, *, robots=False):
        rows = normalize_results([{"href": value}], 1)
        parts = urlsplit(rows[0]["url"]) if rows else None
        if (parts is None or parts.scheme != "https" or parts.hostname.removeprefix("www.") != self.host
                or re.search(r"(?:%2[ef]|%5c|%25|\.{2}(?:/|$))|/(?:login|admin|cart|logout|signin)(?:[/.-]|$)|\.pdf$",
                             parts.path, re.I)):
            raise SourceError("unsupported_public_page")
        return parts.geturl()


def extract_public_page(query, item):
    crawler = PublicPageCrawler(urlsplit(item["url"]).hostname)
    try:
        url, body, kind, _ = crawler.fetch(item["url"])
        if not body or kind not in {"text/html", "application/xhtml+xml"}:
            return item
        document = parse_html(body, url)
        terms = _terms(query)
        passages = {
            text for heading, text, _, _ in document.sections
            if 55 <= len(text) <= 1100 and terms & _terms(text) and not INJECTION.search(f"{heading} {text}")
            and not re.search(r"accept (?:all )?cookies|cookie preferences|subscribe to our newsletter", text, re.I)
        }
        ranked = sorted(passages, key=lambda text: (-len(terms & _terms(text)), len(text), text))
        if not ranked:
            return item
        return {**item, "title": document.title, "url": url, "content": "\n\n".join(ranked[:3]),
                "published": document.published or item.get("published")}
    except (SourceError, httpx.HTTPError, ValueError) as exc:
        logger.info("public_page_unavailable reason=%s", str(exc) if isinstance(exc, SourceError) else type(exc).__name__)
        return item
    finally:
        crawler.close()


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


def _reference_search(query, limit):
    from rag.conversation import asks_for_current_information, query_route

    if query_route(query) != "general" or asks_for_current_information(query) or "site:" in query.lower():
        return []
    term = re.sub(r"^(?:what (?:is|are)|who (?:was|is)|define|explain|tell me about)\s+", "", query, flags=re.I).strip(" ?.!")
    if not term or len(term) > 120:
        return []
    response = httpx.get(WIKIMEDIA_SEARCH, timeout=4, headers={
        "User-Agent": os.getenv("LDRP_WIKIMEDIA_USER_AGENT") or "LDRP-AI/1.0 (educational reference assistant)",
    }, params={
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrsearch": term, "gsrnamespace": 0, "gsrlimit": min(limit, 4),
        "prop": "extracts|info", "inprop": "url", "exintro": 1, "explaintext": 1, "exsentences": 3,
        "exlimit": min(limit, 4),
    })
    response.raise_for_status()
    pages = sorted(response.json().get("query", {}).get("pages", []), key=lambda page: page.get("index", 100))
    return normalize_results([
        {"href": page["fullurl"], "title": page["title"], "body": page["extract"]}
        for page in pages if page.get("extract") and page.get("fullurl")
    ], limit)


def search_web(query, max_results=MAX_RESULTS):
    """Retrieve a bounded set of distinct public sources."""
    if key := os.getenv("BRAVE_SEARCH_API_KEY", "").strip():
        try:
            response = httpx.get(BRAVE_SEARCH, params={"q": query, "count": max_results},
                                 headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=4)
            response.raise_for_status()
            entries = response.json().get("web", {}).get("results", [])
            rows = normalize_results([
                {"href": item.get("url"), "title": item.get("title"), "body": item.get("description"),
                 "published": item.get("page_age")}
                for item in entries if isinstance(item, dict)
            ], max_results)
            if rows:
                record("search_provider", "brave")
                record("search_results", len(rows))
                return rows
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            logger.info("web_search_attempt_failed backend=brave_api kind=%s", type(error).__name__)
    if os.getenv("LDRP_WIKIMEDIA_SEARCH", "1") == "1":
        try:
            if rows := _reference_search(query, max_results):
                record("search_provider", "wikimedia")
                record("search_results", len(rows))
                return rows
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError) as error:
            logger.info("web_search_attempt_failed backend=wikimedia kind=%s", type(error).__name__)
    if os.getenv("LDRP_WEB_SEARCH_DDGS", "0") != "1":
        record("search_results", 0)
        return []

    client = DDGS(timeout=3)
    for backends in ("bing", "yahoo", "duckduckgo,brave"):
        try:
            results = client.text(
                query, region="wt-wt", safesearch="moderate", max_results=max_results,
                backend=backends,
            )
        except Exception as error:
            logger.info("web_search_attempt_failed backends=%s kind=%s", backends, type(error).__name__)
            continue
        if sources := normalize_results(results, max_results):
            record("search_provider", "ddgs")
            record("search_results", len(sources))
            return sources
    record("web_search_failed", True)
    return []


def normalize_results(results, max_results):
    sources = []
    seen = set()
    for result in results:
        url = result.get("href") or ""
        if not isinstance(url, str) or len(url) > 1800 or re.search(r"[\s\\]", url):
            continue
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            continue
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                or port not in {None, 80 if parsed.scheme == "http" else 443}):
            continue
        host = parsed.hostname.rstrip(".")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.endswith((".local", ".localhost", ".internal", ".test")):
                continue
        else:
            if not address.is_global or address.is_multicast:
                continue
        key = (parsed.hostname.removeprefix("www."), parsed.path.rstrip("/"), parsed.query)
        title = BeautifulSoup(str(result.get("title") or parsed.hostname), "html.parser").get_text(" ", strip=True)[:160]
        snippet = BeautifulSoup(str(result.get("body") or ""), "html.parser").get_text(" ", strip=True)[:650]
        if key in seen or INJECTION.search(f"{title} {snippet}"):
            continue
        seen.add(key)
        published = str(result.get("published") or "")[:10]
        sources.append({"title": title, "url": urlunsplit(parsed._replace(fragment="")), "snippet": snippet,
                        "retrieved_at": datetime.now(timezone.utc).isoformat(),
                        **({"published": published} if re.fullmatch(r"\d{4}-\d{2}-\d{2}", published) else {})})
        if len(sources) >= max_results:
            break
    return sources


def expand_official_results(question, results, crawler_factory=Crawler):
    """Read a bounded number of allowlisted pages/PDFs through the pinned, robots-aware crawler."""
    candidates = []
    expanded = list(results)
    attempted = set()
    terms = _terms(re.sub(r"https?://\S+", "", question))
    for match in re.finditer(r"https://[^\s<>]+", question):
        try:
            url = normalize_url(match.group().rstrip(".,);"))
        except SourceError:
            continue
        candidates.append((len(expanded), url))
        attempted.add(url)
        expanded.append(None)
        break
    for position, item in enumerate(results):
        try:
            url = normalize_url(item["url"])
        except SourceError:
            continue
        if url in attempted:
            continue
        attempted.add(url)
        candidates.append((position, url))
        if len(candidates) == 2:
            break
    if not candidates:
        return results
    crawler = crawler_factory()
    crawler.deadline = monotonic() + 4
    try:
        for position, url in candidates:
            try:
                landed, body, kind, _ = crawler.fetch(url)
                document = parse_pdf(body, landed) if kind == "application/pdf" else parse_html(body, landed)
            except (SourceError, httpx.HTTPError, ValueError, RuntimeError, TypeError):
                continue
            if INJECTION.search(document.title) or any(INJECTION.search(f"{h} {t}") for h, t, _, _ in document.sections):
                expanded[position] = None
                continue
            ranked = sorted(
                ((len(terms & _terms(text)), heading, text, page) for heading, text, page, _ in document.sections),
                key=lambda row: -row[0],
            )
            direct = position >= len(results)
            passages = [(h, t, p) for score, h, t, p in ranked if score >= min(2, len(terms))]
            if not passages and direct:
                passages = [(h, t, p) for _, h, t, p in ranked[:3]]
            if not passages or (not terms and not direct):
                continue
            page = passages[0][2]
            body = "\n".join(f"{heading}: {text[:620]}" for heading, text, number in passages[:6] if number == page)
            expanded[position] = {
                "title": document.title, "url": f"{landed}#page={page}" if page else landed,
                "snippet": "\n".join(text[:400] for _, text, number in passages[:3] if number == page)[:1100],
                "content": body[:2800], "source_type": "pdf" if page else "web",
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "published": document.published or ((results[position].get("published")) if not direct else None),
                **({"page": page} if page else {}),
            }
    finally:
        crawler.close()
    record("web_extractions", sum(bool(row and row.get("content")) for row in expanded))
    return [row for row in expanded if row]


def build_web_context(results):
    return "\n\n".join(
        f"[{idx}] {item['title']} ({item['url']})\n"
        f"Publication date: {item.get('published') or 'not available'}\n"
        f"{'Source excerpt' if item.get('content') else 'Search snippet'}: {item.get('content') or item['snippet']}"
        for idx, item in enumerate(results, start=1)
    )


def source_cards(results):
    return [
        {"title": item["title"], "url": item["url"], "source_type": item.get("source_type", "web"),
         **({"page": item["page"]} if item.get("page") else {}),
         **({"excerpt": item["snippet"][:450]} if item.get("snippet") else {}),
         **({"retrieved_at": item["retrieved_at"]} if item.get("retrieved_at") else {}),
         **({"published": item["published"]} if item.get("published") else {})}
        for item in results
    ]


def browser_search(question):
    return {"title": "Search in your browser", "source_type": "search",
            "url": "https://www.google.com/search?" + urlencode({"q": question})}


def _terms(text):
    return set(re.findall(r"[\w\u0900-\u0dff]+", text.casefold().replace("।", " "))) - _STOP


def select_evidence_sentence(question, results):
    """Return one relevant sentence and the evidence record it came from."""
    terms = _terms(question)
    best = None
    for item in results:
        snippet = " ".join(item["snippet"].split())
        for sentence in re.split(r"(?<=[.!?।])\s+", snippet):
            if not 20 <= len(sentence) <= 255 or not sentence.endswith((".", "।")) or sentence.endswith("..."):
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
    from rag.search_providers import markdown_text

    excerpts, sources, seen = [], [], set()
    for item in results:
        candidates = [{**item, "snippet": text} for text in (item.get("content") or item["snippet"]).split("\n\n")]
        if selected := select_evidence_sentence(question, candidates):
            sentence, _ = selected
            key = " ".join(sentence.casefold().split())
            if key in seen:
                continue
            seen.add(key)
            sources.append(item)
            excerpts.append(f"{markdown_text(sentence)} [{len(sources)}]")
            if len(sources) == 3:
                break
    return ("\n\n".join(excerpts), source_cards(sources)) if excerpts else None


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
