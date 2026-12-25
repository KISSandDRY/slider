import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { renderFilteredClients } from "../../src/slider/web/admin_clients.js";
import { createAnnotateController } from "../../src/slider/web/presenter_annotate.js";
import { createPresenterStageController } from "../../src/slider/web/presenter_stage.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const INDEX_HTML = fs.readFileSync(
  path.resolve(__dirname, "../../src/slider/web/index.html"),
  "utf8"
);

test("index.html removes Settings media controls and exposes identity, stylus pressure, custom PIN, and Room Access", () => {
  assert.ok(!INDEX_HTML.includes('id="settings-media-group"'));
  assert.ok(INDEX_HTML.includes('id="settings-identity-group"'));
  assert.ok(INDEX_HTML.includes('id="settings-client-name"'));
  assert.ok(INDEX_HTML.includes('id="settings-client-role"'));
  assert.ok(INDEX_HTML.includes('id="settings-stylus-pressure-btn"'));
  assert.ok(INDEX_HTML.includes('id="annotate-size-anchor"'));
  assert.ok(!INDEX_HTML.includes('id="admin-mod-delegate-toggle"'));
  assert.ok(INDEX_HTML.includes('id="admin-pin-input"'));
  assert.ok(INDEX_HTML.includes('id="admin-room-mode-seg"'));
  assert.ok(INDEX_HTML.includes('id="admin-reset-admin-btn"'));
});

test("highlighter uses offscreen scratch canvas for single translucent pass and stylus toggle hides size picker", () => {
  const { doc } = installDomEnv();
  const modal = doc.registerElement("annotate-modal", new FakeNode("div", "annotate-modal"));
  const canvas = doc.registerElement("annotate-canvas", new FakeNode("canvas", "annotate-canvas"));
  const sizeAnchor = doc.registerElement(
    "annotate-size-anchor",
    new FakeNode("div", "annotate-size-anchor")
  );
  const stylusBtn = doc.registerElement(
    "settings-stylus-pressure-btn",
    new FakeNode("button", "settings-stylus-pressure-btn")
  );

  const ops = [];
  const mainCtx = {
    clearRect() {},
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    arc() {},
    fill() {},
    stroke() {
      ops.push({ type: "main-stroke", alpha: this.globalAlpha });
    },
    drawImage() {
      ops.push({ type: "composite", alpha: this.globalAlpha });
    },
    createRadialGradient() {
      return { addColorStop() {} };
    },
  };
  canvas.getContext = () => mainCtx;
  canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300 });
  const scratchCtx = {
    clearRect() {},
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    arc() {},
    fill() {},
    stroke() {
      ops.push({ type: "scratch-stroke", alpha: this.globalAlpha });
    },
  };
  const origCreate = doc.createElement.bind(doc);
  doc.createElement = (tag) => {
    const node = origCreate(tag);
    if (tag === "canvas") {
      node.getContext = () => scratchCtx;
    }
    return node;
  };

  const ctrl = createAnnotateController({
    basePath: "/tok",
    sendWs: () => true,
    isWsOpen: () => true,
    postJson: async () => ({}),
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    haptic: () => {},
  });

  // Default: stylus pressure OFF -> manual size picker visible
  assert.equal(ctrl.getStylusPressureEnabled(), false);
  assert.equal(sizeAnchor.hidden, false);

  // Turning stylus pressure ON hides manual brush size picker for pen/highlighter, keeps it for laser
  ctrl.setStylusPressureEnabled(true);
  assert.equal(ctrl.getStylusPressureEnabled(), true);
  assert.equal(stylusBtn.textContent, "On");
  assert.equal(sizeAnchor.hidden, true);
  ctrl.setTool("laser");
  assert.equal(sizeAnchor.hidden, false);
  ctrl.setTool("highlighter");
  assert.equal(sizeAnchor.hidden, true);

  // Highlighter stroke draws opaque onto scratch canvas and composites ONCE onto main at 0.34 alpha
  ops.length = 0;
  ctrl.applySnapshot({
    active_slide_key: "0:1",
    strokes: [
      {
        id: "hl1",
        tool: "highlighter",
        color: "#facc15",
        width: 0.032,
        points: [
          [0.1, 0.2, 0.8],
          [0.3, 0.2, 1.2],
          [0.5, 0.2, 0.9],
        ],
      },
    ],
  });
  const scratchStrokes = ops.filter((o) => o.type === "scratch-stroke");
  const composites = ops.filter((o) => o.type === "composite");
  assert.ok(scratchStrokes.length >= 2);
  assert.ok(scratchStrokes.every((o) => o.alpha === 1.0));
  assert.equal(composites.length, 1);
  assert.equal(composites[0].alpha, 0.34);
  assert.equal(modal.id, "annotate-modal");
});

test("presenter_stage requests WS keyframe when PSF2 delta arrives without keyframe", async () => {
  const { doc } = installDomEnv();
  for (const id of [
    "window-icon",
    "preview-toggle-btn",
    "presenter-stage",
    "preview-card",
    "preview-empty",
    "preview-black",
    "preview-spinner",
    "preview-refresh-btn",
  ]) {
    doc.registerElement(id, new FakeNode("div", id));
  }
  const origCreate = doc.createElement.bind(doc);
  doc.createElement = (tag) => {
    const el = origCreate(tag);
    if (tag === "canvas") {
      el.width = 0;
      el.height = 0;
      el.getContext = () => ({ drawImage() {} });
    }
    return el;
  };
  globalThis.createImageBitmap = async () => ({ close() {} });

  let kfRequests = 0;
  const stage = createPresenterStageController({
    basePath: "/tok",
    onRequestKeyframe: () => {
      kfRequests += 1;
      return true;
    },
    getFlags: () => ({
      presentationHud: false,
      pointerMode: true,
      isPresenting: false,
      isBlacked: false,
      previewEnabled: true,
      latestState: null,
    }),
  });

  // Build a valid PSF2 delta packet (flags = 0x00, 1 rect)
  const buf = new ArrayBuffer(14 + 12 + 4);
  const bytes = new Uint8Array(buf);
  const view = new DataView(buf);
  bytes.set([0x50, 0x53, 0x46, 0x32], 0);
  bytes[4] = 0x00; // delta, not keyframe
  view.setUint32(5, 1, false);
  view.setUint16(9, 640, false);
  view.setUint16(11, 360, false);
  bytes[13] = 1;
  view.setUint16(14, 0, false);
  view.setUint16(16, 0, false);
  view.setUint16(18, 64, false);
  view.setUint16(20, 64, false);
  view.setUint32(22, 4, false);
  bytes.set([0xff, 0xd8, 0xff, 0xd9], 26);

  stage.handleBinaryPreview(buf);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(kfRequests, 1);

  // Force refresh in remote mode with active WS requests keyframe instead of HTTP clobber
  stage.loadPreviewFrame(undefined, { force: true });
  assert.equal(kfRequests, 2);
});

test("admin_clients pins You (This Device) at top and renders compact Role select + Mute/Actions menus", () => {
  installDomEnv();
  const listEl = new FakeNode("div", { id: "admin-clients-list" });
  const searchEl = new FakeNode("input", { id: "admin-client-search" });
  searchEl.value = "";

  const posted = [];
  const clients = [
    {
      ip: "192.168.1.50",
      display_name: "Calm-Owl",
      role: "presenter",
      online: true,
      ws: true,
      muted: false,
      banned: false,
      requests: 3,
      last_seen_ago_s: 1,
      mac: "aa:bb:cc:dd:ee:02",
    },
    {
      ip: "192.168.1.10",
      display_name: "Swift-Fox",
      role: "admin",
      online: true,
      ws: true,
      muted: false,
      banned: false,
      requests: 9,
      last_seen_ago_s: 0,
      mac: "aa:bb:cc:dd:ee:01",
    },
  ];

  renderFilteredClients({
    listEl,
    searchEl,
    clients,
    activeFilters: new Set(),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: true,
    myClientIp: "192.168.1.10",
    postAdmin: (pathStr, body) => posted.push({ pathStr, body }),
    confirmAction: async () => true,
  });

  // Self card is pinned first with blue border + You badge (no cluttered sub-headings)
  const headings = listEl.children.filter((n) => n.className === "clients-group-heading");
  assert.equal(headings.length, 0);

  const cards = listEl.children.filter((n) => n.classList.contains("device-card"));
  assert.equal(cards.length, 2);
  assert.equal(cards[0].dataset.clientIp, "192.168.1.10");
  assert.ok(cards[0].classList.contains("is-self-card"));
  // Peer card uses custom-enhanced Role select + Mute menu + Kick + Ban + Actions menu
  assert.equal(cards[1].dataset.clientIp, "192.168.1.50");
  assert.ok(cards[1].classList.contains("role-card-presenter"));
  const actionsRow = cards[1].children.find((n) => n.classList.contains("device-actions-compact"));
  assert.ok(actionsRow);
  const roleSelect = actionsRow.querySelector("select");
  assert.ok(roleSelect);
  assert.equal(roleSelect.tagName.toLowerCase(), "select");
  const actionTexts = actionsRow.querySelectorAll("button").map((b) => b.textContent);
  assert.ok(actionTexts.includes("Kick"));
  assert.ok(actionTexts.includes("Ban"));
  roleSelect.value = "moderator";
  roleSelect.dispatchEvent({ type: "change" });
  assert.equal(posted.length, 1);
  assert.equal(posted[0].pathStr, "clients/role");
  assert.equal(posted[0].body.role, "moderator");

  // Role filter chips filter cleanly by admin / presenter roles
  renderFilteredClients({
    listEl,
    searchEl,
    clients,
    activeFilters: new Set(["admin"]),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: true,
    myClientIp: "192.168.1.10",
    postAdmin: () => {},
    confirmAction: async () => true,
  });
  const adminOnlyCards = listEl.children.filter((n) => n.classList.contains("device-card"));
  assert.equal(adminOnlyCards.length, 1);
  assert.equal(adminOnlyCards[0].dataset.clientIp, "192.168.1.10");
});
