import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { installDomEnv } from "./_dom_mock.mjs";
import {
  SAFE_VOLUME_LIMIT,
  computeJoystickVector,
  createMediaDeckView,
  createNavJoystickView,
  createSinkIconSvg,
  shouldWarnHighVolume,
  sinkTypeLabel,
} from "../../src/slider/web/media_nav_ui.js";

describe("media_nav_ui.js (Media slider + >60% guard + spectrogram + Nav joystick)", () => {
  it("evaluates >60% ear-safety warning threshold and sink classification labels", () => {
    assert.equal(SAFE_VOLUME_LIMIT, 60);
    assert.equal(shouldWarnHighVolume(55, 50, false), false);
    assert.equal(shouldWarnHighVolume(60, 50, false), false);
    assert.equal(shouldWarnHighVolume(61, 50, false), true);
    assert.equal(shouldWarnHighVolume(85, 60, true), false);

    assert.equal(sinkTypeLabel("headphones"), "Headphones");
    assert.equal(sinkTypeLabel("bluetooth"), "Bluetooth Audio");
    assert.equal(sinkTypeLabel("hdmi"), "HDMI / TV");
    assert.equal(sinkTypeLabel("speakers"), "Speakers");
  });

  it("computes joystick cardinal directions, dead-zone, clamping, and tilt-scaled repeat rate", () => {
    const center = computeJoystickVector(5, 4, 80);
    assert.equal(center.direction, null);

    const rightGentle = computeJoystickVector(26, 4, 80);
    assert.equal(rightGentle.direction, "right");
    const rightFull = computeJoystickVector(120, 0, 80);
    assert.equal(rightFull.direction, "right");
    assert.equal(Math.round(rightFull.clampedX), 80);
    assert.ok(rightFull.repeatMs < rightGentle.repeatMs);

    assert.equal(computeJoystickVector(-60, 10, 80).direction, "left");
    assert.equal(computeJoystickVector(5, -60, 80).direction, "up");
    assert.equal(computeJoystickVector(5, 60, 80).direction, "down");
  });

  it("renders Media Deck with volume slider default, >60% confirm guard, sink icon, and opt-in spectrogram", async () => {
    installDomEnv();
    const posted = [];
    let confirmResult = false;
    let confirmCalls = 0;
    const prevFetch = globalThis.fetch;
    globalThis.fetch = async (url, opts) => {
      if (opts && opts.method === "POST") {
        const body = JSON.parse(opts.body);
        posted.push(body);
        return {
          ok: true,
          json: async () => ({
            ok: true,
            supported: true,
            volume: body.volume ?? 50,
            muted: Boolean(body.muted),
            sink_type: "headphones",
            sink_name: "Studio Headphones",
            stream_enabled: false,
            stream_available: true,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          supported: true,
          volume: 50,
          muted: false,
          sink_type: "headphones",
          sink_name: "Studio Headphones",
          stream_enabled: false,
          stream_available: true,
        }),
      };
    };

    try {
      let audioAllowed = false;
      const stageUiStub = {
        isRemoteAudioAllowed: () => audioAllowed,
        isRemoteAudioActive: () => false,
        getAudioAnalyser: () => null,
        toggleRemoteAudio: () => false,
      };
      const actions = [
        { id: "play_pause", label: "Play", size: "large" },
        { id: "media_prev", label: "Prev", size: "normal" },
        { id: "media_next", label: "Next", size: "normal" },
        { id: "vol_down", label: "Vol -", size: "compact" },
        { id: "mute", label: "Mute", size: "compact" },
        { id: "vol_up", label: "Vol +", size: "compact" },
      ];
      const makeButton = (a) => {
        const b = document.createElement("button");
        b.dataset.actionId = a.id;
        b.textContent = a.label;
        return b;
      };

      const deck = createMediaDeckView({
        basePath: "/tok",
        actions,
        makeButton,
        useSlider: true,
        stageUiCtrl: stageUiStub,
        openConfirm: async () => {
          confirmCalls += 1;
          return confirmResult;
        },
        showToast: () => {},
        haptic: () => {},
      });

      // Default: slider visible, classic buttons hidden, spectrogram hidden when Host Audio Stream is off
      const sliderCard = deck.element.querySelector(".media-volume-card");
      const volButtons = deck.element.querySelector(".media-vol-buttons");
      const specCard = deck.element.querySelector(".media-spectrogram-card");
      assert.equal(sliderCard.hidden, false);
      assert.equal(volButtons.hidden, true);
      assert.equal(specCard.hidden, true);

      // Enabling Host Audio Stream reveals spectrogram cleanly
      audioAllowed = true;
      deck.syncAudioStream();
      assert.equal(specCard.hidden, false);

      // Sink SVG renders safely across all sink types
      for (const s of ["headphones", "headset", "bluetooth", "hdmi", "usb", "speakers"]) {
        assert.equal(createSinkIconSvg(s, false).tagName.toLowerCase(), "svg");
      }

      // Attempting >60% volume when user cancels keeps volume capped at 60%
      const rangeEl = deck.element.querySelector(".media-volume-slider");
      rangeEl.value = "88";
      rangeEl.dispatchEvent({ type: "change" });
      await new Promise((r) => setTimeout(r, 10));
      assert.equal(confirmCalls, 1);
      assert.equal(rangeEl.value, "60");
      assert.equal(posted.at(-1).volume, 60);

      // Confirming >60% unlocks and posts requested volume
      confirmResult = true;
      rangeEl.value = "88";
      rangeEl.dispatchEvent({ type: "change" });
      await new Promise((r) => setTimeout(r, 10));
      assert.equal(confirmCalls, 2);
      assert.equal(rangeEl.value, "88");
      assert.equal(posted.at(-1).volume, 88);

      // Toggling Settings to Buttons mode hides slider & shows classic Vol-/Mute/Vol+ buttons
      deck.setUseSlider(false);
      assert.equal(sliderCard.hidden, true);
      assert.equal(volButtons.hidden, false);

      deck.destroy();
    } finally {
      globalThis.fetch = prevFetch;
    }
  });

  it("dispatches directional actions on drag and Enter on center tap in Navigation Joystick mode", () => {
    installDomEnv();
    const fired = [];
      const actions = [
        { id: "up", label: "Up", size: "normal" },
        { id: "left", label: "Left", size: "normal" },
        { id: "enter", label: "Enter", size: "normal" },
        { id: "right", label: "Right", size: "normal" },
        { id: "down", label: "Down", size: "normal" },
        { id: "space", label: "Space", size: "compact" },
        { id: "back", label: "Esc", size: "compact" },
      ];
      const makeButton = (a) => {
        const b = document.createElement("button");
        b.dataset.actionId = a.id;
        return b;
      };
      const joy = createNavJoystickView({
        actions,
        makeButton,
        triggerAction: (a) => fired.push(a.id),
        haptic: () => {},
      });
      const pad = joy.element.querySelector(".nav-joystick-pad");
      pad.getBoundingClientRect = () => ({ left: 0, top: 0, width: 200, height: 200 });

      // Drag right past dead-zone
      pad.dispatchEvent({ type: "pointerdown", pointerId: 1, clientX: 100, clientY: 100 });
      pad.dispatchEvent({ type: "pointermove", pointerId: 1, clientX: 165, clientY: 100 });
      pad.dispatchEvent({ type: "pointerup", pointerId: 1, clientX: 165, clientY: 100 });
      assert.deepEqual(fired, ["right"]);

      // Quick tap near center triggers Enter
      pad.dispatchEvent({ type: "pointerdown", pointerId: 2, clientX: 102, clientY: 98 });
      pad.dispatchEvent({ type: "pointerup", pointerId: 2, clientX: 103, clientY: 99 });
      assert.deepEqual(fired, ["right", "enter"]);

      // Footer holds Enter, Space, Esc on one horizontal bar
      const footer = joy.element.querySelector(".nav-joystick-footer");
      assert.equal(footer.children.length, 3);
      assert.deepEqual(
        footer.children.map((c) => c.dataset.actionId),
        ["enter", "space", "back"]
      );

      joy.destroy();
  });

  it("scopes Nav D-pad CSS grid-areas to .section-normal, exposes Media audio toggle, and smooths spectrogram", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const webDir = path.resolve(process.cwd(), "src/slider/web");
    const css = fs.readFileSync(path.join(webDir, "style.css"), "utf8");
    const adminJs = fs.readFileSync(path.join(webDir, "admin.js"), "utf8");
    const html = fs.readFileSync(path.join(webDir, "index.html"), "utf8");
    const stageJs = fs.readFileSync(path.join(webDir, "stage_ui.js"), "utf8");

    // 1. D-pad grid-area rules must NOT hijack .nav-joystick-footer buttons
    assert.ok(css.includes('.controls[data-mode="navigation"] .section-normal [data-action-id="enter"]'));
    assert.ok(!css.includes('.controls[data-mode="navigation"] [data-action-id="enter"]'));
    assert.ok(css.includes(".nav-joystick-footer > .btn"));

    // 2. Host Audio Stream exposed in Media mode in both Admin Console & Web Settings
    assert.ok(adminJs.includes('currentMode !== "remote" && currentMode !== "media"'));
    assert.ok(adminJs.includes('adminClipboardToggleBtn.hidden = currentMode !== "remote"'));
    assert.ok(html.includes('id="settings-media-audio-btn"'));

    // 3. Upgraded AnalyserNode parameters for smooth spectrogram
    assert.ok(stageJs.includes("an.fftSize = 128;"));
    assert.ok(stageJs.includes("an.smoothingTimeConstant = 0.86;"));

    // 4. Spectrogram draws smoothly with logarithmic bin mapping & spatial damping
    installDomEnv();
    const prevFetch = globalThis.fetch;
    const prevRaf = globalThis.requestAnimationFrame;
    const prevCancelRaf = globalThis.cancelAnimationFrame;
    const drawnHeights = [];
    try {
      globalThis.fetch = async () => ({
        ok: true,
        json: async () => ({ ok: true, available: true, volume: 45, muted: false, sink_type: "headphones", sink_name: "USB" }),
      });
      let scheduledCb = null;
      globalThis.requestAnimationFrame = (cb) => {
        scheduledCb = cb;
        return 1;
      };
      globalThis.cancelAnimationFrame = () => {
        scheduledCb = null;
      };
      const fakeAnalyser = {
        frequencyBinCount: 64,
        getByteFrequencyData(arr) {
          arr.fill(10);
          arr[4] = 220;
          arr[63] = 255; // noisy Nyquist spike must be ignored
        },
      };
      const deck = createMediaDeckView({
        actions: [{ id: "play_pause", label: "Play", size: "primary" }],
        basePath: "",
        makeButton: (a) => {
          const b = document.createElement("button");
          b.dataset.actionId = a.id;
          return b;
        },
        stageUiCtrl: {
          isRemoteAudioAllowed: () => true,
          isRemoteAudioActive: () => true,
          getAudioAnalyser: () => fakeAnalyser,
        },
        useSlider: true,
        haptic: () => {},
      });
      const canvas = deck.element.querySelector("canvas");
      canvas.getContext = () => ({
        clearRect() {},
        createLinearGradient: () => ({ addColorStop() {} }),
        beginPath() {},
        roundRect(_x, _y, _w, h) {
          drawnHeights.push(h);
        },
        fill() {},
        fillRect(_x, _y, _w, h) {
          drawnHeights.push(h);
        },
      });
      deck.syncAudioStream();
      if (scheduledCb) scheduledCb();
      assert.equal(drawnHeights.length, 24);
      // Last bar must stay smooth & bounded (not jumping to full height from Nyquist bin 63)
      assert.ok(drawnHeights[23] < 20, `expected smooth low edge bar, got ${drawnHeights[23]}`);
      deck.destroy();
    } finally {
      globalThis.fetch = prevFetch;
      globalThis.requestAnimationFrame = prevRaf;
      globalThis.cancelAnimationFrame = prevCancelRaf;
    }
  });

  it("clears mute-pop animation cleanly without looping on polls, styles square green/red Play/Pause morph, and hides own drawing tag", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const { drawFloatingAuthorTags } = await import("../../src/slider/web/presenter_annotate.js");

    // 1. Mute-pop removes is-mute-pop on animationend and reuses sink SVG node across polls
    installDomEnv();
    const prevFetch = globalThis.fetch;
    try {
      globalThis.fetch = async () => ({
        ok: true,
        json: async () => ({
          ok: true,
          supported: true,
          volume: 42,
          muted: false,
          sink_type: "speakers",
          sink_name: "Built-in Audio",
        }),
      });
      const deck = createMediaDeckView({
        basePath: "/tok",
        actions: [{ id: "play_pause", label: "Play", size: "compact" }],
        makeButton: (a) => {
          const b = document.createElement("button");
          b.dataset.actionId = a.id;
          return b;
        },
        useSlider: true,
        compactBar: true,
        haptic: () => {},
      });
      const sinkBtn = deck.element.querySelector(".media-sink-btn");
      const iconSlot = deck.element.querySelector(".media-sink-icon");
      sinkBtn.dispatchEvent({ type: "click" });
      assert.equal(sinkBtn.classList.contains("is-mute-pop"), true);
      const svgAfterClick = iconSlot.children[0];
      sinkBtn.dispatchEvent({ type: "animationend" });
      assert.equal(sinkBtn.classList.contains("is-mute-pop"), false);

      // Repeated status polls with identical (sink_type, muted) must NOT recreate the SVG node
      deck.applyStatus({ volume: 42, muted: true, sink_type: "speakers" });
      assert.equal(iconSlot.children[0], svgAfterClick);
      deck.destroy();
    } finally {
      globalThis.fetch = prevFetch;
    }

    // 2. Square 34x34 Remote Play/Pause CSS + dynamic green/red + Play/Pause SVG morph
    const webDir = path.resolve(process.cwd(), "src/slider/web");
    const css = fs.readFileSync(path.join(webDir, "style.css"), "utf8");
    const appJs = fs.readFileSync(path.join(webDir, "app.js"), "utf8");
    const annJs = fs.readFileSync(path.join(webDir, "presenter_annotate.js"), "utf8");
    assert.ok(css.includes('.controls[data-mode="remote"] .media-compact-bar .btn.media-compact-play-btn'));
    assert.ok(css.includes(".btn.btn-play-pause.is-playing"));
    assert.ok(css.includes(".btn.btn-play-pause.is-stopped"));
    assert.ok(css.includes(".play-pause-morph-svg .pp-icon-play"));
    assert.ok(appJs.includes("appendPlayPauseMorphIcon"));
    assert.ok(appJs.includes("getSelfName: () => lastKnownClientName"));
    assert.ok(annJs.includes("drawCanvas();\n      renderStageInkOverlay();"));

    // 3. drawFloatingAuthorTags hides self by IP or by display name while keeping peers visible
    const drawnTexts = [];
    const fakeCtx = {
      save() {},
      restore() {},
      beginPath() {},
      moveTo() {},
      arcTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      measureText: (s) => ({ width: s.length * 7 }),
      fillText(txt) {
        drawnTexts.push(txt);
      },
    };
    const drawers = [
      { client_id: "192.168.1.10", client_name: "Fox", x: 0.2, y: 0.3, color: "#3b82f6" },
      { client_id: "192.168.1.20", client_name: "Otter", x: 0.5, y: 0.5, color: "#10b981" },
    ];
    drawFloatingAuthorTags(fakeCtx, drawers, 800, 600, 600, "192.168.1.10", "");
    assert.deepEqual(drawnTexts, ["Otter"]);

    drawnTexts.length = 0;
    drawFloatingAuthorTags(fakeCtx, drawers, 800, 600, 600, "", "Fox");
    assert.deepEqual(drawnTexts, ["Otter"]);
  });
});
