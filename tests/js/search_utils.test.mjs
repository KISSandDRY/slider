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

  // Word-aware FZF rejects scattered cross-word single-letter noise ('admin' in ws_handler)
  assert.equal(
    matchesSearchQuery(
      "admin",
      "12:01:02 [DEBUG] ws_handler: WebSocket message from 192.168.0.112 connected",
      { fuzzy: true }
    ).matched,
    false
  );
  assert.equal(
    matchesSearchQuery("admin", "12:01:02 [INFO] admin_routes: role updated", { fuzzy: true })
      .matched,
    true
  );
  assert.equal(matchesSearchQuery("admn", "admin_routes", { fuzzy: true }).matched, true);
  assert.equal(matchesSearchQuery("ws", "WebSocket connected", { fuzzy: true }).matched, true);
});
