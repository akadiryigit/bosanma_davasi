"""Turkish-aware text normalization for full-text search.

Search must match "kardeş", "kardes" and "KARDEŞ" alike, so both the indexed
text and the query are folded to lowercase ASCII before going into FTS5.
"""
import re

_FOLD = str.maketrans({
    "ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
    "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c",
    "â": "a", "Â": "a", "î": "i", "Î": "i", "û": "u", "Û": "u",
    "ä": "a", "Ä": "a", "ß": "ss",
})
TOKEN = re.compile(r"[a-z0-9]+")


def normalize(text: str) -> str:
    return (text or "").translate(_FOLD).lower()


def fts_query(query: str, any_term: bool = False) -> str | None:
    """Build an FTS5 MATCH expression: every token as a prefix match."""
    tokens = TOKEN.findall(normalize(query))
    if not tokens:
        return None
    joiner = " OR " if any_term else " "
    return joiner.join(f'"{t}"*' for t in tokens)
