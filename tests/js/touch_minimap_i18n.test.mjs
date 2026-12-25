import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import { getLocale, setLocale, SUPPORTED_LOCALES, t } from "../../src/slider/web/i18n.js";
import {
  computeMinimapViewport,
  createZoomMinimap,
  minimapPointToPan,
} from "../../src/slider/web/minimap.js";
import {
  createAnnotateController,
  extractStylusPressure,
} from "../../src/slider/web/presenter_annotate.js";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";
import { createPointerController } from "../../src/slider/web/remote_pad.js";
import { installDomEnv } from "./_dom_mock.mjs";

function makeTouch(id, x, y) {
  return { identifier: id, clientX: x, clientY: y };
}

describe("Zoom minimap, Direct Touch, sticky keyboard modifiers, stylus pressure, OLED & i18n", () => {
  beforeEach(() => {
    installDomEnv();
    setLocale("en", { persist: false });
    globalThis.performance = { now: () => Date.now() };
  });

  it("computeMinimapViewport & minimapPointToPan handle center and topleft origins cleanly", () => {
    const centerVp = computeMinimapViewport({
      scale: 2.0,
      tx: 0,
      ty: 0,
      containerW: 400,
      containerH: 200,
      originMode: "center",
    });
    assert.ok(Math.abs(centerVp.leftPct - 25) < 0.01);
    assert.ok(Math.abs(centerVp.topPct - 25) < 0.01);
    assert.ok(Math.abs(centerVp.widthPct - 50) < 0.01);
    assert.ok(Math.abs(centerVp.heightPct - 50) < 0.01);

    // Clicking top-left corner (0, 0) in center origin moves pan positive (maxPan = 200, 100)
    const pCenter = minimapPointToPan({
      normX: 0,
      normY: 0,
      scale: 2.0,
      containerW: 400,
      containerH: 200,
      originMode: "center",
    });
    assert.ok(Math.abs(pCenter.tx - 200) < 0.01);
    assert.ok(Math.abs(pCenter.ty - 100) < 0.01);

    // Top-left origin (Presentation Paint)
    const tlVp = computeMinimapViewport({
      scale: 2.0,
      tx: -200,
      ty: -100,
      containerW: 400,
      containerH: 200,
      originMode: "topleft",
    });
    assert.ok(Math.abs(tlVp.leftPct - 25) < 0.01);
    assert.ok(Math.abs(tlVp.topPct - 25) < 0.01);

    const pTl = minimapPointToPan({
      normX: 0.5,
      normY: 0.5,
      scale: 2.0,
      containerW: 400,
      containerH: 200,
      originMode: "topleft",
    });
    assert.ok(Math.abs(pTl.tx - -200) < 0.01);
    assert.ok(Math.abs(pTl.ty - -100) < 0.01);

    // createZoomMinimap stays hidden at 1x and shows at 2.5x
    const host = document.createElement("div");
    let lastPan = null;
    const mm = createZoomMinimap({
      containerEl: host,
      originMode: "center",
      onPanTo: (tx, ty) => {
        lastPan = { tx, ty };
      },
    });
    mm.update({ scale: 1.0, tx: 0, ty: 0, containerW: 400, containerH: 200 });
    assert.equal(mm.element.hidden, true);
    mm.update({ scale: 2.5, tx: 0, ty: 0, containerW: 400, containerH: 200 });
    assert.equal(mm.element.hidden, false);
    assert.equal(lastPan, null);
  });

  it("supports Direct Touch tap-to-click, quick double-tap right-click, and sticky keyboard modifiers", async () => {
    const { doc } = installDomEnv();
    globalThis.window.innerWidth = 900;
    const wsSent = [];
    const keysSent = [];
    let nowMs = 1000;
    globalThis.performance = { now: () => nowMs };

    const previewCard = doc.getElementById("preview-card");
    previewCard.getBoundingClientRect = () => ({
      left: 0,
      top: 0,
      width: 1000,
      height: 500,
    });
    const previewImg = doc.getElementById("preview-img");
    previewImg.naturalWidth = 1000;
    previewImg.naturalHeight = 500;
    previewCard.appendChild(previewImg);

    const modsEl = doc.getElementById("kbd-mods");
    const ctrlBtn = doc.createElement("button");
    ctrlBtn.setAttribute("data-kbd-mod", "ctrl");
    modsEl.appendChild(ctrlBtn);

    const ctrl = createPointerController({
      sendWs: (msg) => {
        wsSent.push(msg);
        return true;
      },
      isWsOpen: () => true,
      postJson: async (path, body) => {
        if (path === "/api/key" || path === "/api/keys") {
          keysSent.push(body);
        }
        return {};
      },
      postFastMouse: async () => true,
      setStatus() {},
      haptic() {},
      openModal() {},
      closeModal() {},
      isTouchDevice: () => true,
    });
    ctrl.applyConfig({
      pointer_mode: true,
      scroll_mode: "natural",
      keyboard_shortcuts: [
        { label: "Save", keys: ["ctrl", "s"] },
        { label: "Esc", keys: ["escape"] },
      ],
    });
    // Wide touch screen defaults to direct touch and mouse buttons hidden by default
    assert.equal(doc.body.classList.contains("is-mouse-btns-hidden"), true);

    // Single tap at (250, 125) on 1000x500 card -> normalized (0.25, 0.25) left tap-click
    previewCard.dispatchEvent("touchstart", { touches: [makeTouch(1, 250, 125)] });
    nowMs += 40;
    previewCard.dispatchEvent("touchend", { touches: [], changedTouches: [makeTouch(1, 250, 125)] });
    const leftTap = wsSent.find((m) => m.t === "tc" && m.button === "left");
    assert.ok(leftTap, "expected direct tap left-click message");
    assert.ok(Math.abs(leftTap.x - 0.25) < 0.02);
    assert.ok(Math.abs(leftTap.y - 0.25) < 0.02);

    // Quick second tap within 220ms at same spot -> right-click!
    wsSent.length = 0;
    nowMs += 90;
    previewCard.dispatchEvent("touchstart", { touches: [makeTouch(2, 252, 126)] });
    nowMs += 30;
    previewCard.dispatchEvent("touchend", { touches: [], changedTouches: [makeTouch(2, 252, 126)] });
    const rightTap = wsSent.find((m) => m.t === "tc" && m.button === "right");
    assert.ok(rightTap, "expected quick double-tap to emit right-click");

    // Custom keyboard shortcuts rendered dynamically
    const shortcutsEl = doc.getElementById("kbd-shortcuts");
    assert.equal(shortcutsEl.children.length, 2);
    assert.equal(shortcutsEl.children[0].textContent, "Save");

    // Sticky Ctrl modifier combines with typed character "c" -> ["ctrl", "c"]
    modsEl.dispatchEvent("click", { target: ctrlBtn });
    assert.equal(ctrlBtn.classList.contains("active"), true);
    const kbdInput = doc.getElementById("kbd-input");
    kbdInput.value = "c";
    kbdInput.dispatchEvent("input", {});
    await new Promise((r) => setTimeout(r, 0));
    assert.ok(
      wsSent.some((m) => m.t === "kk" && Array.isArray(m.keys) && m.keys.join("+") === "ctrl+c"),
      "expected sticky ctrl+c combo dispatch"
    );
    assert.equal(ctrlBtn.classList.contains("active"), false, "modifier clears after combo send");
  });

  it("extractStylusPressure reads pen pressure and global OLED toggle sets body.is-oled", () => {
    assert.equal(extractStylusPressure({ pointerType: "mouse", pressure: 0.5 }), null);
    assert.equal(extractStylusPressure({ pointerType: "touch", pressure: 0.5 }), null);
    assert.ok(Math.abs(extractStylusPressure({ pointerType: "pen", pressure: 0.5 }) - 1.05) < 0.01);
    assert.ok(extractStylusPressure({ pointerType: "pen", pressure: 1.0 }) > 1.7);
    assert.ok(extractStylusPressure({ pointerType: "pen", pressure: 0.02 }) >= 0.35);

    const { doc } = installDomEnv();
    // Light theme white swatch adaptation on annotate controller
    doc.documentElement.setAttribute("data-theme", "light");
    const swatches = doc.getElementById("annotate-colors");
    const whiteBtn = doc.createElement("button");
    whiteBtn.setAttribute("data-annotate-color", "#ffffff");
    whiteBtn.style.backgroundColor = "#ffffff";
    swatches.appendChild(whiteBtn);
    createAnnotateController({
      sendWs: () => true,
      postJson: async () => ({}),
      openModal() {},
      closeModal() {},
      haptic() {},
      showToast() {},
    });
    assert.equal(whiteBtn.getAttribute("data-annotate-color"), "#0f172a");

    // Global OLED toggle sets both body.is-oled and body.is-notes-oled
    createPresenterDrawerController({
      basePath: "",
      openModal() {},
      closeModal() {},
      haptic() {},
      onJumpToSlide: async () => true,
      onUpdateSlideSettings: async () => ({}),
    });
    const oledBtn = doc.getElementById("settings-notes-oled");
    oledBtn.click();
    assert.equal(doc.body.classList.contains("is-oled"), true);
    assert.equal(doc.body.classList.contains("is-notes-oled"), true);
    assert.equal(oledBtn.textContent, "On");
  });

  it("dispatches slider:localechange and translates admin/remote keys across all 7 locales", () => {
    let eventLocale = "";
    window.addEventListener("slider:localechange", (e) => {
      eventLocale = e && e.detail ? String(e.detail) : "";
    });
    for (const entry of SUPPORTED_LOCALES) {
      const code = typeof entry === "string" ? entry : entry.code;
      setLocale(code, { persist: false });
      assert.equal(getLocale(), code);
      assert.equal(eventLocale, code);
      for (const key of ["on", "off", "pointer_direct", "wrap_lines", "lock_latest", "black_screen"]) {
        assert.ok(t(key, "").length > 0, `Missing translation for ${code}.${key}`);
      }
    }
    setLocale("en", { persist: false });
  });
});
