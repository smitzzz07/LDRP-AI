"""Answer department directory queries using the locally stored official pages."""

import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from rag.performance import logger


PAGES = Path(__file__).resolve().parents[1] / "data" / "raw" / "website_pages.json"
CONTACTS = PAGES.with_name("ldrp_contacts.json")
DEPARTMENTS = {
    "/computer-3": "Computer Engineering",
    "/information-technology": "Information Technology",
    "/ec-department": "Electronics and Communication Engineering",
    "/civil-department": "Civil Engineering",
    "/electrical-department": "Electrical Engineering",
    "/mechanical": "Mechanical Engineering",
    "/science-humanities-department": "Science and Humanities",
    "/mba": "MBA",
    "/mca": "MCA",
}
_DIRECTORY = re.compile(r"\b(?:departments?|branches)\b", re.I)
_OVERVIEW_WORDS = frozenset((
    "a all about academic and are at available branch branches can college could department departments details different do "
    "does engineering give have i in information institute is itr ldrp list me of offered on overview "
    "please research see show technology tell the there what which you"
).split())


def is_department_overview(question):
    return bool(_DIRECTORY.search(question) and set(re.findall(r"[a-z0-9]+", question.lower())) <= _OVERVIEW_WORDS)


_CONTACT_WORDS = set((
    "a about all and at branch branches by call campus can college complete contact contacts could department departments "
    "detail details direct directory do each e email emails etc every extension extensions faculty fax find for from gandhinagar gather get give "
    "entire full head help hod how i in information institute is itr ldrp like list mail me mobile need no number numbers "
    "of offical official office offices on phone phones please pls program programs programme programmes public reach research "
    "share show specific technology telephone tell the their to want what where which who with would address "
    "be btech degree best main"
).split())
_CONTACT_REQUEST = re.compile(r"\b(?:address|call|contacts?|directory|emails?|extensions?|fax|mail|mobile|numbers?|phones?|reach|telephone)\b")
_ALL_CONTACTS = re.compile(r"\b(?:all|each|every)\b")
_FULL_DIRECTORY = re.compile(r"\b(?:directory|(?:complete|entire|full) contacts?)\b")
_BRANCH_LIST = re.compile(r"\b(?:branch(?:es)?|departments?|program(?:me)?s?)\b")


def _contact_query(question):
    question = question.casefold().replace("&", " and ")
    question = " ".join(re.findall(r"[a-z0-9]+", question))
    question = re.sub(r"\b(?:lfrp|l d r p)\b", "ldrp", question)
    question = re.sub(r"\b(?:contects?|contatc|contct)\b", "contact", question)
    question = re.sub(r"\b(?:e mail|e mails)\b", "email", question)
    question = re.sub(r"\b(m) ([cb]) a\b", r"\1\2a", question)
    question = re.sub(r"\bc s e\b", "cse", question)
    question = re.sub(r"\b(?:iniformation|infromation)\b", "information", question)
    question = re.sub(r"\bgether\b", "gather", question)
    question = re.sub(r"\bspecifi\b", "specific", question)
    question = re.sub(r"\b(?:b e|b tech)\b", "be", question)
    return re.sub(r"\bit (?=(?:contact|contacts|phone|email|number|address)\b)", "it branch ", question)


def institute_reference(question):
    query = _contact_query(question)
    words = set(query.split())
    name_words = set("what is the full form stand for of name ldrp itr does expanded expansion meaning and technology research".split())
    if "ldrp" in words and words <= name_words and re.search(r"\b(?:full form|stand for|expansion|expanded name|full name|meaning)\b", query):
        return (
            "**LDRP** stands for **Leelaben Dashrathbhai Ramdas Patel**. The institute’s full name is "
            "**Leelaben Dashrathbhai Ramdas Patel Institute of Technology and Research**.",
            [{"title": "AICTE institute listing", "source_type": "pdf", "page": 71,
              "url": "https://aicte.gov.in/sites/default/files/Shortlisted%20institutes%20for%20Website.pdf#page=71"}],
        )

    leadership_words = set(
        "a acting and at college current currently department director gandhinagar head hod in incharge "
        "institute is itr ldrp mca me name of person please present principal principle program programme "
        "tell the today what who s".split()
    )
    if words - leadership_words:
        return None
    mca = "mca" in words
    principal = bool({"principal", "principle"} & words)
    department_head = "hod" in words or "head" in words
    leadership_source = {"title": "LDRP-ITR Principal & Director", "source_type": "website",
                         "url": "https://www.ldrp.ac.in/administration/principal/index.html"}
    if mca and (principal or department_head):
        sources = [{"title": "LDRP-ITR MCA department", "source_type": "website",
                    "url": "https://ldrp.ac.in/mca/index.html"}]
        answer = (
            "If you mean the **Head of the MCA Department**, I couldn’t verify the current name from LDRP’s official MCA page. "
            "You can confirm with the department at **+91 9274750098** or **ldrpmca_admission@ldrp.ac.in**. [1]"
        )
        if principal:
            answer += "\n\nFor the institute-wide role, LDRP’s leadership page lists **Dr. Gargi Rajpara** as **Principal of LDRP-ITR**. [2]"
            sources.append(leadership_source)
        return answer, sources
    if "ldrp" in words and principal and not (department_head or "department" in words):
        return "LDRP’s official leadership page lists **Dr. Gargi Rajpara** as **Principal of LDRP-ITR**.", [leadership_source]
    return None


@lru_cache(maxsize=1)
def _contacts(version):
    with CONTACTS.open(encoding="utf-8") as file:
        directory = json.load(file)
    names = {
        alias: entry["name"]
        for entry in directory["branches"] + directory["offices"]
        for alias in entry["aliases"]
    }
    pattern = r"\b(?:" + "|".join(re.escape(alias) for alias in sorted(names, key=len, reverse=True)) + r")\b"
    return directory, names, re.compile(pattern)


def _contact_line(entry):
    channels = [f"**{entry[key]}**" for key in ("phone", "email") if entry.get(key)]
    direct = " · ".join(channels)
    if entry.get("label") and direct:
        direct = f"{entry['label']} ({direct})"
    if entry.get("extension"):
        extension = f"**ext. {entry['extension']}**"
        direct = f"{direct} · campus {extension}" if direct else f"Campus {extension}"
    return f"- **{entry['name']}** — {direct or entry.get('guidance') or 'Ask the campus switchboard for this office.'}"


def _sources(campus, intercom, entries):
    sources = [{"title": "LDRP-ITR official contact", "url": campus["url"], "source_type": "website"}]
    intercom_pages = set()
    for entry in entries:
        if entry.get("url"):
            sources.append({"title": f"{entry['name']} contact source", "url": entry["url"], "source_type": "website"})
        if entry.get("page"):
            intercom_pages.add(entry["page"])
    sources.extend({**intercom, "page": page, "source_type": "pdf"} for page in sorted(intercom_pages))
    return sources


def contact_directory(question):
    query = _contact_query(question)
    if not _CONTACT_REQUEST.search(query):
        return None
    try:
        stat = CONTACTS.stat()
        directory, names, aliases = _contacts((stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError) as error:
        logger.warning("contact_directory_unavailable kind=%s", type(error).__name__)
        return None
    if set(aliases.sub(" ", query).split()) - _CONTACT_WORDS:
        return None

    matched = {names[match[0]] for match in aliases.finditer(query)}
    branch_list = bool(_BRANCH_LIST.search(query))
    entire_directory = (
        bool(_ALL_CONTACTS.search(query)) and (not matched or branch_list)
    ) or (not matched and bool(_FULL_DIRECTORY.search(query)))
    if not matched and "ldrp" not in query.split() and not entire_directory:
        return None

    branches, offices = directory["branches"], directory["offices"]
    if entire_directory:
        selected = branches if branch_list else branches + offices
    else:
        selected = [entry for entry in branches if entry["name"] in matched]
        if selected:
            matched.discard("General admissions")
        if "Boys’ hostel" in matched and not re.search(r"\b(?:boys?|girls?)\b", query):
            matched.add("Girls’ hostel inquiries")
        selected.extend(entry for entry in offices if entry["name"] in matched)

    campus = directory["campus"]
    general = f"**LDRP-ITR switchboard** {campus['phone']} · **College email** {campus['email']}"
    if not selected:
        address = f"**Campus address** {campus['address']} · **Fax** {campus['fax']}"
        answer = f"Call LDRP-ITR at **{campus['phone']}** or email **{campus['email']}**.\n\n{address}"
    else:
        listing = "\n".join(_contact_line(entry) for entry in selected)
        answer = f"{listing}\n\n{general}"
        if entire_directory or "address" in query.split():
            answer += f"\n\n**Campus address** {campus['address']} · **Fax** {campus['fax']}"
        if any(entry.get("extension") for entry in selected):
            answer += "\n\nFor campus extensions, call the switchboard and ask to be connected. Extensions are from the September 2025 campus directory."
    return answer, _sources(campus, directory["intercom"], selected)


@lru_cache(maxsize=1)
def _official_pages(version):
    with PAGES.open(encoding="utf-8") as file:
        rows = json.load(file)
    sources = {}
    for row in rows:
        url = row.get("url") or ""
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in {"ldrp.ac.in", "www.ldrp.ac.in"}:
            continue
        path = parts.path.removesuffix("/index.html").rstrip("/")
        if name := DEPARTMENTS.get(path):
            sources[name] = {"title": name, "source_type": "website", "url": url}
    return tuple(sources[name] for name in DEPARTMENTS.values() if name in sources)


def department_overview():
    try:
        stat = PAGES.stat()
        pages = _official_pages((stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError) as error:
        logger.warning("department_directory_unavailable kind=%s", type(error).__name__)
        return None
    if not pages:
        return None
    names = "\n".join(f"- {page['title']}" for page in pages)
    return f"LDRP-ITR’s official website has these academic department and program pages:\n\n{names}", [
        dict(page) for page in pages
    ]
