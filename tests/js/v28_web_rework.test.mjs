import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import { installDomEnv } from "./_dom_mock.mjs";
import { renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { MESSAGES, SUPPORTED_LOCALES } from "../../src/slider/web/i18n.js";
import { SAFE_VOLUME_LIMIT, createMediaDeckView } from "../../src/slider/web/media_nav_ui.js";
import { buildTabFaviconSvg, computeBrowserTabTitle } from "../../src/slider/web/tab_meta.js";

const WEB_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../src/slider/web");

describe("Slider v2.8 Web UI rework & parity", () => {
  it("supports Standby orange indicator in tab title and SVG favicon", () => {
    const title = computeBrowserTabTitle({
      baseTitle: "Slider",
      connectionStatus: "standby",
    });
    assert.ok(title.startsWith("[Standby]"));
    const svg = buildTabFaviconSvg({ connectionStatus: "standby" });
    assert.ok(svg.includes("#f59e0b"));
  });

  it("remounts Admin health charts automatically if container children were cleared", () => {
    const { doc } = installDomEnv();
    const container = doc.createElement("div");
    const telemetry = {
      rtt_ms: { avg: 8, min: 4, max: 14, jitter: 1.5, samples: 5 },
      encode_ms: { avg: 2.1, fps: 18.5, kbps: 420 },
      history: [{ ts: 1000, fps: 18.5, rtt_ms: 8, jitter_ms: 1.5, encode_ms: 2.1, kbps: 420 }],
    };
    renderAdminHealthCharts(container, telemetry);
    assert.ok(container._sliderChartsState);
    const firstGrid = container._sliderChartsState.grid;
    assert.ok(container.contains(firstGrid));

    // Simulate external text replacement (e.g. accidental i18n wipe)
    container.replaceChildren(doc.createElement("span"));
    assert.equal(container.contains(firstGrid), false);

    // Next telemetry render detects detached grid and remounts cleanly
    renderAdminHealthCharts(container, telemetry);
    assert.ok(container._sliderChartsState);
    assert.ok(container.contains(container._sliderChartsState.grid));
  });

  it("renders Media Deck icon-only sink button and enforces 60% safe volume threshold", () => {
    installDomEnv();
    assert.equal(SAFE_VOLUME_LIMIT, 60);
    const deck = createMediaDeckView({
      basePath: "/tok",
      actions: [
        { id: "play_pause", label: "Play", size: "large" },
        { id: "vol_down", label: "Vol -", size: "compact" },
        { id: "vol_up", label: "Vol +", size: "compact" },
      ],
      makeButton: (a) => {
        const b = document.createElement("button");
        b.dataset.actionId = a.id;
        return b;
      },
      useSlider: true,
      stageUiCtrl: null,
      openConfirm: async () => false,
      showToast: () => {},
      haptic: () => {},
    });
    const sinkNameEl = deck.element.querySelector(".media-sink-name");
    assert.ok(sinkNameEl.className.includes("sr-only"));
    const sinkBtn = deck.element.querySelector(".media-sink-btn");
    assert.ok((sinkBtn.title || "").includes("Speakers"));
    deck.destroy();
  });

  it("verifies v2.8 HTML, CSS, JS, and 7-locale i18n invariants", () => {
    const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
    const appJs = fs.readFileSync(path.join(WEB_DIR, "app.js"), "utf8");
    const adminCss = fs.readFileSync(path.join(WEB_DIR, "admin.css"), "utf8");
    const presenterCss = fs.readFileSync(path.join(WEB_DIR, "presenter.css"), "utf8");

    // Charts container does not carry data-i18n directly
    assert.ok(!html.includes('id="admin-health-charts" class="health-charts-host" data-i18n='));
    assert.ok(html.includes('id="admin-health-charts" class="health-charts-host"><span data-i18n="collecting_telemetry">'));

    // Auto-load logs removed manual Older / Newer buttons
    assert.ok(!html.includes('id="admin-logs-older-btn"'));
    assert.ok(!html.includes('id="admin-logs-newer-btn"'));

    // Disconnect on rotate wording
    assert.ok(html.includes("Disconnect on rotate: Off"));

    // Invite modal reworked with scroll body, Admin/Co-Presenter/Mod/Viewer, and 1-Use TTL selector
    assert.ok(html.includes('class="invite-scroll"'));
    assert.ok(html.includes('data-invite-val="admin"'));
    assert.ok(html.includes('id="invite-oneuse-ttl-select"'));
    assert.ok(!html.includes('data-invite-val="confidence"'));
    assert.ok(!html.includes('data-invite-val="captions"'));

    // Remote media controls opt-in toggle exists & Nav joystick passes string ID
    assert.ok(html.includes('id="settings-remote-media-btn"'));
    assert.ok(appJs.includes('typeof act === "string" ? act : act && act.id'));
    assert.ok(appJs.includes('server_standby'));
    assert.ok(presenterCss.includes(":not(.is-combined-remote)"));
    assert.ok(!adminCss.includes("grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr);"));

    // All 7 locales define new v2.8 keys
    const newKeys = [
      "disconnect_on_rotate",
      "action_disconnect",
      "show_media_controls",
      "server_standby_banner",
      "server_stopped_banner",
      "invite_default",
      "one_use_ttl_label",
      "one_use_invite",
      "safe_vol_hint",
    ];
    for (const loc of SUPPORTED_LOCALES) {
      const lang = loc.code;
      const dict = MESSAGES[lang];
      for (const k of newKeys) {
        assert.ok(typeof dict[k] === "string" && dict[k].length > 0, `Missing ${lang}.${k}`);
      }
      assert.ok(dict.high_vol_title.includes("60%"), `${lang}.high_vol_title should mention 60%`);
    }
  });

  it("renders compact single-line Remote media bar and supports draggable volume scrubbing", () => {
    installDomEnv();
    const deck = createMediaDeckView({
      basePath: "/tok",
      actions: [
        { id: "play_pause", label: "Play", size: "large" },
        { id: "vol_down", label: "Vol -", size: "compact" },
        { id: "vol_mute", label: "Mute", size: "compact" },
        { id: "vol_up", label: "Vol +", size: "compact" },
      ],
      makeButton: (a) => {
        const b = document.createElement("button");
        b.dataset.actionId = a.id;
        return b;
      },
      useSlider: true,
      compactBar: true,
      stageUiCtrl: null,
      openConfirm: async () => false,
      showToast: () => {},
      haptic: () => {},
    });

    assert.ok(deck.element.className.includes("is-compact-bar"));
    const bar = deck.element.querySelector(".media-compact-bar");
    assert.ok(bar);
    const playBtn = bar.querySelector(".media-compact-play-btn");
    assert.ok(playBtn);
    const sliderWrap = bar.querySelector(".media-slider-wrap");
    const rangeEl = bar.querySelector(".media-volume-slider");
    const badge = bar.querySelector(".media-vol-badge");
    rangeEl.getBoundingClientRect = () => ({ left: 0, width: 200, top: 0, height: 32 });

    // Scrub smoothly from 20% -> 45% via pointer events
    sliderWrap.dispatchEvent({
      type: "pointerdown",
      pointerId: 7,
      pointerType: "touch",
      clientX: 40,
      cancelable: true,
      preventDefault() {},
      stopPropagation() {},
    });
    assert.equal(rangeEl.value, "20");
    assert.equal(badge.textContent, "20%");

    sliderWrap.dispatchEvent({
      type: "pointermove",
      pointerId: 7,
      pointerType: "touch",
      clientX: 90,
      cancelable: true,
      preventDefault() {},
      stopPropagation() {},
    });
    assert.equal(rangeEl.value, "45");
    assert.equal(badge.textContent, "45%");

    sliderWrap.dispatchEvent({
      type: "pointerup",
      pointerId: 7,
      pointerType: "touch",
      clientX: 90,
    });

    // Switching to classic buttons keeps Play/Pause in the same compact bar
    deck.setUseSlider(false);
    assert.equal(bar.querySelector(".media-compact-slider-slot").hidden, true);
    assert.equal(bar.querySelector(".media-compact-buttons-bar").hidden, false);
    deck.destroy();
  });

  it("verifies v2.8.1 landscape Remote preview CSS and full-sheet touch swipe over slide cards", () => {
    const styleCss = fs.readFileSync(path.join(WEB_DIR, "style.css"), "utf8");
    const presenterCss = fs.readFileSync(path.join(WEB_DIR, "presenter.css"), "utf8");
    const drawerJs = fs.readFileSync(path.join(WEB_DIR, "presenter_drawer.js"), "utf8");
    const appJs = fs.readFileSync(path.join(WEB_DIR, "app.js"), "utf8");

    assert.ok(presenterCss.includes("body:not(.is-combined-remote) .preview-card"));
    assert.ok(styleCss.includes(".media-compact-bar"));
    assert.ok(styleCss.includes(".media-slider-wrap"));
    assert.ok(drawerJs.includes('"touchstart"') && drawerJs.includes('"touchmove"'));
    assert.ok(!drawerJs.includes('target.closest("input, select, button")'));
    assert.ok(appJs.includes(".media-slider-wrap"));
  });
});
