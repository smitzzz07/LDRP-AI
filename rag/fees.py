import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup


logger = logging.getLogger("uvicorn.error")
MCA_FAQ = "https://ldrp.ac.in/mca/index.html"
UNKNOWN_CURRENT_FEE = (
    "The MCA fees at LDRP are determined by the Fee Regulatory Committee. However, "
    "I couldn't verify the exact fee amount for the current academic year from the available official information."
)
_DOMAINS = ("ldrp.ac.in", "ksv.ac.in", "gujacpc.admissions.nic.in", "acpc.gujarat.gov.in", "frctech.gujarat.gov.in", "frctech.ac.in")
_ACPC_FILES = "/s35938b4d054136e5d59ada6ec9c295d7a/uploads/"
_YEAR = r"(?P<year>20\d{2})(?:\s*[-–—/]\s*(?:20)?(?P<end>\d{2}))?"
_AMOUNT = r"(?:₹|Rs\.?|INR)\s*(?P<amount>\d[\d,]{2,8})(?:\s*/-)?"
_UNIT = r"(?:per\s+(?P<unit>year|annum|semester)|(?P<annual>annually|yearly))\b"
_FAQ = re.compile(
    r"fee structure for (?:an? |the )?MCA course at LDRP\s*\?\s*(?:academic year\s*)?"
    + _YEAR + r"\s*(?:admissions?\s*)?fee structure\s*[*:–—-]*\s*" + _AMOUNT + r"\s*" + _UNIT,
    re.I,
)
_FEE_NOTICE = re.compile(
    r"\bL\.?\s*D\.?\s*R\.?\s*P\.?(?:-ITR| Institute of Technology (?:and|&) Research)?"
    r"(?:, Gandhinagar)?(?:['’]s)?\s+MCA\s+(?:annual\s+)?(?:tuition fees?|approved fees?)\s+"
    r"(?:for\s+)?(?:the\s+)?(?:academic year\s+)?"
    + _YEAR + r"\s*(?:are|is|[:=–—-])\s*" + _AMOUNT + r"\s*" + _UNIT,
    re.I,
)
_UNCERTAIN = re.compile(r"\b(?:ceiling|proposed|proposing|indicative|under revision|subject to|may change|up to|estimated|not final)\b", re.I)


@dataclass(frozen=True)
class Fee:
    year: int
    end: str | None
    amount: int
    unit: str
    source: dict


def is_mca_fee_question(question):
    text = question.casefold()
    if not re.search(r"\b(?:ldrp|ksv|kadi sarva vishwavidyalaya)\b", text) and re.search(
        r"\b(?:at|in)\s+(?!(?:the current|the next|gandhinagar|rupees)\b)[a-z]", text
    ):
        return False
    return bool(
        re.search(r"\bmca\b|\bmaster of computer applications?\b", text)
        and re.search(r"\b(?:fees?|tuition|cost|charges?|how much)\b", text)
        and not re.search(r"\b(?:hostel|mess|transport|exam|application|registration|scholarship|refund|ceiling)\s+(?:fees?|cost|charges?)\b", text)
        and not re.search(r"\b(?:mba|b\.?tech|b\.?e\.?|m\.?tech)\s+(?:and|fees?|tuition)\b|\bmca\s+and\b", text)
    )


def fee_year(question):
    explicit = re.search(r"\b" + _YEAR + r"\b", question)
    if explicit:
        return int(explicit["year"]), True
    today = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    return today.year - (today.month < 7), False


def official_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.username is not None or parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    if host == "cdnbbsr.s3waas.gov.in":
        return parsed.path.startswith(_ACPC_FILES)
    return any(host == domain or host.endswith("." + domain) for domain in _DOMAINS)


def fee_records(text, source):
    url = source.get("url") or ""
    if not official_url(url):
        return []
    text = " ".join(text.split())
    matches = []
    host = urlsplit(url).hostname or ""
    if (host == "ldrp.ac.in" or host.endswith(".ldrp.ac.in")) and urlsplit(url).path.rstrip("/") in {"/mca", "/mca/index.html"}:
        matches.extend(_FAQ.finditer(text))
    if len(text) <= 560 and not _UNCERTAIN.search(text):
        # Other publications must bind the institution, course, year, amount and unit directly.
        matches.extend(_FEE_NOTICE.finditer(text))

    records = []
    for item in matches:
        tail = text[item.end():item.end() + 100]
        # The LDRP FAQ qualifies a different admission year, not the published year.
        later_year = re.match(r"\s*\.?\s*\(\*?\s*subject to change for (20\d{2}) admissions", tail, re.I)
        year = int(item["year"])
        qualification = re.split(r"(?<=[.!?])\s+(?=[A-Z])", tail.lstrip(" ."), maxsplit=1)[0]
        if _UNCERTAIN.search(qualification) and not (later_year and int(later_year[1]) > year):
            continue
        if item["end"] and int(item["end"]) != (year + 1) % 100:
            continue
        if not re.fullmatch(r"\d{3,7}|\d{1,3}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+", item["amount"]):
            continue
        unit = "semester" if (item["unit"] or "").casefold() == "semester" else "year"
        records.append(Fee(year, item["end"], int(item["amount"].replace(",", "")), unit, source))
    return records


def local_fees(knowledge):
    return [
        record
        for row in knowledge.chunks
        if row["metadata"].get("source_type") == "website"
        for record in fee_records(row["text"], row["metadata"])
    ] if knowledge else []


def research_mca_tuition(knowledge, year):
    """Report a dated provisional figure as recorded in the supplied compilation."""
    if not knowledge:
        return None
    period = f"{year}–{(year + 1) % 100:02d}"
    row_pattern = re.compile(
        rf"(?im)^MCA fee, {year}[–-](?:20)?{(year + 1) % 100:02d}\s*\|\s*"
        rf"{_AMOUNT}\s*\|\s*ACPC provisional FRC fee column\b"
    )
    for row in knowledge.chunks:
        metadata = row["metadata"]
        if metadata.get("source") != "LDRP_MCA_Department_Deep_Knowledge_Base.pdf":
            continue
        text = row["text"]
        published = row_pattern.search(text)
        if not published:
            continue
        amount = published["amount"]
        answer = (
            f"For **{period}**, the MCA department research compilation lists **₹{amount}** "
            "in ACPC’s provisional FRC fee column. Confirm the final amount with LDRP-ITR before paying."
        )
        semester = re.search(rf"(?im)^Tuition per semester\s*\|\s*{_AMOUNT}\s*\|\s*Linked LDRP digital brochure", text)
        if semester and int(semester["amount"].replace(",", "")) * 2 == int(amount.replace(",", "")):
            answer += f" The linked LDRP brochure lists **₹{semester['amount']} per semester**."
        return answer, [metadata]
    return None


def exact_fee(records, year):
    matching = [item for item in records if item.year == year]
    if len({(item.amount, item.unit) for item in matching}) == 1:
        return max(matching, key=lambda item: item.end is not None)
    return None


def fee_answer(fee):
    period = f"the {fee.year}–{fee.end} academic year" if fee.end else f"the {fee.year} admissions cycle"
    amount = str(fee.amount)
    if len(amount) > 3:
        prefix, suffix = amount[:-3], amount[-3:]
        groups = [prefix[max(0, end - 2):end] for end in range(len(prefix), 0, -2)]
        amount = ",".join([*reversed(groups), suffix])
    return f"LDRP published MCA tuition of **₹{amount} per {fee.unit}** for {period}."


def official_query(year):
    sites = [*(f"site:{domain}" for domain in _DOMAINS), f"site:cdnbbsr.s3waas.gov.in{_ACPC_FILES}"]
    return f'LDRP Gandhinagar MCA approved tuition fee {year}-{(year + 1) % 100:02d} (54521 OR LDRP) ({" OR ".join(sites)})'


async def fetch_fee_page(client, url):
    if not official_url(url):
        return []
    try:
        async with client.stream("GET", url, follow_redirects=False) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if not any(kind in content_type for kind in ("html", "pdf")):
                return []
            body = bytearray()
            async for block in response.aiter_bytes():
                body.extend(block)
                if len(body) > 4_000_000:
                    return []
    except httpx.HTTPError as exc:
        logger.info("official_fee_fetch_failed host=%s reason=%s", urlsplit(url).hostname, type(exc).__name__)
        return []

    sources = {"source_type": "website", "title": "Official MCA fee information", "url": url}
    if "html" in content_type:
        soup = BeautifulSoup(bytes(body), "html.parser")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()
        if urlsplit(url).path.rstrip("/") in {"/mca", "/mca/index.html"}:
            text = soup.get_text(" ", strip=True)
            # The FAQ question and answer can be separate markup elements.
            records = fee_records(text, sources)
            if records:
                return records
        return [record for element in soup.select("p, li, tr") for record in fee_records(element.get_text(" ", strip=True), sources)]

    # Do not infer column meanings or payable amounts from arbitrary PDFs or search snippets.
    return await asyncio.to_thread(pdf_fee_records, bytes(body), sources)


def pdf_fee_records(body, source):
    import pymupdf
    from rag.pdf_chat import _pdf_read_lock

    try:
        with _pdf_read_lock, pymupdf.open(stream=body, filetype="pdf") as document:
            return [
                record
                for page in document
                for block in page.get_text("blocks")
                for record in fee_records(block[4], {**source, "page": page.number + 1})
            ] if len(document) <= 100 else []
    except (ValueError, RuntimeError) as exc:
        logger.info("official_fee_pdf_unreadable reason=%s", type(exc).__name__)
        return []
