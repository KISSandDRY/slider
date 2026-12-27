"""Shared Regular & FZF-style Fuzzy search matching with positions and relevance scoring."""

from __future__ import annotations

import re

VALID_SEARCH_MODES: tuple[str, ...] = ("regular", "fuzzy")
_BOUNDARY_CHARS = frozenset(" -_./:[](@\\")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-]+")

# Smart word-aware FZF scoring weights
_SCORE_MATCH = 16
_SCORE_GAP_START = -3
_SCORE_GAP_EXT = -1
_BONUS_BOUNDARY = 8
_BONUS_CAMEL = 7
_BONUS_CONSECUTIVE = 8
_BONUS_FIRST_MULT = 2


def normalize_search_mode(mode: str | None) -> str:
    """Normalize arbitrary user/query search mode string to ``'regular'`` or ``'fuzzy'``."""
    return "fuzzy" if (mode or "").strip().lower() == "fuzzy" else "regular"


def _char_bonus(text: str, idx: int) -> int:
    if idx <= 0:
        return _BONUS_BOUNDARY
    prev = text[idx - 1]
    if prev in _BOUNDARY_CHARS:
        return _BONUS_BOUNDARY
    cur = text[idx]
    if prev.islower() and cur.isupper():
        return _BONUS_CAMEL
    return 0


def _dp_row_step(
    pi: str,
    start_j: int,
    t_l: str,
    bonuses: list[int],
    prev_match: list[int],
    prev_best: list[int],
    prev_best_idx: list[int],
    row_parent: list[int],
) -> tuple[list[int], list[int], list[int]]:
    t_len = len(t_l)
    neg_inf = -(10**9)
    cur_match = [neg_inf] * t_len
    cur_best = [neg_inf] * t_len
    cur_best_idx = [-1] * t_len
    best_so_far = neg_inf
    best_j = -1
    for j in range(start_j, t_len):
        if t_l[j] == pi:
            b = bonuses[j]
            best_sc = neg_inf
            best_prev = -1
            if prev_match[j - 1] > neg_inf // 2:
                sc_c = prev_match[j - 1] + _SCORE_MATCH + max(b, _BONUS_CONSECUTIVE)
                if sc_c > best_sc:
                    best_sc = sc_c
                    best_prev = j - 1
            if j >= 2 and prev_best[j - 2] > neg_inf // 2:
                pj = prev_best_idx[j - 2]
                gap = j - pj - 1
                gap_pen = _SCORE_GAP_START + _SCORE_GAP_EXT * max(0, gap - 1)
                sc_g = prev_best[j - 2] + _SCORE_MATCH + b + gap_pen
                if sc_g > best_sc:
                    best_sc = sc_g
                    best_prev = pj
            cur_match[j] = best_sc
            row_parent[j] = best_prev
            if best_sc > best_so_far:
                best_so_far = best_sc
                best_j = j
        cur_best[j] = best_so_far
        cur_best_idx[j] = best_j
    return cur_match, cur_best, cur_best_idx


def _dp_align_segment(p_l: str, text: str) -> tuple[int, list[int]] | None:
    """Run FZF DP alignment of lowercased *p_l* inside a bounded *text* segment."""
    p_len = len(p_l)
    t_len = len(text)
    if p_len == 0:
        return 0, []
    if p_len > t_len:
        return None
    t_l = text.lower()
    pos = 0
    for ch in p_l:
        found = t_l.find(ch, pos)
        if found == -1:
            return None
        pos = found + 1
    if p_len * t_len > 16000:
        return None

    bonuses = [_char_bonus(text, j) for j in range(t_len)]
    neg_inf = -(10**9)
    prev_match = [neg_inf] * t_len
    prev_best = [neg_inf] * t_len
    prev_best_idx = [-1] * t_len
    parent: list[list[int]] = [[-1] * t_len for _ in range(p_len)]

    best_so_far = neg_inf
    best_j = -1
    p0 = p_l[0]
    for j in range(t_len):
        if t_l[j] == p0:
            sc = _SCORE_MATCH + bonuses[j] * _BONUS_FIRST_MULT
            prev_match[j] = sc
            if sc > best_so_far:
                best_so_far = sc
                best_j = j
        prev_best[j] = best_so_far
        prev_best_idx[j] = best_j

    for i in range(1, p_len):
        prev_match, prev_best, prev_best_idx = _dp_row_step(
            p_l[i], i, t_l, bonuses, prev_match, prev_best, prev_best_idx, parent[i]
        )

    end_j = prev_best_idx[-1]
    final_score = prev_best[-1]
    if end_j < 0 or final_score <= neg_inf // 2:
        return None

    positions = [0] * p_len
    cur = end_j
    for i in range(p_len - 1, -1, -1):
        positions[i] = cur
        cur = parent[i][cur]
    return final_score, positions


def _is_tight_token_match(p_len: int, text: str, positions: list[int]) -> bool:
    """Ensure an intra-token fuzzy match is tight (abbreviation/typo), not random scatter."""
    if p_len <= 1:
        return True
    span = positions[-1] - positions[0] + 1
    if span == p_len:
        return True
    all_runs_on_boundaries = True
    for k, idx in enumerate(positions):
        is_cont = k > 0 and idx == positions[k - 1] + 1
        if not is_cont and _char_bonus(text, idx) == 0:
            all_runs_on_boundaries = False
        if k > 0:
            gap = idx - positions[k - 1] - 1
            if gap > 3 and _char_bonus(text, idx) == 0:
                return False
    if all_runs_on_boundaries:
        return span <= max(p_len * 3 + 4, 14)
    if p_len == 2:
        return span <= 4
    if p_len == 3:
        return span <= 6
    return span <= max(p_len * 2 + 4, 12)


def _boundary_acronym_align(p_l: str, text: str, t_l: str) -> tuple[int, list[int]] | None:
    """Match *p_l* across word/camelCase initials (e.g. ``ws`` -> ``WebSocket``, ``ar`` -> ``admin routes``)."""
    p_len = len(p_l)
    if p_len < 2 or p_len > 12:
        return None
    t_len = len(text)
    boundary_indices = [j for j in range(t_len) if _char_bonus(text, j) > 0]
    if len(boundary_indices) < p_len:
        return None

    # Find shortest window of boundary characters matching p_l in order
    best: tuple[int, list[int]] | None = None
    for start_idx, b_pos in enumerate(boundary_indices):
        if t_l[b_pos] != p_l[0]:
            continue
        matched = [b_pos]
        bi = start_idx + 1
        for pi in range(1, p_len):
            ch = p_l[pi]
            # Prefer immediate next char if it continues the current word prefix, else next boundary
            prev_p = matched[-1]
            if prev_p + 1 < t_len and t_l[prev_p + 1] == ch and _char_bonus(text, prev_p + 1) == 0:
                matched.append(prev_p + 1)
                while bi < len(boundary_indices) and boundary_indices[bi] <= prev_p + 1:
                    bi += 1
                continue
            found_b = -1
            while bi < len(boundary_indices):
                cand = boundary_indices[bi]
                bi += 1
                if cand - prev_p > 22:
                    break
                if t_l[cand] == ch:
                    found_b = cand
                    break
            if found_b < 0:
                matched = []
                break
            matched.append(found_b)
        if len(matched) == p_len:
            span = matched[-1] - matched[0] + 1
            if span <= max(p_len * 14, 24):
                sc = p_len * (_SCORE_MATCH + _BONUS_BOUNDARY) - min(24, span - p_len)
                if best is None or sc > best[0]:
                    best = (sc, matched)
    return best


def _fuzzy_align(pattern: str, text: str) -> tuple[int, list[int]] | None:
    """Find highest-scoring word-aware FZF alignment of *pattern* inside *text*."""
    p_len = len(pattern)
    t_len = len(text)
    if p_len == 0:
        return 0, []
    if p_len > t_len:
        return None
    p_l = pattern.lower()
    t_l = text.lower()

    # Tier 1: Contiguous case-insensitive substring (pick best boundary-aligned occurrence)
    sub_idx = t_l.find(p_l)
    if sub_idx != -1:
        best_sub: tuple[int, int] | None = None
        scan = sub_idx
        while scan != -1:
            b = _char_bonus(text, scan)
            end_b = (
                _BONUS_BOUNDARY
                if (scan + p_len >= t_len or text[scan + p_len] in _BOUNDARY_CHARS)
                else 0
            )
            sc = 120 + p_len * (_SCORE_MATCH + _BONUS_CONSECUTIVE) + b * 3 + end_b - min(12, scan // 16)
            if best_sub is None or sc > best_sub[0]:
                best_sub = (sc, scan)
            scan = t_l.find(p_l, scan + 1)
        assert best_sub is not None
        pos_start = best_sub[1]
        return best_sub[0], list(range(pos_start, pos_start + p_len))

    # Tier 2: Tight word/identifier-scoped fuzzy match (catches typos & abbreviations inside a word)
    best_tok: tuple[int, list[int]] | None = None
    for m in _TOKEN_RE.finditer(text):
        seg = m.group(0)
        if len(seg) < p_len:
            continue
        aligned = _dp_align_segment(p_l, seg)
        if aligned is None:
            continue
        seg_sc, seg_pos = aligned
        if not _is_tight_token_match(p_len, seg, seg_pos):
            continue
        offset = m.start()
        global_pos = [offset + idx for idx in seg_pos]
        span = seg_pos[-1] - seg_pos[0] + 1
        sc = seg_sc + 40 - min(20, max(0, span - p_len) * 2) - min(10, offset // 24)
        if best_tok is None or sc > best_tok[0]:
            best_tok = (sc, global_pos)
    if best_tok is not None:
        return best_tok

    # Tier 3: Word-initial / camelCase acronym match (never matches scattered mid-word letters)
    return _boundary_acronym_align(p_l, text, t_l)


def _match_atom(atom: str, text: str, text_l: str) -> tuple[bool, int, list[int]]:
    """Evaluate a single FZF extended-search atom against *text*."""
    if not atom:
        return True, 0, []
    negated = False
    if atom.startswith("!") and len(atom) > 1:
        negated = True
        atom = atom[1:]

    exact = False
    if atom.startswith("'") and len(atom) > 1:
        exact = True
        atom = atom[1:]

    anchor_start = False
    if atom.startswith("^") and len(atom) > 1:
        anchor_start = True
        atom = atom[1:]

    anchor_end = False
    if atom.endswith("$") and len(atom) > 1:
        anchor_end = True
        atom = atom[:-1]

    atom_l = atom.lower()
    matched = False
    score = 0
    positions: list[int] = []

    if anchor_start and anchor_end:
        if text_l == atom_l:
            matched = True
            score = 180 + len(atom_l) * _SCORE_MATCH
            positions = list(range(len(atom_l)))
    elif anchor_start:
        if text_l.startswith(atom_l):
            matched = True
            score = 150 + len(atom_l) * _SCORE_MATCH
            positions = list(range(len(atom_l)))
    elif anchor_end:
        if text_l.endswith(atom_l):
            start = len(text_l) - len(atom_l)
            matched = True
            score = 140 + len(atom_l) * _SCORE_MATCH
            positions = list(range(start, len(text_l)))
    elif exact:
        idx = text_l.find(atom_l)
        if idx != -1:
            matched = True
            score = 130 + len(atom_l) * _SCORE_MATCH + _char_bonus(text, idx) * 2
            positions = list(range(idx, idx + len(atom_l)))
    else:
        aligned = _fuzzy_align(atom, text)
        if aligned is not None:
            matched = True
            score, positions = aligned

    if negated:
        return (not matched), (0 if not matched else -1), []
    return matched, score, positions


def _parse_or_groups(query: str) -> list[list[str]]:
    """Split whitespace-separated query into AND-groups of OR-alternatives (`a | b`)."""
    raw_tokens = query.strip().split()
    groups: list[list[str]] = []
    i = 0
    while i < len(raw_tokens):
        tok = raw_tokens[i]
        if tok == "|":
            i += 1
            continue
        alts = [tok]
        while i + 2 < len(raw_tokens) and raw_tokens[i + 1] == "|":
            alts.append(raw_tokens[i + 2])
            i += 2
        groups.append(alts)
        i += 1
    return groups


def fuzzy_match_with_positions(query: str, text: str) -> tuple[bool, int, list[int]]:
    """Evaluate FZF-style *query* against *text*, returning ``(matched, score, positions)``."""
    q = query.strip()
    if not q:
        return True, 0, []
    text_l = text.lower()
    groups = _parse_or_groups(q)
    total_score = 0
    matched_pos: set[int] = set()
    for alts in groups:
        best_alt: tuple[int, list[int]] | None = None
        for atom in alts:
            ok, sc, pos = _match_atom(atom, text, text_l)
            if ok and (best_alt is None or sc > best_alt[0]):
                best_alt = (sc, pos)
        if best_alt is None:
            return False, 0, []
        total_score += best_alt[0]
        matched_pos.update(best_alt[1])
    return True, total_score, sorted(matched_pos)


def fuzzy_score(query: str, text: str) -> int | None:
    """Return a relevance score if *query* FZF-matches *text*, else ``None``."""
    matched, score, _pos = fuzzy_match_with_positions(query, text)
    return score if matched else None


def matches_query(query: str, text: str, *, fuzzy: bool = False) -> tuple[bool, int]:
    """Return ``(matched, score)`` for *query* against *text* in regular or FZF fuzzy mode."""
    q = query.strip()
    if not q:
        return True, 0
    if not fuzzy:
        if q.lower() in text.lower():
            return True, 100
        return False, 0
    matched, score, _pos = fuzzy_match_with_positions(q, text)
    return matched, score
