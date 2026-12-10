import ast
import operator
import re
from dataclasses import dataclass
from fractions import Fraction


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
_IDENTITY = "I'm LDRP-AI. I can help with LDRP and KSV, academic questions, programming, writing, and public research."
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
    r"(?:what|when|where|how|who)\b.{0,35}\b(?:it|they|that|those|there)\b|"
    r"(?:explain|expand on|summarize) (?:your |the )?previous answer\b|"
    r"sem(?:ester)?\s*[1-8]\s*[?]?$|why\s*[?]?$)"
)
_SEMESTER = re.compile(r"\bsem(?:ester)?\s*(iv|iii|ii|i|[1-8])\b", re.I)
_TECHNICAL = re.compile(r"\b(?:code|python|javascript|java|sql|programming|algorithm|debug|api|react|database)\b", re.I)
_ACADEMIC = re.compile(r"\b(?:lecture|homework|assignment|syllabus|academic|theorem|exam|explain|tutorial|course)\b", re.I)
_REASONING = re.compile(r"\b(?:solve|calculate|prove|derive|reason through|step.by.step)\b", re.I)
_WRITING = re.compile(r"^(?:please\s+|(?:can|could|would) you\s+)?(?:write|draft|compose|rewrite|translate|brainstorm)\b", re.I)
_MULTI_SOURCE = re.compile(r"\b(?:compare|versus|vs|cross.check|research|multiple sources|with sources)\b", re.I)
_SENSITIVE = re.compile(
    r"\b(?:my|mine|our|password|otp|secret|roll number|student id|private|account)\b|"
    r"\b(?:api key|access token)\s*(?::|=|is\b)|"
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9]{12,}|AIza[A-Za-z0-9_-]{20,}|[\w.%+-]+@[\w.-]+\.[a-z]{2,})\b|"
    r"https?://\S*(?:[?&](?:token|key|signature|x-amz-[\w-]+)=|[^/\s]+:[^/\s]+@)|"
    r"\b(?:\+?91[ -]?)?[6-9][0-9]{9}\b", re.I,
)


@dataclass(frozen=True)
class QueryPlan:
    route: str
    task: str
    lookup: str
    current: bool
    follow_up: bool
    corroborate: bool
    private: bool


def sensitive(text):
    return bool(_SENSITIVE.search(text))


def select_history(messages, question):
    """Keep the most recent turns and add older, relevant turns from this conversation."""
    terms = {word for word in re.findall(r"[a-z0-9]+", question.lower()) if len(word) > 3}
    recent = list(messages[:4])
    if len(messages) <= 4 or not terms:
        return list(reversed(recent))
    for index in range(4, len(messages) - 1):
        answer, user = messages[index:index + 2]
        if answer[0] == "assistant" and user[0] == "user":
            overlap = terms & set(re.findall(r"[a-z0-9]+", user[1].lower()))
            if len(overlap) >= min(2, len(terms)):
                return [user, answer, *reversed(recent)]
    return list(reversed(recent))


def plan_query(question, history=(), *, follow_up=False, document_id=None, casual=False):
    follow_up = follow_up or is_follow_up(question)
    route = "casual" if casual else "pdf" if document_id else query_route(question)
    lookup = question
    previous = next((text for role, text in reversed(history) if role == "user"), "")
    if route == "general" and follow_up and previous and query_route(previous) == "institutional" and "previous answer" not in question.lower():
        route = "institutional"
        if _SEMESTER.search(question) and _SEMESTER.search(previous) and not _MULTI_SOURCE.search(question):
            lookup = _SEMESTER.sub(_SEMESTER.search(question).group(), previous)
        else:
            lookup = f"{previous}\nFollow-up: {question}"
    current = asks_for_current_information(question)
    corroborate = bool(_MULTI_SOURCE.search(question))
    if route in {"casual", "pdf", "institutional"}:
        task = route
    elif current or route == "web" or corroborate:
        task = "research"
    elif _WRITING.search(question):
        task = "writing"
    elif _REASONING.search(question):
        task = "reasoning"
    elif _TECHNICAL.search(question):
        task = "technical"
    elif _ACADEMIC.search(question):
        task = "academic"
    else:
        task = "general"
    return QueryPlan(route, task, lookup, current, follow_up, corroborate, sensitive(lookup))


_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
               ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow}


def arithmetic_answer(question):
    expression = re.sub(r"^(?:what is|calculate|compute|evaluate|solve)\s+", "", question.strip(), flags=re.I)
    expression = expression.rstrip(" ?=").replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    if not re.fullmatch(r"[\d.+*/%()\s-]{1,100}", expression) or not re.search(r"\d\s*[-+*/%]", expression):
        return None

    def value(node):
        if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
            return Fraction(str(node.value))
        if isinstance(node, ast.UnaryOp) and type(node.op) in {ast.USub, ast.UAdd}:
            return -value(node.operand) if isinstance(node.op, ast.USub) else value(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            left, right = value(node.left), value(node.right)
            if isinstance(node.op, ast.Pow) and (right.denominator != 1 or abs(right) > 20):
                raise ValueError
            result = _ARITHMETIC[type(node.op)](left, right)
            if max(result.numerator.bit_length(), result.denominator.bit_length()) > 1024:
                raise ValueError
            return result
        raise ValueError

    try:
        result = value(ast.parse(expression.strip(), mode="eval").body)
    except (SyntaxError, ValueError, OverflowError):
        return None
    except ZeroDivisionError:
        return "This expression is undefined because it divides by zero."
    decimal = f" (approximately **{float(result):.10g}**)" if result.denominator != 1 else ""
    return f"The result is **{result}**{decimal}."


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
