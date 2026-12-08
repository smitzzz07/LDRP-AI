import re


_GREETINGS = dict.fromkeys(
    ("hi", "hy", "hey", "hello", "hii", "hi there", "hey there", "hello there"),
    "Hi! What can I do for you today?",
) | {
    "good morning": "Good morning! How can I help?",
    "good afternoon": "Good afternoon! How can I help?",
    "good evening": "Good evening! How can I help?",
}

_THANKS = "You're welcome!"
_CHECK_IN = "I'm doing well, thanks for asking! How can I help?"
_IDENTITY = "I'm LDRP-AI, your assistant for questions about LDRP-ITR."
_FAREWELL = "Goodbye! Have a great day."
_CASUAL_REPLIES = {
    "thank you": _THANKS,
    "thanks": _THANKS,
    "thank you very much": _THANKS,
    "thanks for your help": _THANKS,
    "how are you": _CHECK_IN,
    "how are you doing": _CHECK_IN,
    "who are you": _IDENTITY,
    "what's your name": _IDENTITY,
    "what is your name": _IDENTITY,
    "goodbye": _FAREWELL,
    "good bye": _FAREWELL,
    "bye": _FAREWELL,
    "see you later": _FAREWELL,
}

_CLAUSE_SEPARATOR = re.compile(r"[,!.?:;–—]+\s*")
_INSTITUTION = re.compile(
    r"\b(?:ldrp|ksv|kadi sarva vishwavidyalaya|mysy|ddcw|cmss|intercom|"
    r"ncc|nss|triunfador|laksh|national cadet corps|national service scheme|"
    r"mca[ -]?\d+[a-z]?|mca (?:syllabus|department|course|programme|project)|wireless sensor networks|"
    r"software testing (?:credits?|& quality assurance)|credits?\b.{0,24}\bsoftware testing)\b"
)
_CURRENT = re.compile(
    r"\b(?:today|latest|currently|current|up[- ]to[- ]date|recent news|news|"
    r"right now|this (?:week|month|year)|weather|live score|stock price|"
    r"exchange rate|opening hours|(?:web|online) search|search (?:the web|online)|"
    r"look (?:it )?up|find (?:a )?(?:link|source)|with sources)\b|"
    r"\bwho (?:is|serves as) (?:the )?(?:prime minister|president|chief minister|governor|mayor)\b|https?://"
)
_EXPLICIT_WEB = re.compile(r"\b(?:search (?:the web|online)|(?:web|online) search|look (?:it )?up online)\b")
_CAMPUS_TOPIC = re.compile(
    r"\b(?:(?:mca|b\.?\s*tech|b\.?\s*e|mechanical|civil|electrical)\b.{0,45}"
    r"\b(?:semester|subjects?|credits?|fees?|hod|faculty|admissions?|syllabus|placements?)|"
    r"(?:semester|subjects?|credits?|fees?|hod|faculty|admissions?|syllabus|placements?)\b.{0,45}"
    r"\b(?:mca|b\.?\s*tech|b\.?\s*e|mechanical|civil|electrical))\b|"
    r"\b(?:campus (?:map|address|contact|activities|sports|clubs)|holiday (?:list|calendar)|department contact)\b|"
    r"\bholidays?\b.{0,32}\b20\d{2}\b"
)
_FOLLOW_UP = re.compile(
    r"^(?:and\b|what about\b|how about\b|tell me more\b|continue\b|"
    r"(?:what|when|where|how|who)\b.{0,35}\b(?:it|they|that|those|there)\b)"
)


def is_follow_up(question):
    return bool(_FOLLOW_UP.search(_normalize(question)))


def query_route(question):
    text = _normalize(question)
    if _EXPLICIT_WEB.search(text) or re.search(r"https?://", question, re.I):
        return "web"
    if _INSTITUTION.search(text) or _CAMPUS_TOPIC.search(text):
        return "institutional"
    if _CURRENT.search(text):
        return "web"
    return "general"


def asks_for_current_information(question):
    return bool(_CURRENT.search(_normalize(question)))


def _normalize(message: str) -> str:
    return " ".join(message.casefold().replace("’", "'").split()).rstrip(" .!?,:;")


def prepare_message(message: str) -> tuple[str, dict | None]:
    """Return the question to search for and an optional local chat response."""
    message = message.strip()
    parts = _CLAUSE_SEPARATOR.split(message, maxsplit=1)
    if len(parts) == 2 and _normalize(parts[0]) in _GREETINGS and _normalize(parts[1]):
        message = parts[1]

    normalized = _normalize(message)
    reply = _GREETINGS.get(normalized) or _CASUAL_REPLIES.get(normalized)
    if reply is None:
        for greeting in _GREETINGS:
            prefix = greeting + " "
            if normalized.startswith(prefix):
                reply = _CASUAL_REPLIES.get(normalized[len(prefix):])
                if reply is not None:
                    break

    if reply is None:
        if re.search(r"\bmca\b|\bmaster of computer applications?\b", normalized):
            message = re.sub(r"\b(?:fess|feses|feees)\b", "fees", message, flags=re.I)
        message = re.sub(r"\b(?:higest|highst)\b", "highest", message, flags=re.I)
        return message, None

    return message, {
        "answer": reply,
        "sources": [],
        "needs_web_search": False,
    }
