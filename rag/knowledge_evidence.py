"""Extract scoped evidence without asking a model to verify its own answers."""

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from rag.fees import fee_records, official_url


TOPICS = {
    "hostel": r"hostels?|mess fees?", "fees": r"fees?|tuition|how much does|cost",
    "faculty": r"hod|head of department|faculty|professors?|teaching staff",
    "eligibility": r"eligibility|eligible|qualifying|requirements",
    "admissions": r"admissions?|apply|entrance|counselling",
    "exams": r"exam(?:ination)?s?|time ?tables?",
    "calendar": r"calendars?|holidays?|term dates",
    "scholarship": r"scholarships?|mysy|cmss|ddcw",
    "placement": r"placements?|recruiters?|packages?",
    "syllabus": r"syllabus|curriculum|sem(?:ester)?|credits?|subjects?",
    "departments": r"departments?|branches",
    "courses": r"courses?|programmes?|programs?|approved intake",
    "infrastructure": r"laborator(?:y|ies)|labs?|library|infrastructure|facilities",
    "contact": r"contacts?|emails?|phones?|address|intercom",
    "regulations": r"regulations?|ordinances?|polic(?:y|ies)|rules",
    "activities": r"activities|clubs?|festivals?|events",
    "notices": r"announcements?|notices?|deadlines?|circulars?|important dates",
    "general": r"institute|university|established|about|overview",
    "hostel_fees": r"hostels?|mess charges?",
}
FRESHNESS_DAYS = dict.fromkeys(TOPICS, 180) | {
    "fees": 30, "admissions": 14, "eligibility": 30, "calendar": 14, "exams": 7,
    "faculty": 60, "placement": 120, "notices": 7, "scholarship": 30, "hostel": 60, "hostel_fees": 30,
}
DATED = {"fees", "hostel_fees", "admissions", "eligibility", "calendar", "exams", "placement", "notices"}
COURSES = {
    "MCA": r"mca|master of computer applications?", "MBA": r"mba|master of business administration",
    "BE": r"b\.?\s*e\.?|b\.?\s*tech|bachelor of engineering", "ME": r"m\.?\s*e\.?|m\.?\s*tech",
}
DEPARTMENTS = {
    "Computer Engineering": r"computer engineering|computer department|comp(?:uter)?\s+engg",
    "Information Technology": r"information technology|it department",
    "Mechanical Engineering": r"mechanical(?: engineering)?", "Civil Engineering": r"civil(?: engineering)?",
    "Electrical Engineering": r"electrical(?: engineering)?", "Electronics and Communication": r"electronics(?:\s+and\s+communication)?|ec department",
}
INSTITUTION = re.compile(r"\b(?:l\.?\s*d\.?\s*r\.?\s*p\.?|leelaben dasharathbhai ramdas patel|54521|kadi sarva vishwavidyalaya|ksv)\b", re.I)
ACADEMIC_YEAR = re.compile(r"\b(20\d{2})\s*[-–—/]\s*(?:20)?(\d{2})\b")
APPROXIMATE = re.compile(r"\b(?:ceiling|estimated|propos(?:ed|ing)|under revision|subject to (?:approval|change)|tentative|indicative|up to)\b", re.I)
MONEY = re.compile(r"(?:₹|\brs\.?|\binr)\s*([\d,]+)\s*(?:/-)?\s*(?:per\s+(year|annum|semester|month)|(?:annually|yearly)\b)", re.I)
HOSTEL_RATE = re.compile(
    r"\b(?:hostel(?:\s+(?:room|accommodation))?|room)\s+(?:fees?|charges?|rent)\b"
    r"(?:[ \t]+(?:for[ \t]+)?20\d{2}(?:[–—/-](?:20)?\d{2})?)?"
    r"(?:[ \t]+(?:is|are|of))?[ \t]*[:=–-]?[ \t]*" + MONEY.pattern, re.I,
)
NAME = re.compile(r"\b(?:dr\.?|prof(?:essor)?\.?)\s+((?:[A-Z][A-Za-z.]+\s+){0,4}[A-Z][A-Za-z.]+)")
PRIVATE = re.compile(r"\b(?:my|mine|password|private|otp|roll number|personal|transcript|account)\b|@", re.I)
MILESTONE = re.compile(r"\b(registration deadline|registration opens|application deadline|choice filling|fee payment deadline|semester commencement|exam start|vacation begins)\b[^.?!]{0,65}?\b(\d{1,2}[-/.]\d{1,2}[-/.]20\d{2})\b", re.I)


@dataclass(frozen=True)
class Gap:
    category: str
    institution: str = "LDRP"
    course: str | None = None
    department: str | None = None
    year: int | None = None
    current: bool = False


def match_any(pattern, text):
    return bool(re.search(r"\b(?:" + pattern + r")\b", text, re.I))


def choose(options, text):
    return next((key for key, pattern in options.items() if match_any(pattern, text)), None)


def academic_year():
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    return now.year - (now.month < 7)


def detect_gap(question):
    if PRIVATE.search(question):
        return None
    category = choose(TOPICS, question)
    if category == "hostel" and match_any(TOPICS["fees"], question):
        category = "hostel_fees"
    course = choose(COURSES, question) if category != "hostel_fees" else None
    department = choose(DEPARTMENTS, question) if category != "hostel_fees" else None
    institution = "KSV" if match_any(r"ksv|kadi sarva vishwavidyalaya", question) and not match_any(r"ldrp", question) else "LDRP"
    if not category or not (INSTITUTION.search(question) or (category != "general" and (course or department))
                            or category in {"calendar", "scholarship", "hostel", "hostel_fees"}
                            or category == "admissions" and match_any(r"admission procedure|admission process", question)):
        return None
    if not INSTITUTION.search(question) and match_any(r"at [a-z]+|in india", question) and not match_any(r"at gandhinagar", question):
        return None
    explicit = re.search(r"\b20\d{2}\b", question)
    recent = match_any(r"current|latest|today|this (?:academic )?year|upcoming|recent", question)
    if category == "placement" and not explicit and not recent and match_any(
        r"history|historical|historically|ever|all[- ]time|since (?:its )?(?:founding|establishment)", question
    ):
        return Gap(category, institution, course, department)
    active_year = academic_year() if category in DATED or recent else None
    year = int(explicit[0]) if explicit else active_year
    return Gap(category, institution, course, department, year,
               (recent or category in DATED) and (not explicit or year == active_year))


def freshness(category):
    default = FRESHNESS_DAYS[category]
    try:
        return min(730, max(1, int(os.getenv(f"LDRP_KB_FRESH_{category.upper()}_DAYS", default))))
    except ValueError:
        return default


def text_year(text):
    match = ACADEMIC_YEAR.search(text)
    if match and (int(match[1]) + 1) % 100 == int(match[2]):
        return int(match[1])
    return None


def labelled_date(text, label):
    match = re.search(r"\b(?:" + label + r")\s*[:–-]?\s*(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b", text, re.I)
    if match:
        try:
            return datetime(int(match[3]), int(match[2]), int(match[1])).date().isoformat()
        except ValueError:
            pass
    return None


def conflicting_claims(*groups):
    seen = {}
    for group in groups:
        for entry in group:
            if entry == "coverage":
                continue
            key, separator, value = entry.partition("=")
            if not separator:
                key, value = "primary", entry
            if key in seen and seen[key] != value:
                return True
            seen[key] = value
    return False


def facts(gap, text, metadata, *, ingest=False):
    """Return scope-bound fact signatures. Empty means coverage is insufficient."""
    material = f"{metadata.get('title') or ''} {text}"
    category = gap.category
    if not match_any(TOPICS[category], material):
        return set()
    if gap.course and not match_any(COURSES[gap.course], material):
        return set()
    if gap.department and not match_any(DEPARTMENTS[gap.department], material):
        return set()
    if metadata.get("institution") and metadata["institution"] != gap.institution:
        return set()
    if gap.institution == "KSV" and not (metadata.get("institution") == "KSV" or match_any(r"ksv|kadi sarva vishwavidyalaya", material)):
        return set()
    verified_at = metadata.get("last_verified_at")
    if not ingest and metadata.get("verification_status") == "verified" and (gap.current or not gap.year):
        if not verified_at or datetime.now(timezone.utc).timestamp() - verified_at > freshness(category) * 86400:
            return set()
    if category == "fees" and gap.course == "MCA" and gap.institution == "LDRP":
        verified = fee_records(text, {**metadata, "url": metadata.get("url") or metadata.get("source_url")})
        return {f"{item.amount}:{item.unit}" for item in verified if gap.year in (None, item.year)}

    year = metadata.get("academic_year") or text_year(material)
    if gap.year and year != gap.year:
        return set()
    if not ingest and gap.current:
        if not verified_at or datetime.now(timezone.utc).timestamp() - verified_at > freshness(category) * 86400:
            return set()
    if category in {"fees", "hostel_fees"}:
        if APPROXIMATE.search(text) or not (metadata.get("verification_status") == "verified" or official_url(metadata.get("url") or "")):
            return set()
        if category == "fees" and (not gap.course or len([code for code, pattern in COURSES.items() if match_any(pattern, text)]) > 1):
            return set()
        rates = HOSTEL_RATE if category == "hostel_fees" else MONEY
        return {f"{int(amount.replace(',', ''))}:{(unit or 'year').lower().replace('annum', 'year')}"
                for amount, unit in rates.findall(text) if len(amount.replace(',', '')) in range(3, 8)}
    if category == "faculty":
        if not match_any(r"hod|head of (?:the )?department|department head", text):
            return set()
        return {name.strip().casefold() for name in NAME.findall(text)}
    checks = {
        "admissions": r"apply|registration|application form|choice filling|counselling|merit list",
        "eligibility": r"qualifying|minimum|marks|recognized|bachelor|graduation|\d+\s*%",
        "calendar": r"commenc|vacation|semester starts?|holiday|working days?",
        "exams": r"time ?table|schedule|\b(?:morning|afternoon|theory|practical)\b",
        "scholarship": r"application|merit|income|criteria|portal|eligib|mysy|cmss|ddcw",
        "placement": r"placed|recruited|lpa|lakh|package|placement rate",
        "hostel": r"room|mess|accommodation|capacity|fee|facilit",
        "syllabus": r"\b(?:credits?|elective|subject|module|unit)\b|\b(?:MCA|MBA)-\d",
        "contact": r"[\w.+-]+@(?:[\w-]+\.)+[a-z]+|(?:\+91[- ]?)?\d[-\d ]{7,}\d",
    }
    if category in checks and not re.search(checks[category], text, re.I):
        return set()
    if category in {"calendar", "exams", "notices"} and not re.search(
        r"\b\d{1,2}[-/.]\d{1,2}[-/.]20\d{2}\b|\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", text, re.I
    ):
        return set()
    if category in {"admissions", "calendar", "exams", "notices"}:
        milestones = set()
        for name, day in MILESTONE.findall(text):
            value = labelled_date("date " + day, "date")
            if value:
                milestones.add(f"{name.casefold()}={value}")
        if milestones:
            return milestones
    return {"coverage"} if len(text.split()) >= 7 else set()


def sufficient(gap, rows):
    signatures = set()
    for row in rows:
        signatures.update(facts(gap, row["text"], row["metadata"]))
    return bool(signatures) and not conflicting_claims(signatures)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def structure_chunks(sections, count, target=384, overlap=64):
    if not 0 <= overlap < target:
        raise ValueError("Invalid chunk sizing")
    grouped = []
    previous_key = None
    for heading, text, page, row in sections:
        key = heading, page
        if previous_key != key:
            grouped.append((key, []))
            previous_key = key
        if row:
            grouped[-1][1].append(text)
        else:
            grouped[-1][1].extend(part.strip() for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", text) if part.strip())

    seen = set()
    for (heading, page), units in grouped:
        current = []
        for unit in units:
            if not 0 < count(unit) <= target:
                continue
            template = lambda values: heading + "\n" + "\n".join(values)
            if current and count(template([*current, unit])) > target:
                content = template(current)
                key = digest(content)
                if key not in seen:
                    seen.add(key)
                    yield content, page
                retained = []
                for old in reversed(current):
                    if count("\n".join([old, *retained])) > overlap:
                        break
                    retained.insert(0, old)
                current = retained if count(template([*retained, unit])) <= target else []
            current.append(unit)
        if current:
            content = heading + "\n" + "\n".join(current)
            if digest(content) not in seen:
                seen.add(digest(content))
                yield content, page
