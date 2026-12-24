"""Matching job companies against the ones a user blocked.

Matching is on the whole name, so blocking "Meta" leaves "Metabase" alone. Capitals,
punctuation and endings like "Inc." are ignored, since the boards write the same company
differently.
"""
import re

LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "llp", "lp", "ltd", "limited", "plc",
    "corp", "corporation", "co", "company",
}


def company_key(name: str | None) -> str:
    """The form names are compared in — "Meta Platforms, Inc." gives "meta platforms"."""
    # Dots and apostrophes go without leaving a gap, so "L.L.C." reads as "llc"
    text = re.sub(r"[.'’]", "", (name or "").casefold())
    words = re.sub(r"[\W_]+", " ", text).split()
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def blocked_keys(prefs: dict | None) -> set[str]:
    return {key for name in (prefs or {}).get("blocked_companies") or [] if (key := company_key(name))}
