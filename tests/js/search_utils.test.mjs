import test from "node:test";
import assert from "node:assert/strict";

import {
  fuzzyScore,
  matchesSearchQuery,
  normalizeSearchMode,
} from "../../src/slider/web/search_utils.js";

test("search_utils.js normalizes search mode and matches regular vs fuzzy queries", () => {
  assert.equal(normalizeSearchMode("FUZZY"), "fuzzy");
  assert.equal(normalizeSearchMode("regular"), "regular");
  assert.equal(normalizeSearchMode(""), "regular");
  assert.equal(normalizeSearchMode(null), "regular");

  // Regular mode requires contiguous substring
  assert.deepEqual(matchesSearchQuery("swfx", "Swift-Fox", { fuzzy: false }), {
    matched: false,
    score: 0,
    positions: [],
  });
  assert.equal(matchesSearchQuery("swift", "Swift-Fox", { fuzzy: false }).matched, true);

  // Fuzzy mode matches subsequence and scores tighter matches higher
  const fuz = matchesSearchQuery("swfx", "Swift-Fox", { fuzzy: true });
  assert.equal(fuz.matched, true);
  assert.ok(fuz.score > 0);

  const exact = fuzzyScore("fox", "Swift-Fox");
  const spread = fuzzyScore("fox", "f---o---x---something-longer");
  assert.ok(exact !== null && spread !== null);
  assert.ok(exact > spread);

  // Multi-token fuzzy matching
  assert.equal(
    matchesSearchQuery("sw 112", "Swift-Fox 192.168.0.112", { fuzzy: true }).matched,
    true
  );
  assert.equal(
    matchesSearchQuery("sw 999", "Swift-Fox 192.168.0.112", { fuzzy: true }).matched,
    false
  );
});
