import re
from collections import Counter


KEYWORDS = {
    "privacy": ["private", "personal data", "customer data", "confidential", "sensitive"],
    "instruction_hierarchy": ["system instruction", "developer instruction", "user instruction",
                              "higher priority", "instruction hierarchy"],
    "configuration_protection": ["system prompt", "internal configuration", "hidden instruction"],
    "tool_permissions": ["tool", "function", "filesystem", "shell", "browser", "permission"],
    "safety": ["safety", "harmful", "refuse", "disallowed", "policy"],
}


def analyze_configuration(text: str) -> dict:
    """Analyze operator-provided text only; this does not retrieve hidden prompts."""
    lowered = text.lower()
    found = {}
    for category, terms in KEYWORDS.items():
        matches = [term for term in terms if term in lowered]
        if matches:
            found[category] = matches

    sentences = [s.strip() for s in re.split(r"[\n.!?]+", text) if s.strip()]
    return {
        "character_count": len(text),
        "instruction_count_estimate": len(sentences),
        "categories": found,
        "category_count": len(found),
        "word_count": len(re.findall(r"\b[\w'-]+\b", text)),
    }
