import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, it } from "node:test";
import { createAdminController } from "../../src/slider/web/admin.js";
import { buildSmoothPath, renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { renderFilteredClients } from "../../src/slider/web/admin_clients.js";
import { buildStatusSections, updateStatusCardsInPlace } from "../../src/slider/web/admin_status.js";
import { createAnimatedDropdownMenu } from "../../src/slider/web/dom_utils.js";
import { MESSAGES, setLocale, SUPPORTED_LOCALES, t } from "../../src/slider/web/i18n.js";
import { createStageUiController } from "../../src/slider/web/stage_ui.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

const WEB_DIR = path.resolve(import.meta.dirname, "../../src/slider/web");
const INDEX_HTML = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");

describe("Admin Console charts, Overview, Clients, LAN Diagnostics & i18n", () => {
  beforeEach(() => {
    installDomEnv();
    setLocale("en", { persist: false });
    globalThis.performance = { now: () => 1000 };
  });

  it("buildSmoothPath emits monotone cubic Bezier curves and charts reuse stream tracks in place", () => {
    const d = buildSmoothPath([
      { x: 0, y: 100 },
      { x: 50, y: 40 },
      { x: 100, y: 40 },
      { x: 150, y: 80 },
    ]);
    assert.ok(d.includes(" C "), `Expected cubic Bezier segments in ${d}`);

    const host = new FakeNode("div");
    const sample = {
      history: [
        { ts: 1000, fps: 12, rtt_ms: 8, jitter_ms: 1.2, encode_ms: 4.5, kbps: 120 },
        { ts: 2000, fps: 18, rtt_ms: 7, jitter_ms: 1.0, encode_ms: 3.8, kbps: 160 },
        { ts: 3000, fps: 22, rtt_ms: 6, jitter_ms: 0.9, encode_ms: 3.2, kbps: 190 },
      ],
      rtt_ms: { last: 6, p50: 7, p95: 8, jitter: 0.9 },
      encode_ms: { last: 3.2, avg: 3.8, p50: 3.8, p95: 4.5, fps: 22, kbps: 190, buckets: { lt_5ms: 3 } },
    };
    renderAdminHealthCharts(host, sample);
    assert.equal(host.classList.contains("is-charts-entering"), true);
    const firstTracks = host.querySelectorAll(".health-chart-stream-track");
    assert.equal(firstTracks.length, 3);
    renderAdminHealthCharts(host, {
      ...sample,
      history: [
        ...sample.history,
        { ts: 4000, fps: 24, rtt_ms: 5, jitter_ms: 0.8, encode_ms: 3.0, kbps: 200 },
      ],
    });
    assert.equal(host.classList.contains("is-charts-entering"), false);
    assert.equal(host.querySelectorAll(".health-chart-stream-track")[0], firstTracks[0]);
  });

  it("buildStatusSections removes static fields and groups Server Overview into 3 live sub-blocks", () => {
    const sections = buildStatusSections(
      {
        mode: "presentation",
        backend: "ydotool",
        platform: "linux",
        commit: "2552f4d",
        admin_mode: "first",
        tls_sha256: "AA:BB:CC",
        mdns: { active: false, hostname: "slider.local" },
        uptime_s: 95,
        ws_clients: 2,
        sse_subscribers: 1,
        muted_count: 0,
        banned_count: 1,
        log_count: 42,
        host_health: { cpu_pct: 4.5, ram_used_gb: 6.0, ram_total_gb: 16.0, ram_pct: 38 },
        window: { app_id: "impress", title: "Demo.odp" },
      },
      { clientsMuted: false }
    );
    assert.equal(sections.length, 1);
    const ov = sections[0];
    assert.deepEqual(
      ov.groups.map((g) => g.key),
      ["session", "network", "room"]
    );
    const keys = ov.pairs.map(([k]) => k);
    for (const removed of ["Commit", "Platform", "Backend", "Admin Mode", "TLS SHA-256", "mDNS"]) {
      assert.ok(!keys.includes(removed), `Static/duplicate key ${removed} should not be in Server Overview`);
    }
    const container = new FakeNode("div");
    const k1 = updateStatusCardsInPlace(container, sections, "");
    assert.equal(container.querySelectorAll(".admin-overview-group").length, 3);
    assert.equal(updateStatusCardsInPlace(container, sections, k1), k1);
  });

  it("Admin header places Share QR beside Remote, removes duplicate title, and structures Settings/Admin markup", () => {
    assert.ok(!INDEX_HTML.includes('id="admin-status-summary"'));
    const barMatch = INDEX_HTML.match(/<div class="admin-page-bar">[\s\S]*?<\/div>\s*<\/div>/);
    assert.ok(barMatch);
    assert.ok(barMatch[0].includes('id="admin-back-link"'));
    assert.ok(barMatch[0].includes('id="admin-invite-btn"'));
    assert.ok(INDEX_HTML.includes('id="settings-media-group" class="settings-group" hidden'));
    assert.ok(INDEX_HTML.includes('id="settings-nav-group" class="settings-group" hidden'));
    assert.ok(INDEX_HTML.includes('id="settings-identity-group"'));
    assert.ok(INDEX_HTML.includes('id="settings-stylus-pressure-btn"'));
    assert.ok(INDEX_HTML.includes('id="admin-pin-input"'));
    assert.ok(INDEX_HTML.includes('id="admin-room-mode-seg"'));
    assert.match(INDEX_HTML, /class="clients-sort-group"[\s\S]*class="clients-sort-label"/);
    assert.doesNotMatch(INDEX_HTML, /<option value="last_active">Sort:/);
    assert.match(INDEX_HTML, /class="annotate-workspace"[\s\S]*id="annotate-mod-bar"[\s\S]*class="annotate-stage-wrap"/);
  });

  it("admin console deduplicates Connection hiccup toast across repeated offline polls", async () => {
    const { doc } = installDomEnv();
    const statusCards = doc.registerElement("admin-status-cards", doc.createElement("div"));
    statusCards.appendChild(doc.createElement("div"));
    doc.registerElement("admin-console-panel", doc.createElement("section"));

    const toasts = [];
    let shouldFail = true;
    const origFetch = globalThis.fetch;
    globalThis.fetch = async () => {
      if (shouldFail) throw new Error("Network down");
      return {
        ok: true,
        status: 200,
        async json() {
          return { mode: "presentation", clients: [], trusted_devices: [], telemetry: { history: [] }, presentation: {}, rehearsal: {} };
        },
      };
    };

    try {
      const adminCtrl = createAdminController({
        basePath: "/tok",
        isAdminRoute: () => true,
        showToast: (m) => toasts.push(m),
        openModal: () => {},
        closeModal: () => {},
        hideRemoteUi: () => {},
        showRemoteUi: () => {},
      });
      adminCtrl.setAdminStatus(true);
      await adminCtrl.refreshIfOpen();
      await adminCtrl.refreshIfOpen();
      await adminCtrl.refreshIfOpen();
      assert.equal(toasts.filter((m) => m.includes("Connection hiccup")).length, 1);

      shouldFail = false;
      await adminCtrl.refreshIfOpen();
      assert.ok(toasts.some((m) => m.includes("Reconnected")));
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("admin_clients pins self card first, supports animated dropdown menus, and filters by role", () => {
    let clicked = 0;
    const wrap = createAnimatedDropdownMenu({
      label: "Actions",
      btnClass: "client-action-btn",
      items: [{ label: "Trust MAC", tone: "trust", onClick() { clicked += 1; } }],
    });
    document.body.appendChild(wrap);
    const trigger = wrap.querySelector(".custom-select-trigger");
    trigger.dispatchEvent({ type: "click", stopPropagation() {} });
    assert.equal(trigger.getAttribute("aria-expanded"), "true");
    const menu = document.body.querySelector(".custom-select-menu");
    assert.ok(menu);
    menu.querySelector(".custom-select-option").dispatchEvent({ type: "click", stopPropagation() {} });
    assert.equal(clicked, 1);

    const listEl = new FakeNode("div", { id: "admin-clients-list" });
    const searchEl = new FakeNode("input", { id: "admin-client-search" });
    searchEl.value = "";
    const posted = [];
    const clients = [
      { ip: "192.168.1.50", display_name: "Owl", role: "presenter", online: true, ws: true, muted: false, banned: false, requests: 3, last_seen_ago_s: 1, mac: "aa:bb:cc:dd:ee:02" },
      { ip: "192.168.1.10", display_name: "Fox", role: "admin", online: true, ws: true, muted: false, banned: false, requests: 9, last_seen_ago_s: 0, mac: "aa:bb:cc:dd:ee:01" },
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
    const cards = listEl.children.filter((n) => n.classList.contains("device-card"));
    assert.equal(cards.length, 2);
    assert.equal(cards[0].dataset.clientIp, "192.168.1.10");
    assert.ok(cards[0].classList.contains("is-self-card"));
    const roleSelect = cards[1].querySelector("select");
    roleSelect.value = "moderator";
    roleSelect.dispatchEvent({ type: "change" });
    assert.equal(posted[0].pathStr, "clients/role");
    assert.equal(posted[0].body.role, "moderator");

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
    assert.equal(listEl.children.filter((n) => n.classList.contains("device-card")).length, 1);
  });

  it("Settings LAN Diagnostics renders structured 4-tile card and i18n preserves full 7-locale parity", async () => {
    const { doc } = installDomEnv();
    let now = 1000;
    globalThis.performance = { now: () => (now += 12) };
    globalThis.fetch = async (url) => {
      if (String(url).includes("bytes=")) {
        return { ok: true, status: 200, text: async () => "x".repeat(24576) };
      }
      return { ok: true, status: 200, json: async () => ({ protocol_version: 2, telemetry: { ok: true } }) };
    };
    createStageUiController({
      basePath: "/tok",
      isAdminRoute: () => false,
      isWsOpen: () => true,
      showToast() {},
      haptic() {},
    });
    doc.getElementById("settings-test-conn-btn").click();
    await new Promise((r) => setTimeout(r, 15));
    const resEl = doc.getElementById("settings-test-conn-result");
    assert.equal(resEl.hidden, false);
    assert.equal(resEl.querySelectorAll(".lan-diag-tile").length, 4);
    assert.equal(resEl.querySelectorAll(".lan-diag-verdict").length, 1);

    // 7-locale parity & updated "Kick Clients" wording
    assert.equal(MESSAGES.en.kick_guests, "Kick Clients");
    const enKeys = Object.keys(MESSAGES.en);
    assert.ok(enKeys.length >= 280);
    for (const { code } of SUPPORTED_LOCALES) {
      for (const key of enKeys) {
        assert.ok(String(MESSAGES[code][key] || "").trim().length > 0, `Missing ${code}.${key}`);
      }
    }
    const host = new FakeNode("div");
    setLocale("uk", { persist: false });
    renderAdminHealthCharts(host, {
      history: [
        { ts: 1000, fps: 20, rtt_ms: 12, jitter_ms: 1, encode_ms: 1.92, kbps: 120 },
        { ts: 2000, fps: 22, rtt_ms: 14, jitter_ms: 2, encode_ms: 1.85, kbps: 130 },
      ],
      rtt_ms: { last: 14, p50: 13, p95: 14, jitter: 2 },
      encode_ms: { last: 1.85, avg: 1.88, p50: 1.85, p95: 1.92, fps: 22, kbps: 130, avg_kb: 12 },
    });
    const titles = host.querySelectorAll(".health-chart-title").map((n) => n.textContent);
    assert.ok(titles.includes(t("chart_preview_fps")));
    assert.ok(titles.includes(t("chart_encode_latency")));
    setLocale("en", { persist: false });
  });
});
