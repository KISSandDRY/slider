"""Shared Regular & Fuzzy search matching with relevance scoring across GUI, TUI, and API."""

from __future__ import annotations

VALID_SEARCH_MODES: tuple[str, ...] = ("regular", "fuzzy")
_BOUNDARY_CHARS = frozenset(" -_./:[](@")


def normalize_search_mode(mode: str | None) -> str:
    """Normalize arbitrary user/query search mode string to ``'regular'`` or ``'fuzzy'``."""
    return "fuzzy" if (mode or "").strip().lower() == "fuzzy" else "regular"


def _score_token(token: str, text_l: str) -> int | None:
    """Score a single lowercased token against lowercased *text_l*, or ``None`` if unmatched."""
    idx = text_l.find(token)
    if idx != -1:
        score = 120 - min(40, idx)
        if idx == 0 or text_l[idx - 1] in _BOUNDARY_CHARS:
            score += 35
        return score

    pos = 0
    score = 0
    prev_idx = -2
    text_len = len(text_l)
    for ch in token:
        found = text_l.find(ch, pos)
        if found == -1:
            return None
        if found == prev_idx + 1:
            score += 16
        else:
            gap = found - pos
            score += max(1, 8 - min(7, gap))
        if found == 0 or text_l[found - 1] in _BOUNDARY_CHARS:
            score += 20
        prev_idx = found
        pos = found + 1
    # Mild preference for tighter/shorter targets when scores tie
    return score - min(20, text_len // 12)


def fuzzy_score(query: str, text: str) -> int | None:
    """Return a relevance score if all whitespace tokens fuzzy-match *text*, else ``None``."""
    q = query.strip().lower()
    if not q:
        return 0
    text_l = text.lower()
    total = 0
    for token in q.split():
        part = _score_token(token, text_l)
        if part is None:
            return None
        total += part
    return total


def matches_query(query: str, text: str, *, fuzzy: bool = False) -> tuple[bool, int]:
    """Return ``(matched, score)`` for *query* against *text* in regular or fuzzy mode."""
    q = query.strip().lower()
    if not q:
        return True, 0
    if not fuzzy:
        if q in text.lower():
            return True, 100
        return False, 0
    score = fuzzy_score(q, text)
    if score is None:
        return False, 0
    return True, score
