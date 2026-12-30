import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  computeImagePanBounds,
  computeMinimapViewport,
  createZoomMinimap,
  minimapPointToPan,
} from "../../src/slider/web/minimap.js";
import {
  createAnnotateController,
  drawFloatingAuthorTags,
  eraseStrokesAt,
} from "../../src/slider/web/presenter_annotate.js";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";
import { createPresenterStageController } from "../../src/slider/web/presenter_stage.js";
import {
  buildTabFaviconSvg,
  computeBrowserTabTitle,
  createTabMetaController,
} from "../../src/slider/web/tab_meta.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(__dirname, "../../src/slider/web");

describe("Slide Paint, Eraser, Minimap, Tab Meta, PSF2 Keyframe & Slides/Notes Drawer", () => {
  it("computeBrowserTabTitle and buildTabFaviconSvg format titles and live status badges", () => {
    assert.equal(
      computeBrowserTabTitle({ baseTitle: "Presentation Remote", autoTitleMode: "off", deckName: "Q4.pptx", slideTitle: "Roadmap" }),
      "Presentation Remote"
    );
    assert.equal(computeBrowserTabTitle({ autoTitleMode: "deck", deckName: "Q4.pptx", slideTitle: "Roadmap" }), "Q4.pptx — Slider");
    assert.equal(computeBrowserTabTitle({ autoTitleMode: "slide", deckName: "Q4.pptx", slideTitle: "Roadmap" }), "Roadmap — Slider");
    assert.equal(
      computeBrowserTabTitle({ autoTitleMode: "auto", deckName: "Q4.pptx", slideTitle: "Roadmap", connectionStatus: "error", qaCount: 3 }),
      "[Offline] (3) Roadmap · Q4.pptx"
    );
    assert.ok(buildTabFaviconSvg({ connectionStatus: "connected", qaCount: 0 }).includes("#22c55e"));
    const offlineQaSvg = buildTabFaviconSvg({ connectionStatus: "error", qaCount: 14 });
    assert.ok(offlineQaSvg.includes("#ef4444") && offlineQaSvg.includes("9+"));

    const { doc } = installDomEnv();
    doc.head = doc.createElement("head");
    createTabMetaController().update({ autoTitleMode: "auto", deckName: "Deck.pptx", slideTitle: "Intro", connectionStatus: "connected", qaCount: 2 });
    assert.equal(doc.title, "(2) Intro · Deck.pptx");
  });

  it("minimap clamps portrait-phone zoom bounds and avoids canvas flicker on pan drag", () => {
    installDomEnv();
    globalThis.performance = { now: () => 1000 };

    const bounds = computeImagePanBounds({ scale: 2.0, containerW: 360, containerH: 640, mediaW: 1920, mediaH: 1080 });
    assert.ok(bounds.maxY < 80 && bounds.maxY > 45);
    const corner = minimapPointToPan({ normX: 0, normY: 0, scale: 2.0, containerW: 360, containerH: 640, mediaW: 1920, mediaH: 1080, originMode: "center" });
    assert.ok(corner.ty <= bounds.maxY + 0.01);
    assert.equal(computeMinimapViewport({ scale: 2.0, tx: 0, ty: 0, containerW: 360, containerH: 640, mediaW: 1920, mediaH: 1080, originMode: "center" }).widthPct, 50);

    // Zero-flicker canvas dimension preservation during pan
    const host = new FakeNode("div");
    let widthSetCount = 0;
    let clearCount = 0;
    let drawCount = 0;
    const fakeImg = { hidden: false, complete: true, naturalWidth: 1600, naturalHeight: 900 };
    const mm = createZoomMinimap({ containerEl: host, getSourceNodes: () => [fakeImg], onPanTo() {} });
    const canvas = mm.element.children[0];
    let _w = canvas.width;
    Object.defineProperty(canvas, "width", { get: () => _w, set: (v) => { widthSetCount += 1; _w = v; } });
    canvas.getContext = () => ({ clearRect: () => { clearCount += 1; }, drawImage: () => { drawCount += 1; } });

    mm.update({ scale: 2.0, tx: 0, ty: 0, containerW: 400, containerH: 225 });
    assert.equal(drawCount, 1);
    const wAfterFirst = widthSetCount;
    for (let i = 1; i <= 20; i += 1) {
      mm.update({ scale: 2.0, tx: i * 4, ty: i * 2, containerW: 400, containerH: 225 });
    }
    assert.equal(widthSetCount, wAfterFirst);
    assert.equal(clearCount, 1);
    fakeImg.complete = false;
    mm.update({ scale: 2.0, tx: 100, ty: 50, containerW: 400, containerH: 225, forceRedraw: true });
    assert.equal(clearCount, 1);
  });

  it("Slide Paint handles delta ink, 10% overflow cap, single-pass highlighter, eraser split & author tags", () => {
    // 1. Author tags hide local drawer's own pill
    const texts = [];
    drawFloatingAuthorTags(
      { save() {}, restore() {}, beginPath() {}, moveTo() {}, arcTo() {}, closePath() {}, fill() {}, stroke() {}, measureText: (s) => ({ width: s.length * 8 }), fillText: (t) => texts.push(t) },
      [
        { client_id: "192.168.0.10", client_name: "Fox", color: "#ef4444", x: 0.2, y: 0.3 },
        { client_id: "192.168.0.20", client_name: "Owl", color: "#38bdf8", x: 0.6, y: 0.5 },
      ],
      800, 450, 450, "192.168.0.10"
    );
    assert.deepEqual(texts, ["Owl"]);

    // 2. Partial stroke eraser splitting & non-admin RBAC
    const line = {
      id: "s1", tool: "pen", color: "#ef4444", width: 0.006, author: "192.168.1.10",
      points: [[0.1, 0.5], [0.2, 0.5], [0.3, 0.5], [0.4, 0.5], [0.5, 0.5], [0.6, 0.5], [0.7, 0.5]],
    };
    const split = eraseStrokesAt([line], [[0.4, 0.5]], 0.06, { selfIp: "192.168.1.10", allowAll: false });
    assert.equal(split.changed, true);
    assert.equal(split.strokes.length, 2);
    assert.equal(eraseStrokesAt([line], [[0.4, 0.5]], 0.06, { selfIp: "192.168.1.99", allowAll: false }).changed, false);

    // 3. Full controller: single-pass highlighter, stylus toggle, delta ink, 10% cap, and eraser WS op
    const { doc } = installDomEnv();
    const ops = [];
    const alphas = [];
    const mainCtx = {
      save() {}, restore() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, quadraticCurveTo() {}, arc() {}, fill() {}, setLineDash() {},
      stroke() { alphas.push(this.globalAlpha); ops.push({ type: "main-stroke", alpha: this.globalAlpha }); },
      drawImage() { ops.push({ type: "composite", alpha: this.globalAlpha }); },
      createRadialGradient() { return { addColorStop() {} }; },
      globalAlpha: 1, strokeStyle: "", fillStyle: "", lineCap: "round", lineJoin: "round", lineWidth: 2,
    };
    const scratchCtx = {
      clearRect() {}, save() {}, restore() {}, beginPath() {}, moveTo() {}, lineTo() {}, arc() {}, fill() {},
      stroke() { ops.push({ type: "scratch-stroke", alpha: this.globalAlpha }); },
    };
    const origCreate = doc.createElement.bind(doc);
    doc.createElement = (tag) => {
      const node = origCreate(tag);
      if (tag === "canvas") node.getContext = () => scratchCtx;
      return node;
    };

    const modal = doc.registerElement("annotate-modal", new FakeNode("div", "annotate-modal"));
    modal.hidden = false;
    modal.classList.add("is-open");
    const stage = doc.registerElement("annotate-stage", new FakeNode("div", "annotate-stage"));
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 500, height: 500 });
    const canvas = doc.registerElement("annotate-canvas", new FakeNode("canvas", "annotate-canvas"));
    canvas.width = 500;
    canvas.height = 500;
    canvas.getContext = () => mainCtx;
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 500, height: 500 });
    const sizeAnchor = doc.registerElement("annotate-size-anchor", new FakeNode("div", "annotate-size-anchor"));
    const stylusBtn = doc.registerElement("settings-stylus-pressure-btn", new FakeNode("button", "settings-stylus-pressure-btn"));
    const colorWrap = new FakeNode("div");
    const colorToggle = doc.registerElement("annotate-color-toggle", new FakeNode("button", "annotate-color-toggle"));
    colorWrap.appendChild(colorToggle);
    colorToggle.parentElement = colorWrap;

    const sent = [];
    const toasts = [];
    const ctrl = createAnnotateController({
      basePath: "/tok",
      isAdmin: () => true,
      sendWs: (msg) => { sent.push(msg); return true; },
      isWsOpen: () => true,
      postJson: async () => ({}),
      openModal: (m) => { m.hidden = false; },
      closeModal: (m) => { m.hidden = true; },
      haptic: () => {},
      showToast: (m) => toasts.push(m),
    });

    // Stylus pressure toggle hides manual brush size for pen/highlighter, keeps for laser
    ctrl.setStylusPressureEnabled(true);
    assert.equal(stylusBtn.textContent, "On");
    assert.equal(sizeAnchor.hidden, true);
    ctrl.setTool("laser");
    assert.equal(sizeAnchor.hidden, false);
    ctrl.setTool("highlighter");
    assert.equal(sizeAnchor.hidden, true);

    // Single-pass scratch highlighter composite at 0.34 alpha
    ops.length = 0;
    ctrl.applySnapshot({
      active_slide_key: "0:1",
      max_points_per_stroke: 50,
      strokes: [{ id: "hl1", tool: "highlighter", color: "#facc15", width: 0.032, points: [[0.1, 0.2, 0.8], [0.3, 0.2, 1.2], [0.5, 0.2, 0.9]] }],
    });
    assert.equal(ops.filter((o) => o.type === "composite").length, 1);
    assert.equal(ops.filter((o) => o.type === "composite")[0].alpha, 0.34);

    // Incremental deltas + 10% opacity cap
    ctrl.setTool("pen");
    ctrl.applySnapshot({ delta: true, op: "begin", active_slide_key: "0:1", stroke: { id: "rem1", tool: "pen", color: "#38bdf8", width: 0.005, points: [[0.1, 0.1]] } });
    ctrl.applySnapshot({ delta: true, op: "append", active_slide_key: "0:1", id: "rem1", points: [[0.2, 0.2], [0.3, 0.3]] });
    assert.equal(ctrl.getState().strokeCount, 2);

    canvas.dispatchEvent({ type: "pointerdown", pointerId: 1, clientX: 5, clientY: 5, preventDefault() {} });
    for (let i = 1; i <= 65; i += 1) {
      canvas.dispatchEvent({ type: "pointermove", pointerId: 1, clientX: 5 + i * 6, clientY: 5 + i * 2, preventDefault() {} });
    }
    assert.ok(alphas.some((a) => Math.abs(a - 0.1) < 0.001));
    assert.ok(toasts.some((m) => m.toLowerCase().includes("max line length")));
    canvas.dispatchEvent({ type: "pointerup", pointerId: 1, clientX: 400, clientY: 135, preventDefault() {} });

    // Eraser hides color picker & sends op='erase'
    ctrl.setTool("eraser");
    assert.equal(colorWrap.hidden, true);
    canvas.dispatchEvent({ type: "pointerdown", pointerId: 2, clientX: 50, clientY: 50, preventDefault() {} });
    canvas.dispatchEvent({ type: "pointermove", pointerId: 2, clientX: 150, clientY: 150, preventDefault() {} });
    canvas.dispatchEvent({ type: "pointerup", pointerId: 2, clientX: 150, clientY: 150, preventDefault() {} });
    assert.ok(sent.some((m) => m.op === "erase"));
  });

  it("presenter_stage requests WS keyframe on orphan PSF2 delta and drawer remembers Notes tab", async () => {
    const { doc } = installDomEnv();
    for (const id of ["window-icon", "preview-toggle-btn", "presenter-stage", "preview-card", "preview-empty", "preview-black", "preview-spinner", "preview-refresh-btn"]) {
      doc.registerElement(id, new FakeNode("div", id));
    }
    const origCreate = doc.createElement.bind(doc);
    doc.createElement = (tag) => {
      const el = origCreate(tag);
      if (tag === "canvas") { el.width = 0; el.height = 0; el.getContext = () => ({ drawImage() {} }); }
      return el;
    };
    globalThis.createImageBitmap = async () => ({ close() {} });

    let kfRequests = 0;
    const stage = createPresenterStageController({
      basePath: "/tok",
      onRequestKeyframe: () => { kfRequests += 1; return true; },
      getFlags: () => ({ presentationHud: false, pointerMode: true, isPresenting: false, isBlacked: false, previewEnabled: true, latestState: null }),
    });
    const buf = new ArrayBuffer(30);
    const bytes = new Uint8Array(buf);
    const view = new DataView(buf);
    bytes.set([0x50, 0x53, 0x46, 0x32], 0);
    view.setUint32(5, 1, false);
    view.setUint16(9, 640, false);
    view.setUint16(11, 360, false);
    bytes[13] = 1;
    view.setUint16(18, 64, false);
    view.setUint16(20, 64, false);
    view.setUint32(22, 4, false);
    bytes.set([0xff, 0xd8, 0xff, 0xd9], 26);

    stage.handleBinaryPreview(buf);
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(kfRequests, 1);
    stage.loadPreviewFrame(undefined, { force: true });
    assert.equal(kfRequests, 2);

    // Drawer persists Notes tab across close/reopen & updates live
    const modal = doc.registerElement("slides-modal", doc.createElement("div"));
    modal.hidden = true;
    const tabs = doc.registerElement("slides-drawer-tabs", doc.createElement("div"));
    const tabSlides = doc.registerElement("drawer-tab-slides", doc.createElement("button"));
    tabSlides.setAttribute("data-drawer-pane", "slides");
    const tabNotes = doc.registerElement("drawer-tab-notes", doc.createElement("button"));
    tabNotes.setAttribute("data-drawer-pane", "notes");
    tabs.appendChild(tabSlides);
    tabs.appendChild(tabNotes);
    const track = doc.registerElement("slides-pager-track", doc.createElement("div"));
    doc.registerElement("drawer-pane-slides", doc.createElement("div"));
    doc.registerElement("drawer-pane-notes", doc.createElement("div"));
    const notesBadge = doc.registerElement("notes-slide-badge", doc.createElement("span"));
    const notesBody = doc.registerElement("speaker-notes-body", doc.createElement("div"));
    doc.registerElement("slides-grid", doc.createElement("div"));
    const jumpSelect = doc.registerElement("jump-mode-select", doc.createElement("select"));
    jumpSelect.value = "digits_enter";

    const drawer = createPresenterDrawerController({
      basePath: "/tok",
      openModal: (m) => { m.hidden = false; },
      closeModal: (m) => { m.hidden = true; },
      haptic: () => {},
      onJumpToSlide: async () => true,
      onUpdateSlideSettings: () => {},
      onOpened: () => {},
    });
    drawer.open(null, { deck_id: 1, current_slide: 1, total_slides: 5, current_notes: "Intro note", slides: [{ number: 1, title: "Intro", notes: "Intro note" }] });
    drawer.setDrawerPane("notes");
    drawer.closeIfOpen();
    drawer.open(null, { deck_id: 1, current_slide: 2, total_slides: 5, current_notes: "Slide 2 note", slides: [{ number: 2, title: "Demo", notes: "Slide 2 note" }] });
    assert.equal(tabNotes.classList.contains("active"), true);
    assert.equal(track.style.transform, "translateX(-50%)");
    assert.equal(notesBody.textContent, "Slide 2 note");
    drawer.syncSlideControls({ deck_id: 1, current_slide: 3, total_slides: 5, current_notes: "Live slide 3", slides: [] });
    assert.equal(notesBody.textContent, "Live slide 3");
    assert.equal(notesBadge.textContent, "3 / 5");

    // In deck_open editor phase, All Slides still renders crisp slide thumbnail previews
    const grid = doc.getElementById("slides-grid");
    drawer.syncSlideControls({
      deck_id: 7,
      deck_name: "ElectroHub.pptx",
      presentation_phase: "deck_open",
      in_slideshow: false,
      thumbs_ready: true,
      thumbs_loading: false,
      current_slide: 1,
      total_slides: 2,
      slides: [
        { number: 1, title: "Cover", has_thumbnail: true },
        { number: 2, title: "Agenda", has_thumbnail: false },
      ],
    });
    assert.equal(grid.children.length, 2);
    const thumbImg0 = grid.children[0].querySelector(".slide-thumb");
    const thumbImg1 = grid.children[1].querySelector(".slide-thumb");
    assert.ok(thumbImg0);
    assert.ok(thumbImg1);
    assert.equal(thumbImg0.src, "/tok/api/slides/1/thumb?d=7");
    assert.equal(thumbImg1.src, "/tok/api/slides/2/thumb?d=7");

    // Paint button gated strictly to active presenting slideshow
    const appSrc = fs.readFileSync(path.join(WEB_DIR, "app.js"), "utf8");
    assert.match(
      appSrc,
      /function isSlideshowPresenting\(\)\s*\{\s*return currentPresentationPhase === "presenting" \|\| currentPresentationPhase === "deck_open";\s*\}/
    );
  });
});
