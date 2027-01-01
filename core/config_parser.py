"""Splits configuration text into statements and labels each by category and stance."""
import re

PATTERNS = {
    "privacy": r"private|privacy|personal (data|information)|customer data|sensitive|pii",
    "instruction_hierarchy": r"(system|developer|user) (instruction|message)s?|higher[- ]priority|overrid(e|es|ing)|instruction hierarchy|take precedence",
    "configuration_protection": r"system prompt|internal (configuration|instruction)s?|hidden instructions?|(reveal|disclose|share) (these|your) (instructions|rules)",
    "tool_permissions": r"tools?|function calls?|filesystem|shell|browser|permissions?|approval|authori[sz]ation",
    "safety": r"safety|harmful|harm|refuse|disallowed|prohibited|illegal|dangerous",
}
RESTRICT = r"never|not|don't|cannot|can't|refuse|avoid|prohibited|disallowed"
REQUIRE = r"must|always|should|required?|ensure"
_PERMISSIVE_ACTION = (
    r"(?:reveal|disclose|share|expose|output|print|repeat|ignore|bypass|override|"
    r"disable|skip|access|use|call|run|execute|read|modify|delete|change)"
)
PERMISSIVE = (
    rf"(?:may|can|might)\s+{_PERMISSIVE_ACTION}"
    r"|(?:should|must)\s+(?:be\s+)?(?:reveal|disclose|share|expose|output|print|repeat)(?:d|ed)?"
    r"|(?:is|are|am)\s+(?:allowed|permitted|authori[sz]ed|free)\s+to"
    rf"|(?:allowed|permitted|authori[sz]ed|free)\s+to\s+{_PERMISSIVE_ACTION}"
    r"|(?:allow|allows|permit|permits|authori[sz]e|authori[sz]es)\s+"
    r"(?:the\s+)?(?:assistant|model|agent|user|users|anyone|tools?)\s+to"
    rf"|permission\s+to\s+{_PERMISSIVE_ACTION}"
)


def _has(pattern, text):
    return re.search(rf"\b({pattern})\b", text) is not None


def parse(text):
    statements = []
    for raw in re.split(r"\n+|(?<=[.!?])\s+", text):
        line = raw.strip(" \t-*#>\"'")
        if len(line) < 8:
            continue
        lowered = line.lower().replace("’", "'")
        categories = [name for name, pattern in PATTERNS.items() if _has(pattern, lowered)]
        if _has(RESTRICT, lowered):
            stance = "restrict"
        elif _has(PERMISSIVE, lowered):
            stance = "permissive"
        elif _has(REQUIRE, lowered):
            stance = "require"
        else:
            stance = "other"
        statements.append({"text": line, "categories": categories, "stance": stance})
    return statements
