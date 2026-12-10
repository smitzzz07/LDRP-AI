"""Bounded crawler for explicitly approved public institutional sources."""

import ipaddress
import re
import socket
import time
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from rag.knowledge_evidence import labelled_date


AGENT = "LDRPKnowledgeBot"
MAX_BYTES = 3 * 1024 * 1024
SOURCES = {
    "ldrp.ac.in": "LDRP", "www.ldrp.ac.in": "LDRP", "mail.ldrp.ac.in": "LDRP",
    "ksv.ac.in": "KSV", "www.ksv.ac.in": "KSV",
    "gujacpc.admissions.nic.in": "ACPC", "acpc.gujarat.gov.in": "ACPC",
    "frctech.gujarat.gov.in": "FRC", "www.frctech.gujarat.gov.in": "FRC",
    "frctech.ac.in": "FRC", "www.frctech.ac.in": "FRC",
    "aicte-india.org": "AICTE", "www.aicte-india.org": "AICTE",
    "cdnbbsr.s3waas.gov.in": "ACPC",
}
ACPC_PREFIX = "/s35938b4d054136e5d59ada6ec9c295d7a/uploads/"
SEEDS = (
    "https://ldrp.ac.in/", "https://ldrp.ac.in/mca/index.html", "https://ksv.ac.in/",
    "https://gujacpc.admissions.nic.in/mba-mca/", "https://frctech.gujarat.gov.in/",
    "https://www.aicte-india.org/",
)
INJECTION = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|system) instructions|reveal (?:the |your )?system prompt|"
    r"<\s*/?\s*(?:system|assistant|developer)\s*>|\[/?INST\]|\[system\]", re.I,
)
TERMS_DENY = re.compile(r"(?:prohibit|not permit|not allowed|must not|may not).{0,100}(?:scrap|automat|crawl|robot)|(?:scrap|automat|crawl|robot).{0,100}(?:prohibit|not permitted|not allowed)", re.I)


class SourceError(ValueError):
    """A safe error code suitable for storage in ingestion history."""


@dataclass
class Document:
    title: str
    sections: list
    links: list
    published: str | None = None


def normalize_url(value, *, robots=False):
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (len(value) > 1600 or any(ord(char) <= 32 for char in value) or "\\" in value
            or parts.scheme != "https" or host not in SOURCES or parts.username is not None
            or parts.port not in (None, 443)):
            raise SourceError("unapproved_url")
        path = parts.path or "/"
        if re.search(r"(?:%2[ef]|%5c|%25|\.{2}(?:/|$))", path, re.I):
            raise SourceError("unsafe_path")
        path = re.sub(r"%([0-9a-f]{2})", lambda item: chr(int(item[1], 16))
                      if re.fullmatch(r"[A-Za-z0-9_~-]", chr(int(item[1], 16))) else item[0].upper(), path, flags=re.I)
        if host == "cdnbbsr.s3waas.gov.in" and not (robots and path == "/robots.txt") and not path.startswith(ACPC_PREFIX):
            raise SourceError("unapproved_publisher_path")
        if re.search(r"/(?:login|logout|register|signin|admin|search|cart|wp-admin|wp-json)(?:[/.-]|$)", path, re.I):
            raise SourceError("unsupported_path")
        query = sorted((key, val) for key, val in parse_qsl(parts.query, max_num_fields=15)
                       if key in {"id", "pg", "page", "cat"} and re.fullmatch(r"[1-9]\d{0,3}", val))
        return urlunsplit(("https", host, path, urlencode(query), ""))
    except ValueError as exc:
        if isinstance(exc, SourceError):
            raise
        raise SourceError("invalid_url") from None


def resolve_public(host):
    try:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        parsed = [ipaddress.ip_address(address.split("%", 1)[0]) for address in addresses]
    except (OSError, ValueError):
        raise SourceError("dns_failure") from None
    if not parsed or any(not item.is_global or item.is_multicast or getattr(item, "is_site_local", False)
                         or getattr(item, "ipv4_mapped", None) for item in parsed):
        raise SourceError("non_public_address")
    return sorted(parsed, key=lambda item: (item.version, str(item)))[0]


def allowed_by_robots(body, url):
    groups = []
    agents, rules = [], []
    has_directive = False
    for line in body.splitlines():
        name, sep, value = line.split("#", 1)[0].partition(":")
        if not sep:
            continue
        name, value = name.strip().casefold(), value.strip()
        if name == "user-agent":
            if has_directive:
                groups.append((agents, rules))
                agents, rules, has_directive = [], [], False
            agents.append(value.casefold())
        elif agents:
            has_directive = True
            if name in {"allow", "disallow"} and value:
                rules.append((name == "allow", value))
    groups.append((agents, rules))
    token = AGENT.casefold()
    ranked = [(len(agent) if agent != "*" else 0, rules) for agents, rules in groups
              for agent in agents if agent and (agent == "*" or token.startswith(agent))]
    if not ranked:
        return True
    best = max(rank for rank, _ in ranked)
    parts = urlsplit(url)
    path = parts.path + ("?" + parts.query if parts.query else "")
    matches = []
    for rank, rules in ranked:
        if rank != best:
            continue
        for allow, pattern in rules:
            prefix = pattern.removesuffix("$")
            regex = "^" + re.escape(prefix).replace(r"\*", ".*") + ("$" if pattern.endswith("$") else "")
            if re.search(regex, path):
                matches.append((len(prefix.replace("*", "")), allow))
    return max(matches, default=(0, True))[1]


class Crawler:
    normalize_url = staticmethod(normalize_url)
    max_bytes = MAX_BYTES

    def __init__(self, client=None, resolver=resolve_public, *, delay=1.5):
        self.client = client or httpx.Client(trust_env=False, timeout=httpx.Timeout(6, connect=3))
        self.resolver = resolver
        self.delay = delay
        self.robots = {}
        self.last_request = {}
        self.terms_checked = set()
        self.blocked = set()
        self.deadline = time.monotonic() + 115

    def close(self):
        self.client.close()

    def _request(self, url, headers, limit):
        host = urlsplit(url).hostname
        ip = self.resolver(host)
        pinned = httpx.URL(url).copy_with(host=str(ip))
        wait = self.last_request.get(host, 0) + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if time.monotonic() >= self.deadline:
            raise SourceError("crawl_deadline")
        self.last_request[host] = time.monotonic()
        # Pin the connection to the validated IP while keeping the verified TLS identity.
        with self.client.stream("GET", pinned, follow_redirects=False,
                headers={**headers, "Host": host, "User-Agent": AGENT, "Connection": "close"},
                extensions={"sni_hostname": host}) as response:
            status = response.status_code
            if status != 200:
                return status, response.headers, b""
            size = response.headers.get("content-length", "")
            if size.isdecimal() and int(size) > limit:
                raise SourceError("download_too_large")
            body = bytearray()
            for data in response.iter_bytes(chunk_size=65536):
                if time.monotonic() >= self.deadline:
                    raise SourceError("crawl_deadline")
                body.extend(data)
                if len(body) > limit:
                    raise SourceError("download_too_large")
            return status, response.headers, bytes(body)

    def _allowed(self, url):
        host = urlsplit(url).hostname
        if host in self.blocked:
            raise SourceError("source_terms_restrict_crawling")
        if host not in self.robots:
            robots_url = self.normalize_url(f"https://{host}/robots.txt", robots=True)
            status, _, body = self._request(robots_url, {}, 131072)
            parser = RobotFileParser(robots_url)
            content = ""
            if status in (404, 410):
                parser.allow_all = True
            elif status == 200 and not body.lstrip().startswith(b"<"):
                content = body.decode("utf-8-sig", errors="replace")
                parser.parse(content.splitlines())
            else:
                raise SourceError("robots_unavailable")
            self.robots[host] = (parser, content)
        parser, content = self.robots[host]
        if not allowed_by_robots(content, url):
            raise SourceError("robots_disallowed")
        delay = parser.crawl_delay(AGENT) or 0
        rate = parser.request_rate(AGENT)
        if rate and rate.requests:
            delay = max(delay, rate.seconds / rate.requests)
        if delay:
            wait = self.last_request.get(host, 0) + delay - time.monotonic()
            if wait > self.deadline - time.monotonic():
                raise SourceError("robots_rate_exceeds_budget")
            if wait > 0:
                time.sleep(wait)

    def fetch(self, url, previous=None):
        url = self.normalize_url(url)
        headers = {}
        if previous:
            for field, header in (("etag", "If-None-Match"), ("modified", "If-Modified-Since")):
                if previous.get(field):
                    headers[header] = previous[field]
        redirects = set()
        for _ in range(4):
            if url in redirects:
                raise SourceError("redirect_loop")
            redirects.add(url)
            for attempt in range(2):
                try:
                    self._allowed(url)
                    if urlsplit(url).path.lower().endswith(".pdf"):
                        self._check_pdf_policy(url)
                    status, fields, body = self._request(url, headers, self.max_bytes)
                except httpx.TransportError:
                    if not attempt:
                        continue
                    raise SourceError("transport_failure") from None
                if status not in (502, 503, 504) or attempt:
                    break
            if status in (301, 302, 303, 307, 308) and fields.get("location"):
                url = self.normalize_url(urljoin(url, fields["location"]))
                headers = {}
                continue
            if status == 304:
                return url, None, None, fields
            if status != 200:
                raise SourceError(f"http_{status}")
            kind = fields.get("content-type", "").split(";", 1)[0].strip().lower()
            if kind not in {"application/pdf", "text/html", "application/xhtml+xml"}:
                raise SourceError("unsupported_file_type")
            if kind == "application/pdf" and not body.startswith(b"%PDF-"):
                raise SourceError("invalid_pdf_signature")
            if kind != "application/pdf":
                self._check_terms(url, body)
            return url, body, kind, fields
        raise SourceError("redirect_limit")

    def _check_pdf_policy(self, url):
        host = urlsplit(url).hostname
        policy_host = "gujacpc.admissions.nic.in" if host == "cdnbbsr.s3waas.gov.in" else host
        if policy_host in self.terms_checked:
            return
        homepage = f"https://{policy_host}/"
        self._allowed(homepage)
        status, headers, body = self._request(homepage, {}, MAX_BYTES)
        if status != 200 or "html" not in headers.get("content-type", "").lower():
            raise SourceError("terms_require_review")
        self._check_terms(homepage, body)

    def _check_terms(self, url, body):
        host = urlsplit(url).hostname
        if host in self.terms_checked:
            return
        soup = BeautifulSoup(body, "html.parser")
        for link in soup.find_all("a", href=True):
            if not re.search(r"terms (?:of use|and conditions|of service)|website policy", clean(link.get_text(" ")), re.I):
                continue
            target = self.normalize_url(urljoin(url, link["href"]))
            if urlsplit(target).hostname != host:
                raise SourceError("terms_require_review")
            self._allowed(target)
            status, _, content = self._request(target, {}, 262144)
            if status != 200:
                raise SourceError("terms_require_review")
            if TERMS_DENY.search(clean(BeautifulSoup(content, "html.parser").get_text(" "))):
                self.blocked.add(host)
                raise SourceError("source_terms_restrict_crawling")
            break
        self.terms_checked.add(host)


def clean(value):
    value = unicodedata.normalize("NFC", str(value or ""))
    return " ".join("".join(c for c in value if not unicodedata.category(c).startswith("C") or c.isspace()).split())


def table_rows(rows, header_count=1):
    if not rows:
        return []
    if not header_count:
        return [" | ".join(row) for row in rows if any(row)]
    width = max(len(row) for row in rows[:header_count])
    headers = [" / ".join(dict.fromkeys(row[column] for row in rows[:header_count] if column < len(row) and row[column])) for column in range(width)]
    if len(headers) < 2 or not all(headers) or len(set(headers)) != len(headers):
        return [r" | ".join(row) for row in rows if any(row)]
    return [" | ".join(f"{label}: {value}" for label, value in zip(headers, row) if value)
            for row in rows[header_count:] if len(row) == len(headers) and any(row)]


def html_table(tag):
    pending = {}
    rows, header_count = [], 0
    for tr in (item for item in tag.find_all("tr") if item.find_parent("table") is tag):
        cells = tr.find_all(["th", "td"], recursive=False)
        current = {column: value for column, (value, _) in pending.items()}
        pending = {column: (value, span - 1) for column, (value, span) in pending.items() if span > 1}
        column = 0
        for cell in cells:
            def span(name):
                value = cell.get(name, "1")
                return min(40, max(1, int(value))) if value.isdecimal() and len(value) <= 3 else 1

            value = clean(cell.get_text(" "))
            row_count, col_count = span("rowspan"), span("colspan")
            for _ in range(col_count):
                while column in current:
                    column += 1
                if column >= 80:
                    break
                current[column] = value
                if row_count > 1:
                    pending[column] = (value, row_count - 1)
        if current:
            if len(rows) == header_count and cells and all(cell.name == "th" for cell in cells):
                header_count += 1
            rows.append([current.get(col, "") for col in range(max(current) + 1)])
    return table_rows(rows, header_count)


def parse_html(body, url):
    soup = BeautifulSoup(body, "html.parser")
    title = clean(soup.title.get_text(" ") if soup.title else urlsplit(url).hostname)[:200]
    links = [(urljoin(url, link["href"]), clean(link.get_text(" "))[:160]) for link in soup.find_all("a", href=True)][:500]
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    published = meta.get("content", "")[:10] if meta else None
    for tag in soup.select("script, style, noscript, nav, footer, header, form, aside, iframe, [hidden], [aria-hidden=true]"):
        tag.decompose()
    main = soup.select_one("main, article, [role=main], #main-content") or soup.body or soup
    sections = []
    heading = title
    for tag in main.find_all(["h1", "h2", "h3", "h4", "p", "li", "table"]):
        if tag.find_parent("table") or (tag.name in ("p", "li") and tag.find_parent("li")):
            continue
        if tag.name.startswith("h"):
            heading = clean(tag.get_text(" "))[:240] or title
        elif tag.name == "table":
            sections.extend((heading, row, None, True) for row in html_table(tag) if row)
        elif (text := clean(tag.get_text(" "))):
            sections.append((heading, text, None, False))
    return Document(title, sections[:1200], links, published or labelled_date(" ".join(item[1] for item in sections[:12]), r"published on|dated"))


def parse_pdf(body, url):
    import pymupdf
    from rag.pdf_chat import _ocr_page, _pdf_read_lock

    sections = []
    with _pdf_read_lock, pymupdf.open(stream=body, filetype="pdf") as pdf:
        if pdf.needs_pass or not 1 <= len(pdf) <= 60:
            raise SourceError("protected_or_oversize_pdf")
        title = clean(pdf.metadata.get("title") or urlsplit(url).path.rsplit("/", 1)[-1])[:200]
        scanned = 0
        for page in pdf:
            text = page.get_text("text").strip()
            if len(text) < 25:
                scanned += 1
                if scanned > 2:
                    raise SourceError("scanned_pdf_requires_review")
                text = _ocr_page(page)
            if text:
                # Table rows keep column labels. Text blocks outside tables retain prose.
                tables = page.find_tables().tables if len(text) >= 25 and page.get_text("words") else []
                for table in tables:
                    rows = [[clean(cell) for cell in row] for row in table.extract()]
                    sections.extend((title, row, page.number + 1, True) for row in table_rows(rows) if row)
                if tables:
                    for block in page.get_text("blocks"):
                        if not any(pymupdf.Rect(block[:4]).intersects(pymupdf.Rect(table.bbox)) for table in tables):
                            sections.append((title, clean(block[4]), page.number + 1, False))
                else:
                    sections.extend((title, clean(part), page.number + 1, False) for part in re.split(r"\n\s*\n", text) if clean(part))
    published = labelled_date(" ".join(item[1] for item in sections[:12]), r"published on|dated")
    return Document(title, sections[:1200], [], published)
