// Shared Regular & FZF-style Fuzzy search matching mirrored with src/slider/_search.py

const BOUNDARY_CHARS = new Set([" ", "-", "_", ".", "/", ":", "[", "]", "(", "@", "\\"]);
export const VALID_SEARCH_MODES = ["regular", "fuzzy"];
export const DEFAULT_SEARCH_MODE_KEY = "slider_default_search_mode";

const SCORE_MATCH = 16;
const SCORE_GAP_START = -3;
const SCORE_GAP_EXT = -1;
const BONUS_BOUNDARY = 8;
const BONUS_CAMEL = 7;
const BONUS_CONSECUTIVE = 8;
const BONUS_FIRST_MULT = 2;

export function normalizeSearchMode(mode) {
  return String(mode || "").trim().toLowerCase() === "fuzzy" ? "fuzzy" : "regular";
}

export function loadDefaultSearchMode() {
  try {
    if (typeof localStorage !== "undefined") {
      return normalizeSearchMode(localStorage.getItem(DEFAULT_SEARCH_MODE_KEY));
    }
  } catch {
    // Ignore restricted storage contexts
  }
  return "regular";
}

export function saveDefaultSearchMode(mode) {
  const norm = normalizeSearchMode(mode);
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(DEFAULT_SEARCH_MODE_KEY, norm);
    }
  } catch {
    // Ignore restricted storage contexts
  }
  return norm;
}

function charBonus(text, idx) {
  if (idx <= 0) {
    return BONUS_BOUNDARY;
  }
  const prev = text[idx - 1];
  if (BOUNDARY_CHARS.has(prev)) {
    return BONUS_BOUNDARY;
  }
  const cur = text[idx];
  if (prev >= "a" && prev <= "z" && cur >= "A" && cur <= "Z") {
    return BONUS_CAMEL;
  }
  return 0;
}

function fuzzyAlign(pattern, text) {
  const pLen = pattern.length;
  const tLen = text.length;
  if (pLen === 0) {
    return { score: 0, positions: [] };
  }
  if (pLen > tLen) {
    return null;
  }
  const pL = pattern.toLowerCase();
  const tL = text.toLowerCase();

  let pos = 0;
  const firstPos = new Array(pLen);
  for (let i = 0; i < pLen; i += 1) {
    const found = tL.indexOf(pL[i], pos);
    if (found === -1) {
      return null;
    }
    firstPos[i] = found;
    pos = found + 1;
  }

  if (pLen * tLen > 24000) {
    let sc = 0;
    for (let i = 0; i < pLen; i += 1) {
      sc += SCORE_MATCH + charBonus(text, firstPos[i]);
    }
    return { score: sc, positions: firstPos };
  }

  const bonuses = new Array(tLen);
  for (let j = 0; j < tLen; j += 1) {
    bonuses[j] = charBonus(text, j);
  }
  const NEG_INF = -1e9;
  let prevMatch = new Array(tLen).fill(NEG_INF);
  let prevBest = new Array(tLen).fill(NEG_INF);
  let prevBestIdx = new Array(tLen).fill(-1);
  const parent = Array.from({ length: pLen }, () => new Array(tLen).fill(-1));

  let bestSoFar = NEG_INF;
  let bestJ = -1;
  const p0 = pL[0];
  for (let j = 0; j < tLen; j += 1) {
    if (tL[j] === p0) {
      const sc = SCORE_MATCH + bonuses[j] * BONUS_FIRST_MULT;
      prevMatch[j] = sc;
      if (sc > bestSoFar) {
        bestSoFar = sc;
        bestJ = j;
      }
    }
    prevBest[j] = bestSoFar;
    prevBestIdx[j] = bestJ;
  }

  for (let i = 1; i < pLen; i += 1) {
    const curMatch = new Array(tLen).fill(NEG_INF);
    const curBest = new Array(tLen).fill(NEG_INF);
    const curBestIdx = new Array(tLen).fill(-1);
    const pi = pL[i];
    const rowParent = parent[i];
    bestSoFar = NEG_INF;
    bestJ = -1;
    for (let j = i; j < tLen; j += 1) {
      if (tL[j] === pi) {
        const b = bonuses[j];
        let bestSc = NEG_INF;
        let bestPrev = -1;
        if (prevMatch[j - 1] > NEG_INF / 2) {
          const scC = prevMatch[j - 1] + SCORE_MATCH + Math.max(b, BONUS_CONSECUTIVE);
          if (scC > bestSc) {
            bestSc = scC;
            bestPrev = j - 1;
          }
        }
        if (j >= 2 && prevBest[j - 2] > NEG_INF / 2) {
          const pj = prevBestIdx[j - 2];
          const gap = j - pj - 1;
          const gapPen = SCORE_GAP_START + SCORE_GAP_EXT * Math.max(0, gap - 1);
          const scG = prevBest[j - 2] + SCORE_MATCH + b + gapPen;
          if (scG > bestSc) {
            bestSc = scG;
            bestPrev = pj;
          }
        }
        curMatch[j] = bestSc;
        rowParent[j] = bestPrev;
        if (bestSc > bestSoFar) {
          bestSoFar = bestSc;
          bestJ = j;
        }
      }
      curBest[j] = bestSoFar;
      curBestIdx[j] = bestJ;
    }
    prevMatch = curMatch;
    prevBest = curBest;
    prevBestIdx = curBestIdx;
  }

  const endJ = prevBestIdx[tLen - 1];
  let finalScore = prevBest[tLen - 1];
  if (endJ < 0 || finalScore <= NEG_INF / 2) {
    return null;
  }
  const positions = new Array(pLen);
  let cur = endJ;
  for (let i = pLen - 1; i >= 0; i -= 1) {
    positions[i] = cur;
    cur = parent[i][cur];
  }
  const span = positions[pLen - 1] - positions[0] + 1;
  finalScore -= Math.min(18, Math.max(0, span - pLen)) + Math.min(12, Math.floor(tLen / 24));
  return { score: finalScore, positions };
}

function matchAtom(rawAtom, text, textL) {
  let atom = rawAtom;
  if (!atom) {
    return { matched: true, score: 0, positions: [] };
  }
  let negated = false;
  if (atom.startsWith("!") && atom.length > 1) {
    negated = true;
    atom = atom.slice(1);
  }
  let exact = false;
  if (atom.startsWith("'") && atom.length > 1) {
    exact = true;
    atom = atom.slice(1);
  }
  let anchorStart = false;
  if (atom.startsWith("^") && atom.length > 1) {
    anchorStart = true;
    atom = atom.slice(1);
  }
  let anchorEnd = false;
  if (atom.endsWith("$") && atom.length > 1) {
    anchorEnd = true;
    atom = atom.slice(0, -1);
  }

  const atomL = atom.toLowerCase();
  let matched = false;
  let score = 0;
  let positions = [];

  if (anchorStart && anchorEnd) {
    if (textL === atomL) {
      matched = true;
      score = 180 + atomL.length * SCORE_MATCH;
      positions = Array.from({ length: atomL.length }, (_, k) => k);
    }
  } else if (anchorStart) {
    if (textL.startsWith(atomL)) {
      matched = true;
      score = 150 + atomL.length * SCORE_MATCH;
      positions = Array.from({ length: atomL.length }, (_, k) => k);
    }
  } else if (anchorEnd) {
    if (textL.endsWith(atomL)) {
      const start = textL.length - atomL.length;
      matched = true;
      score = 140 + atomL.length * SCORE_MATCH;
      positions = Array.from({ length: atomL.length }, (_, k) => start + k);
    }
  } else if (exact) {
    const idx = textL.indexOf(atomL);
    if (idx !== -1) {
      matched = true;
      score = 130 + atomL.length * SCORE_MATCH + charBonus(text, idx) * 2;
      positions = Array.from({ length: atomL.length }, (_, k) => idx + k);
    }
  } else {
    const aligned = fuzzyAlign(atom, text);
    if (aligned) {
      matched = true;
      score = aligned.score;
      positions = aligned.positions;
    }
  }

  if (negated) {
    return { matched: !matched, score: !matched ? 0 : -1, positions: [] };
  }
  return { matched, score, positions };
}

function parseOrGroups(query) {
  const rawTokens = String(query || "")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  const groups = [];
  let i = 0;
  while (i < rawTokens.length) {
    const tok = rawTokens[i];
    if (tok === "|") {
      i += 1;
      continue;
    }
    const alts = [tok];
    while (i + 2 < rawTokens.length && rawTokens[i + 1] === "|") {
      alts.push(rawTokens[i + 2]);
      i += 2;
    }
    groups.push(alts);
    i += 1;
  }
  return groups;
}

export function fuzzyMatchWithPositions(query, text) {
  const q = String(query || "").trim();
  if (!q) {
    return { matched: true, score: 0, positions: [] };
  }
  const str = String(text || "");
  const textL = str.toLowerCase();
  const groups = parseOrGroups(q);
  let total = 0;
  const posSet = new Set();
  for (const alts of groups) {
    let best = null;
    for (const atom of alts) {
      const res = matchAtom(atom, str, textL);
      if (res.matched && (!best || res.score > best.score)) {
        best = res;
      }
    }
    if (!best) {
      return { matched: false, score: 0, positions: [] };
    }
    total += best.score;
    for (const p of best.positions) {
      posSet.add(p);
    }
  }
  return {
    matched: true,
    score: total,
    positions: Array.from(posSet).sort((a, b) => a - b),
  };
}

export function fuzzyScore(query, text) {
  const res = fuzzyMatchWithPositions(query, text);
  return res.matched ? res.score : null;
}

export function matchesSearchQuery(query, text, { fuzzy = false } = {}) {
  const q = String(query || "").trim();
  if (!q) {
    return { matched: true, score: 0, positions: [] };
  }
  const str = String(text || "");
  if (!fuzzy) {
    const qL = q.toLowerCase();
    const tL = str.toLowerCase();
    const positions = [];
    let from = 0;
    let idx = tL.indexOf(qL, from);
    while (idx !== -1) {
      for (let k = 0; k < qL.length; k += 1) {
        positions.push(idx + k);
      }
      from = idx + qL.length;
      idx = tL.indexOf(qL, from);
    }
    return positions.length > 0
      ? { matched: true, score: 100, positions }
      : { matched: false, score: 0, positions: [] };
  }
  return fuzzyMatchWithPositions(q, str);
}
