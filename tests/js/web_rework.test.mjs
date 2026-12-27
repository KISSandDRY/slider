import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { FakeNode, installDomEnv } from "./_dom_mock.mjs";
import {
  formatDurationHuman,
  formatRemainingShort,
  inferDeviceType,
  renderFilteredClients,
  sortClientsList,
} from "../../src/slider/web/admin_clients.js";
import { renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { drawFloatingAuthorTags } from "../../src/slider/web/presenter_annotate.js";
import { createPointerController } from "../../src/slider/web/remote_pad.js";
import { createStageUiController } from "../../src/slider/web/stage_ui.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(__dirname, "../../src/slider/web");

test("admin_clients formats human durations, infers device types, sorts, and lets Host moderate Admin", () => {
  assert.equal(formatDurationHuman(0), "Just now");
  assert.equal(formatDurationHuman(42), "42s ago");
  assert.equal(formatDurationHuman(1900), "31m 40s ago");
  assert.equal(formatDurationHuman(7500), "2h 5m ago");
  assert.equal(formatRemainingShort(130), "2m 10s");

  assert.equal(inferDeviceType({ device_type: "tablet", device: "Android/Chrome" }), "tablet");
  assert.equal(inferDeviceType({ device: "iPhone/Safari" }), "mobile");
  assert.equal(inferDeviceType({ device: "Linux/Chrome" }), "desktop");

  const sample = [
    { ip: "10.0.0.2", display_name: "Owl", online: true, requests: 5, action_rate: 2, last_seen_ago_s: 30, role: "presenter" },
    { ip: "10.0.0.1", display_name: "Fox", online: true, requests: 40, action_rate: 12, last_seen_ago_s: 5, role: "admin" },
    { ip: "10.0.0.3", display_name: "Lynx", online: false, requests: 100, action_rate: 0, last_seen_ago_s: 900, role: "viewer" },
  ];
  assert.deepEqual(sortClientsList(sample, "name").map((c) => c.display_name), ["Fox", "Lynx", "Owl"]);
  assert.deepEqual(sortClientsList(sample, "requests").map((c) => c.display_name), ["Lynx", "Fox", "Owl"]);
  assert.deepEqual(sortClientsList(sample, "last_active").map((c) => c.display_name), ["Fox", "Owl", "Lynx"]);

  installDomEnv();
  const listEl = new FakeNode("div");
  renderFilteredClients({
    listEl,
    clients: [sample[1]],
    activeFilters: new Set(),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: false,
    postAdmin: () => {},
    confirmAction: async () => true,
    myClientIp: "127.0.0.1",
    viewerIsHost: true,
    sortBy: "last_active",
  });
  // Host viewing Admin card gets Role select, Mute, Kick, and Ban controls
  const cardText = listEl.textContent || "";
  assert.ok(cardText.includes("Kick"), `Expected Kick on Admin card for Host: ${cardText}`);
  assert.ok(cardText.includes("Ban"), `Expected Ban on Admin card for Host: ${cardText}`);
});

test("admin_charts renders vertical charts with HTML Y-axis, legends, and handles idle null RTT", () => {
  installDomEnv();
  const host = new FakeNode("div");
  renderAdminHealthCharts(host, {
    frames_sent: 120,
    dropped_frames: 1,
    packet_loss_pct: 0.8,
    queue_depth: 0,
    max_queue_depth: 2,
    ws_connections: 1,
    sse_connections: 1,
    ws_fallbacks: 0,
    rtt_ms: { last: 8.5, p50: 8.0, p95: 14.0, jitter: 1.5 },
    encode_ms: {
      fps: 20.0,
      kbps: 160.0,
      last: 4.2,
      avg: 4.0,
      p50: 4.0,
      p95: 6.5,
      avg_kb: 8.0,
      keyframes: 2,
      deltas: 118,
      skipped_identical: 40,
      buckets: { lt_5ms: 90, "5_15ms": 28, "15_30ms": 2, "30_60ms": 0, gt_60ms: 0 },
    },
    history: [
      { ts: 1, fps: 18, rtt_ms: 8, jitter_ms: 1.2, encode_ms: 4.1, kbps: 140 },
      { ts: 2, fps: 0, rtt_ms: null, jitter_ms: 0, encode_ms: 0, kbps: 0 },
      { ts: 3, fps: 20, rtt_ms: 9, jitter_ms: 1.5, encode_ms: 4.2, kbps: 160 },
    ],
  });
  const legends = host.querySelectorAll(".health-chart-legend");
  assert.equal(legends.length, 3, "Expected legends on all 3 line charts");
  assert.ok((host.textContent || "").includes("RTT (ms)"));
  assert.ok((host.textContent || "").includes("Jitter (ms)"));
  assert.equal(host.querySelectorAll(".health-y-axis").length, 3);
});

test("drawFloatingAuthorTags renders Miro-style colored author pills near live stroke tip", () => {
  const calls = [];
  const fakeCtx = {
    save: () => {},
    restore: () => {},
    beginPath: () => {},
    moveTo: () => {},
    arcTo: () => {},
    closePath: () => {},
    fill: () => calls.push("fill"),
    stroke: () => calls.push("stroke"),
    measureText: (txt) => ({ width: txt.length * 7 }),
    fillText: (txt, x, y) => calls.push({ txt, x, y }),
  };
  drawFloatingAuthorTags(
    fakeCtx,
    [{ client_id: "10.0.0.5", client_name: "Otter", color: "#3b82f6", x: 0.4, y: 0.5 }],
    800,
    450,
    450
  );
  const textCall = calls.find((c) => typeof c === "object" && c.txt === "Otter");
  assert.ok(textCall, "Expected floating Miro author tag text for Otter");
  assert.ok(textCall.x >= 8 && textCall.x <= 780);
});

test("remote_pad handleDesktopKeydown forwards printable text and special combos on desktop clients", async () => {
  const { doc } = installDomEnv();
  const ids = [
    "pointer-panel",
    "pointer-surface",
    "laser-modal",
    "laser-surface",
    "laser-reticle",
    "kbd-toggle-btn",
    "kbd-drawer",
    "kbd-input",
    "kbd-bksp-btn",
    "kbd-enter-btn",
    "kbd-close-btn",
    "mouse-buttons",
    "mouse-btns-toggle-btn",
    "mouse-left-btn",
    "mouse-drag-btn",
    "mouse-mid-btn",
    "mouse-right-btn",
    "pointer-speed",
    "pointer-speed-val",
    "scroll-natural-btn",
    "scroll-regular-btn",
  ];
  for (const id of ids) {
    doc.registerElement(id, new FakeNode("div"));
  }
  doc.getElementById("kbd-drawer").hidden = true;

  const sentWs = [];
  const ctrl = createPointerController({
    sendWs: (msg) => {
      sentWs.push(msg);
      return true;
    },
    isWsOpen: () => true,
    postJson: async () => ({}),
    postFastMouse: async () => true,
    postFastLaser: async () => true,
    setStatus: () => {},
    haptic: () => {},
    openModal: () => {},
    closeModal: () => {},
    isTouchDevice: () => false,
  });
  ctrl.applyConfig({ pointer_mode: true, is_host_client: false });

  let prevented = false;
  const okChar = ctrl.handleDesktopKeydown({
    key: "a",
    ctrlKey: false,
    altKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault: () => {
      prevented = true;
    },
  });
  assert.equal(okChar, true);
  assert.equal(prevented, true);

  const okCombo = ctrl.handleDesktopKeydown({
    key: "c",
    ctrlKey: true,
    altKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault: () => {},
  });
  assert.equal(okCombo, true);
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(sentWs[0], { t: "kt", text: "a" });
  assert.deepEqual(sentWs[1], { t: "kk", keys: ["ctrl", "c"] });
});

test("stage_ui auto-enables remote audio when host enables streaming and respects manual mute", async () => {
  const { doc } = installDomEnv();
  const audioBtn = doc.registerElement("remote-audio-btn", new FakeNode("button"));
  let audioStarted = 0;
  globalThis.window.AudioContext = class FakeAudioContext {
    constructor() {
      this.state = "running";
      this.currentTime = 0;
      this.destination = {};
      audioStarted += 1;
    }
    resume() {
      return Promise.resolve();
    }
    close() {
      return Promise.resolve();
    }
  };
  globalThis.fetch = async () => ({
    ok: true,
    body: {
      getReader: () => ({
        read: () => new Promise(() => {}),
      }),
    },
  });

  const ctrl = createStageUiController({
    basePath: "/tok",
    isAdminRoute: () => false,
    isWsOpen: () => true,
    hasEventSource: () => true,
    showToast: () => {},
    haptic: () => {},
  });
  ctrl.applyConfig({
    pointer_mode: true,
    is_host_client: false,
    remote_audio: { enabled: true, available: true },
  });
  assert.equal(audioStarted, 1, "Expected host audio to auto-start on remote client");
  assert.equal(audioBtn.textContent, "Audio: On");

  // Clicking button manually mutes and stays muted on subsequent state syncs
  audioBtn.dispatchEvent("click");
  assert.equal(audioBtn.textContent, "Audio: Off");
  ctrl.syncFromState({
    pointer_mode: true,
    remote_audio: { enabled: true, available: true },
  });
  assert.equal(audioStarted, 1, "Manual local mute must not be overridden on next state sync");
});

test("index.html splits Admin Status/Config tabs, wraps Clients main column, and avoids static data-i18n on dynamic toggles", () => {
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  assert.ok(html.includes('id="admin-tab-btn-config"'), "Expected Config tab button in Admin Console");
  assert.ok(html.includes('id="admin-tab-config"'), "Expected Config tab pane in Admin Console");
  assert.ok(html.includes('class="clients-main-col"'), "Expected .clients-main-col wrapper for 2-col grid");
  assert.ok(html.includes('id="admin-client-sort"'), "Expected client sort selector");
  assert.ok(html.includes('id="annotate-zoom-label"'), "Expected floating zoom pill in Slide Paint");
  assert.ok(!html.includes("🛡"), "Shield emoji should be replaced with stylized rounded SVG shield");
  assert.ok(!html.includes('id="annotate-drawer-pill"'), "Redundant paint header drawer pill must be removed");
  for (const id of [
    "settings-debug-hud-btn",
    "settings-combined-btn",
    "mouse-btns-toggle-btn",
    "settings-snail-btn",
    "settings-palm-btn",
    "settings-notes-oled",
  ]) {
    const re = new RegExp(`id="${id}"[^>]*data-i18n=`);
    assert.ok(!re.test(html), `Dynamic toggle #${id} must not carry static data-i18n attribute`);
  }
});

test("FZF fuzzy search supports extended operators and admin_logs highlights matched spans", async () => {
  const { fuzzyMatchWithPositions, matchesSearchQuery } = await import(
    pathToFileURL(path.join(WEB_DIR, "search_utils.js")).href
  );
  const { renderFilteredLogs } = await import(
    pathToFileURL(path.join(WEB_DIR, "admin_logs.js")).href
  );

  // Extended FZF operators: exact ('), prefix (^), suffix ($), negation (!), OR (|)
  assert.equal(fuzzyMatchWithPositions("^slider", "slider.server started").matched, true);
  assert.equal(fuzzyMatchWithPositions("^server", "slider.server started").matched, false);
  assert.equal(fuzzyMatchWithPositions("started$", "slider.server started").matched, true);
  assert.equal(fuzzyMatchWithPositions("'ws !debug", "INFO ws connected").matched, true);
  assert.equal(fuzzyMatchWithPositions("'ws !debug", "DEBUG ws connected").matched, false);
  assert.equal(fuzzyMatchWithPositions("error | warn", "WARNING high jitter").matched, true);

  // Word-boundary optimal alignment ranks tighter boundary match higher than scattered letters
  const boundary = fuzzyMatchWithPositions("ws", "WebSocket connected");
  const scattered = fuzzyMatchWithPositions("ws", "w------x------s");
  assert.equal(boundary.matched, true);
  assert.equal(scattered.matched, true);
  assert.ok(boundary.score > scattered.score);

  const reg = matchesSearchQuery("fox", "Otter and Fox connected", { fuzzy: false });
  assert.equal(reg.matched, true);
  assert.deepEqual(reg.positions, [10, 11, 12]);

  // renderFilteredLogs emits <mark class="log-match"> nodes for matches
  const feedEl = new FakeNode("div");
  const searchEl = new FakeNode("input");
  searchEl.value = "ws";
  installDomEnv({});
  renderFilteredLogs({
    feedEl,
    searchEl,
    fuzzy: true,
    logs: [
      { seq: 1, ts: "12:00:00", level: "INFO", logger: "ws_handler", message: "WebSocket connected" },
      { seq: 2, ts: "12:00:01", level: "INFO", logger: "server", message: "HTTP ready" },
    ],
  });
  const marks = feedEl.querySelectorAll(".log-match");
  assert.ok(marks.length > 0, "Expected highlighted <mark class='log-match'> elements in log feed");
});

test("Slide Paint moderation bar shows blocked clients even with zero strokes and toggles Allow Drawing", async () => {
  const { createAnnotateController } = await import(
    pathToFileURL(path.join(WEB_DIR, "presenter_annotate.js")).href
  );
  installDomEnv();
  const modal = document.registerElement("annotate-modal", new FakeNode("div", "annotate-modal"));
  const canvas = document.registerElement("annotate-canvas", new FakeNode("canvas", "annotate-canvas"));
  canvas.getContext = () => ({
    clearRect() {},
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    stroke() {},
    arc() {},
    fill() {},
    arcTo() {},
    closePath() {},
    fillText() {},
    measureText: (t) => ({ width: String(t).length * 8 }),
  });
  document.registerElement("annotate-mod-bar", new FakeNode("div", "annotate-mod-bar"));
  const modDrawers = document.registerElement(
    "annotate-mod-drawers",
    new FakeNode("div", "annotate-mod-drawers")
  );
  document.registerElement("annotate-mod-actions", new FakeNode("div", "annotate-mod-actions"));
  document.registerElement("annotate-mod-selected", new FakeNode("span", "annotate-mod-selected"));
  const modBlockBtn = document.registerElement(
    "annotate-mod-block-client",
    new FakeNode("button", "annotate-mod-block-client")
  );
  document.registerElement(
    "annotate-mod-clear-client",
    new FakeNode("button", "annotate-mod-clear-client")
  );
  const moderateBtn = document.registerElement(
    "annotate-moderate-btn",
    new FakeNode("button", "annotate-moderate-btn")
  );
  void modal;
  const posted = [];
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === "POST") {
      posted.push({ url, body: JSON.parse(opts.body) });
      return { ok: true, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      json: async () => ({
        ok: true,
        slide_key: "0:1",
        strokes: [],
        paint_blocked_clients: [{ ip: "192.168.1.55", name: "Otter" }],
      }),
    };
  };

  const ctrl = createAnnotateController({
    basePath: "/tok",
    sendWs: () => false,
    isWsOpen: () => false,
    postJson: async () => ({ ok: true }),
    openModal: () => {},
    closeModal: () => {},
    haptic: () => {},
    isAdmin: () => true,
  });
  ctrl.applySnapshot({
    slide_key: "0:1",
    strokes: [],
    paint_blocked_clients: [{ ip: "192.168.1.55", name: "Otter" }],
  });
  moderateBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));

  const chips = modDrawers.querySelectorAll(".annotate-mod-chip");
  assert.equal(chips.length, 1, "Expected blocked client chip even with 0 strokes");
  assert.ok(chips[0].classList.contains("is-blocked"));
  chips[0].dispatchEvent("click");
  assert.equal(modBlockBtn.textContent, "Allow Drawing");
  modBlockBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].body.blocked, false);
});
