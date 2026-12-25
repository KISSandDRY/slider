import assert from "node:assert/strict";
import test from "node:test";

import { renderFilteredClients } from "../../src/slider/web/admin_clients.js";
import { createAdminModalsController } from "../../src/slider/web/admin_modals.js";
import { buildStatusSections } from "../../src/slider/web/admin_status.js";
import { formatSlideDiffToast } from "../../src/slider/web/presenter.js";
import { createQaRehearsalController } from "../../src/slider/web/presenter_qa_rehearsal.js";
import { decodeBinaryPreviewPacket } from "../../src/slider/web/presenter_stage.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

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

test("renderFilteredClients displays decoded MAC OUI vendor alongside MAC and searches by vendor", () => {
  installDomEnv();
  const listEl = new FakeNode("div");
  const searchEl = new FakeNode("input");
  searchEl.value = "apple";
  renderFilteredClients({
    listEl,
    searchEl,
    clients: [
      {
        ip: "192.168.1.50",
        display_name: "Swift-Fox",
        mac: "3c:22:fb:01:02:03",
        vendor: "Apple",
        role: "presenter",
        online: true,
        ws: true,
        requests: 3,
        last_seen_ago_s: 1,
      },
    ],
    activeFilters: new Set(),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: false,
    postAdmin: () => {},
    confirmAction: async () => true,
  });
  const text = listEl.textContent || "";
  assert.ok(text.includes("3c:22:fb:01:02:03 (Apple)"), `Expected vendor in: ${text}`);
});

test("showCustomInvite populates TLS SHA-256 fingerprint box for 1-use HTTPS invites", () => {
  const { doc } = installDomEnv();
  const inviteModal = doc.registerElement("invite-modal", new FakeNode("div"));
  const inviteUrlInput = doc.registerElement("invite-url-input", new FakeNode("input"));
  const inviteMdnsRow = doc.registerElement("invite-mdns-row", new FakeNode("div"));
  const inviteTlsBox = doc.registerElement("invite-tls-box", new FakeNode("div"));
  inviteTlsBox.hidden = true;
  const inviteTlsInput = doc.registerElement("invite-tls-input", new FakeNode("input"));
  const inviteQrFrame = doc.registerElement("invite-qr-frame", new FakeNode("div"));
  void inviteModal;
  void inviteUrlInput;
  void inviteMdnsRow;
  void inviteQrFrame;
  const modals = createAdminModalsController({
    basePath: "/tok",
    checkIsAdmin: () => true,
    showToast: () => {},
    onTransferSettled: () => {},
  });
  modals.showCustomInvite({
    url: "https://192.168.1.10:41458/invite/abc",
    qrSvg: "<svg></svg>",
    tlsSha256: "AA:BB:CC",
    isTls: true,
  });
  assert.equal(inviteTlsBox.hidden, false);
  assert.equal(inviteTlsInput.value, "AA:BB:CC");
});

test("non-admin Moderator sees Q&A moderation toolbar in presenter_qa_rehearsal", () => {
  const { doc } = installDomEnv();
  const qaAdminBar = doc.registerElement("qa-admin-bar", new FakeNode("div"));
  qaAdminBar.hidden = true;
  doc.registerElement("qa-list", new FakeNode("div"));

  const ctrl = createQaRehearsalController({
    basePath: "/tok",
    openModal: () => {},
    closeModal: () => {},
    showToast: () => {},
    haptic: () => {},
  });
  ctrl.applyConfig({ is_admin: false, client_role: "moderator" });
  ctrl.applyQaState({
    enabled: true,
    items: [{ id: "q1", text: "Test question?", author: "Guest", status: "pending", upvotes: 0 }],
  });
  assert.equal(qaAdminBar.hidden, false);
});
