import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, it } from "node:test";
import { renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { buildStatusSections, updateStatusCardsInPlace } from "../../src/slider/web/admin_status.js";
import { MESSAGES, setLocale, SUPPORTED_LOCALES, t } from "../../src/slider/web/i18n.js";
import { createZoomMinimap } from "../../src/slider/web/minimap.js";
import { createStageUiController } from "../../src/slider/web/stage_ui.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

const WEB_DIR = path.resolve(import.meta.dirname, "../../src/slider/web");

describe("v2.7 Web polish: zero-flicker minimap, smooth charts, grouped Overview, LAN Diagnostics & i18n", () => {
  beforeEach(() => {
    installDomEnv();
    setLocale("en", { persist: false });
    globalThis.performance = { now: () => 1000 };
  });

  it("zoom minimap avoids redundant canvas dimension resets during pan drag (no flicker)", () => {
    const host = new FakeNode("div");
    let widthSetCount = 0;
    let clearCount = 0;
    let drawCount = 0;
    const fakeImg = { hidden: false, complete: true, naturalWidth: 1600, naturalHeight: 900 };
    const mm = createZoomMinimap({
      containerEl: host,
      getSourceNodes: () => [fakeImg],
      onPanTo() {},
    });
    const canvas = mm.element.children[0];
    let _w = canvas.width;
    Object.defineProperty(canvas, "width", {
      get: () => _w,
      set: (v) => {
        widthSetCount += 1;
        _w = v;
      },
    });
    canvas.getContext = () => ({
      clearRect: () => {
        clearCount += 1;
      },
      drawImage: () => {
        drawCount += 1;
      },
    });

    // First zoom update resizes & draws once
    mm.update({ scale: 2.0, tx: 0, ty: 0, containerW: 400, containerH: 225 });
    assert.equal(drawCount, 1);
    const wAfterFirst = widthSetCount;

    // 20 rapid pan frames at the same media aspect must NEVER reset canvas.width or wipe canvas!
    for (let i = 1; i <= 20; i += 1) {
      mm.update({ scale: 2.0, tx: i * 4, ty: i * 2, containerW: 400, containerH: 225 });
    }
    assert.equal(widthSetCount, wAfterFirst);
    assert.equal(clearCount, 1);

    // Mid-load image (complete=false) does NOT wipe the previously painted thumbnail
    fakeImg.complete = false;
    mm.update({ scale: 2.0, tx: 100, ty: 50, containerW: 400, containerH: 225, forceRedraw: true });
    assert.equal(clearCount, 1);
  });

  it("buildStatusSections removes static build fields and groups live Server Overview into sub-blocks", () => {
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
    const k2 = updateStatusCardsInPlace(container, sections, k1);
    assert.equal(k2, k1);
  });

  it("Admin header puts Share QR on the same bar as Remote and removes duplicate Admin Console text", () => {
    const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
    assert.ok(!html.includes('id="admin-status-summary"'), "Duplicate Admin Console toolbar summary should be removed");
    const barMatch = html.match(/<div class="admin-page-bar">[\s\S]*?<\/div>\s*<\/div>/);
    assert.ok(barMatch, "Expected .admin-page-bar container");
    assert.ok(barMatch[0].includes('id="admin-back-link"'));
    assert.ok(barMatch[0].includes('id="admin-invite-btn"'));
  });

  it("Settings LAN Diagnostics renders structured 4-tile card on Test Connection", async () => {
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
    const btn = doc.getElementById("settings-test-conn-btn");
    const resEl = doc.getElementById("settings-test-conn-result");
    btn.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(resEl.hidden, false);
    assert.equal(resEl.querySelectorAll(".lan-diag-tile").length, 4);
    assert.equal(resEl.querySelectorAll(".lan-diag-verdict").length, 1);
  });

  it("Web Admin charts localize titles/legends and preserve comprehensive 7-locale i18n parity", () => {
    const enKeys = Object.keys(MESSAGES.en);
    assert.ok(enKeys.length >= 280, `Expected >=280 i18n keys, got ${enKeys.length}`);
    for (const { code } of SUPPORTED_LOCALES) {
      const dict = MESSAGES[code];
      for (const key of enKeys) {
        assert.ok(
          Object.prototype.hasOwnProperty.call(dict, key) && String(dict[key]).trim().length > 0,
          `Missing ${code}.${key}`
        );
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
