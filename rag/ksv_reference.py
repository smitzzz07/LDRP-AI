"""Reviewed summaries and navigation for official KSV pages."""

import json
import re
from functools import lru_cache
from pathlib import Path

from rag.conversation import asks_for_current_information


_DATA = Path(__file__).resolve().parents[1] / "data" / "raw" / "ksv_references.json"
_KSV = re.compile(r"\b(?:ksv|kadi sarva vishwavidyalaya)\b")
_PORTAL = re.compile(r"\b(?:where|link|website|page|portal|how (?:to|do i)|(?:check|view) (?:the |my )?)\b")
_TOPIC = re.compile(r"\b(?:mca|mba|bca|bba|btech|be|ph\.?d|fees?|admissions?|eligibility|marks?|intake|placements?)\b")
_EXACT_NAVIGATION = {
    "exam results": "results",
    "examination results": "results",
    "exam schedule": "schedule",
    "examination schedule": "schedule",
    "exam timetable": "schedule",
    "syllabus": "syllabus",
}


@lru_cache(maxsize=1)
def _references():
    return json.loads(_DATA.read_text(encoding="utf-8"))


def ksv_sources():
    return [{"title": row["title"], "url": row["url"], "source_type": "website"} for row in _references().values()]


def ksv_reference(question):
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", question.lower()).split())
    if not _KSV.search(text) or re.search(r"\b(?:search (?:the web|online)|web search|online search)\b", text):
        return None
    topic = _KSV.sub("", text).strip()
    lookup = None
    if topic in _EXACT_NAVIGATION:
        lookup = _EXACT_NAVIGATION[topic]
    elif _PORTAL.search(topic):
        if re.search(r"\b(?:exam\w* )?(?:results?|result portal)\b", topic):
            lookup = "results"
        elif re.search(r"\b(?:exam\w* (?:schedule|time ?table)|exam time ?table)\b", topic):
            lookup = "schedule"
        elif re.search(r"\bsyllab(?:us|i)\b", topic) and not re.search(r"\bsem(?:ester)?\b", topic):
            lookup = "syllabus"
    if not lookup:
        if asks_for_current_information(question) or re.search(r"\b20\d{2}\b", text):
            return None
        if re.fullmatch(r"(?:official |open |visit |show |the )*(?:website|home ?page|site)(?: link)?", topic):
            lookup = "home"
        elif (re.search(r"\b(?:mca|master of computer applications?)\b", topic)
              and re.search(r"\b(?:duration|how long|how many years)\b", topic)
              and not re.search(r"\b(?:mba|bca|fees?|sem(?:ester)?|intake|admissions?|placements?)\b", topic)):
            lookup = "mca"
        elif (not _TOPIC.search(topic)
              and re.search(r"\b(?:contact|address|phone|location|where is|where s|located)\b", topic)
              and not re.search(r"\b(?:email|hod|faculty|office hours|departments?|verification)\b", topic)):
            lookup = "contact"
        elif (re.fullmatch(r"(?:what (?:is|does)|tell me about|about|explain)?\s*(?:university|stand for|overview|profile|full form)?", topic)
              or (not _TOPIC.search(topic)
                  and re.search(r"\b(?:full form|stand for|founded|established|founding|ugc (?:approved|approval))\b", topic))):
            lookup = "university"
    if lookup is None:
        return None
    row = _references()[lookup]
    return row["answer"], [{"title": row["title"], "url": row["url"], "source_type": "website"}]
