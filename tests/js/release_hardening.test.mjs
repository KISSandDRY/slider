import assert from "node:assert/strict";
import test from "node:test";

import { buildStatusSections } from "../../src/slider/web/admin_status.js";
import { formatSlideDiffToast } from "../../src/slider/web/presenter.js";
import { decodeBinaryPreviewPacket } from "../../src/slider/web/presenter_stage.js";

test("decodeBinaryPreviewPacket decodes PSF2 dirty-tile delta packets cleanly", () => {
  const payload = new Uint8Array([0xff, 0xd8, 0x01, 0x02, 0xff, 0xd9]);
  const buf = new ArrayBuffer(14 + 12 + payload.length);
  const bytes = new Uint8Array(buf);
  const view = new DataView(buf);
  bytes.set([0x50, 0x53, 0x46, 0x32], 0); // PSF2
  bytes[4] = 0x02; // jpeg delta (non-keyframe)
  view.setUint32(5, 42, false);
  view.setUint16(9, 960, false);
  view.setUint16(11, 540, false);
  bytes[13] = 1; // 1 rect
  view.setUint16(14, 120, false);
  view.setUint16(16, 60, false);
  view.setUint16(18, 160, false);
  view.setUint16(20, 90, false);
  view.setUint32(22, payload.length, false);
  bytes.set(payload, 26);

  const decoded = decodeBinaryPreviewPacket(buf);
  assert.ok(decoded);
  assert.equal(decoded.format, "psf2");
  assert.equal(decoded.keyframe, false);
  assert.equal(decoded.version, 42);
  assert.equal(decoded.width, 960);
  assert.equal(decoded.height, 540);
  assert.equal(decoded.rects.length, 1);
  assert.equal(decoded.rects[0].x, 120);
  assert.equal(decoded.rects[0].y, 60);
  assert.equal(decoded.rects[0].payload.length, payload.length);
});

test("formatSlideDiffToast formats updated, added, removed, and empty diffs cleanly", () => {
  assert.equal(formatSlideDiffToast(null), "");
  assert.equal(
    formatSlideDiffToast({ changed_slides: [3], added_slides: [], removed_count: 0 }),
    "Deck reloaded · Updated slide #3"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [2, 5], added_slides: [7], removed_count: 0 }),
    "Deck reloaded · Updated slides #2, #5 · Added #7"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [], added_slides: [], removed_count: 2 }),
    "Deck reloaded · Removed 2"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [], added_slides: [], removed_count: 0 }),
    "Deck reloaded · No slide changes"
  );
});

test("buildStatusSections displays Retention status for ephemeral and auto-purge policies", () => {
  const sections = buildStatusSections(
    {
      mode: "presentation",
      backend: "mock",
      platform: "linux",
      admin_mode: "first",
      uptime_s: 42,
      retention: { ephemeral: true, retention_minutes: 0, purge_on_exit: true },
    },
    {
      clientsMuted: false,
      currentJoinPolicy: "allow",
      trustStoreEnabled: false,
      trustedCount: 0,
      onToggleMuteAll: () => {},
      onReleaseIpLock: () => {},
      onJumpToTrusted: () => {},
    }
  );
  const overview = sections.find((s) => s.key === "overview");
  assert.ok(overview);
  const retentionPair = overview.pairs.find(([k]) => k === "Retention");
  assert.deepEqual(retentionPair, ["Retention", "Zero-Trace (Ephemeral)"]);
});
