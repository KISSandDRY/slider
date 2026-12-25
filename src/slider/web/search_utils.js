// Shared Regular & Fuzzy search matching mirrored with src/slider/_search.py

const BOUNDARY_CHARS = new Set([" ", "-", "_", ".", "/", ":", "[", "]", "(", "@"]);
export const VALID_SEARCH_MODES = ["regular", "fuzzy"];
export const DEFAULT_SEARCH_MODE_KEY = "slider_default_search_mode";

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

function scoreToken(token, textLower) {
  const idx = textLower.indexOf(token);
  if (idx !== -1) {
    let score = 120 - Math.min(40, idx);
    if (idx === 0 || BOUNDARY_CHARS.has(textLower[idx - 1])) {
      score += 35;
    }
    return score;
  }

  let pos = 0;
  let score = 0;
  let prevIdx = -2;
  for (let i = 0; i < token.length; i += 1) {
    const found = textLower.indexOf(token[i], pos);
    if (found === -1) {
      return null;
    }
    if (found === prevIdx + 1) {
      score += 16;
    } else {
      const gap = found - pos;
      score += Math.max(1, 8 - Math.min(7, gap));
    }
    if (found === 0 || BOUNDARY_CHARS.has(textLower[found - 1])) {
      score += 20;
    }
    prevIdx = found;
    pos = found + 1;
  }
  return score - Math.min(20, Math.floor(textLower.length / 12));
}

export function fuzzyScore(query, text) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) {
    return 0;
  }
  const textLower = String(text || "").toLowerCase();
  const tokens = q.split(/\s+/).filter(Boolean);
  let total = 0;
  for (const token of tokens) {
    const part = scoreToken(token, textLower);
    if (part === null) {
      return null;
    }
    total += part;
  }
  return total;
}

export function matchesSearchQuery(query, text, { fuzzy = false } = {}) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) {
    return { matched: true, score: 0 };
  }
  const textLower = String(text || "").toLowerCase();
  if (!fuzzy) {
    return textLower.includes(q)
      ? { matched: true, score: 100 }
      : { matched: false, score: 0 };
  }
  const score = fuzzyScore(q, textLower);
  return score === null
    ? { matched: false, score: 0 }
    : { matched: true, score };
}
