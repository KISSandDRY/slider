import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  classifyTwoFingerGesture,
  computeScrollDelta,
  createPointerController,
  isDoubleTapCandidate,
} from "../../src/slider/web/remote_pad.js";
import { installDomEnv } from "./_dom_mock.mjs";

function makeTouch(id, x, y) {
  return { identifier: id, clientX: x, clientY: y };
}

describe("remote_pad.js multi-touch gestures", () => {
  beforeEach(() => {
    installDomEnv();
    globalThis.performance = { now: () => Date.now() };
  });

  it("classifies 2-finger pinch vs 2D pan and computes scroll direction signs", () => {
    assert.equal(classifyTwoFingerGesture(4, 5), null);
    assert.equal(classifyTwoFingerGesture(20, 4), "scroll");
    assert.equal(classifyTwoFingerGesture(4, 22), "zoom");

    // Natural scroll: finger down (+dy) -> +dy (up), finger left (-dx) -> +dx (right)
    const nat = computeScrollDelta(-14, 14, "natural", 1.0);
    assert.equal(nat.dx, 1);
    assert.equal(nat.dy, 1);

    // Regular scroll reverses both axes
    const reg = computeScrollDelta(-14, 14, "regular", 1.0);
    assert.equal(reg.dx, -1);
    assert.equal(reg.dy, -1);

    assert.equal(isDoubleTapCandidate({ at: 1000, x: 50, y: 50 }, 60, 55, 1150), true);
    assert.equal(isDoubleTapCandidate({ at: 1000, x: 50, y: 50 }, 120, 55, 1150), false);
    assert.equal(isDoubleTapCandidate({ at: 1000, x: 50, y: 50 }, 52, 52, 1500), false);
  });

  it("dispatches 2D diagonal scroll, pinch-zoom, double-tap-drag, and drag-lock safely", () => {
    const { doc } = installDomEnv();
    const wsSent = [];
    const ctrl = createPointerController({
      sendWs: (msg) => {
        wsSent.push(msg);
        return true;
      },
      isWsOpen: () => true,
      postJson: async () => ({}),
      postFastMouse: async () => true,
      setStatus() {},
      haptic() {},
      openModal() {},
      closeModal() {},
      isTouchDevice: () => true,
    });
    ctrl.applyConfig({ pointer_mode: true, scroll_mode: "natural" });
    const surface = doc.getElementById("pointer-surface");
    const dragBtn = doc.getElementById("mouse-drag-btn");

    // 1) Drag-lock button toggles md -> mu and highlights surface
    dragBtn.click();
    assert.equal(ctrl.isDragging(), true);
    assert.equal(surface.classList.contains("is-dragging"), true);
    assert.deepEqual(wsSent.at(-1), { t: "md", button: "left" });

    ctrl.releaseDrag();
    assert.equal(ctrl.isDragging(), false);
    assert.equal(surface.classList.contains("is-dragging"), false);
    assert.deepEqual(wsSent.at(-1), { t: "mu", button: "left" });

    // 2) Double-tap-and-drag: quick tap, then touch down + move -> md, move, lift -> mu
    wsSent.length = 0;
    surface.dispatchEvent("touchstart", { touches: [makeTouch(1, 100, 100)] });
    surface.dispatchEvent("touchend", { touches: [], changedTouches: [makeTouch(1, 100, 100)] });
    assert.deepEqual(wsSent[0], { t: "c", button: "left" });

    surface.dispatchEvent("touchstart", { touches: [makeTouch(2, 104, 102)] });
    surface.dispatchEvent("touchmove", { touches: [makeTouch(2, 124, 112)] });
    assert.ok(wsSent.some((m) => m.t === "md" && m.button === "left"));
    assert.equal(ctrl.isDragging(), true);

    surface.dispatchEvent("touchend", { touches: [], changedTouches: [makeTouch(2, 124, 112)] });
    assert.ok(wsSent.some((m) => m.t === "mu" && m.button === "left"));
    assert.equal(ctrl.isDragging(), false);

    // 3) 2-finger diagonal scroll emits both dx and dy
    wsSent.length = 0;
    surface.dispatchEvent("touchstart", {
      touches: [makeTouch(10, 100, 100), makeTouch(11, 160, 100)],
    });
    surface.dispatchEvent("touchmove", {
      touches: [makeTouch(10, 70, 130), makeTouch(11, 130, 130)],
    });
    surface.dispatchEvent("touchend", { touches: [], changedTouches: [] });
    const scrollMsg = wsSent.find((m) => m.t === "s");
    assert.ok(scrollMsg, "expected 2D scroll message");
    assert.ok(scrollMsg.dx > 0, "dragging left in natural mode scrolls right (+dx)");
    assert.ok(scrollMsg.dy > 0, "dragging down in natural mode scrolls up (+dy)");

    // 4) 2-finger pinch-out emits continuous optical pinch begin -> update(scale>1) -> end
    wsSent.length = 0;
    surface.dispatchEvent("touchstart", {
      touches: [makeTouch(20, 100, 100), makeTouch(21, 140, 100)],
    });
    surface.dispatchEvent("touchmove", {
      touches: [makeTouch(20, 60, 100), makeTouch(21, 180, 100)],
    });
    surface.dispatchEvent("touchend", { touches: [], changedTouches: [] });
    const pinchMsgs = wsSent.filter((m) => m.t === "zp");
    assert.ok(pinchMsgs.some((m) => m.phase === "begin"), "expected pinch begin");
    assert.ok(
      pinchMsgs.some((m) => m.phase === "update" && m.scale > 1.0),
      "expected pinch update with scale > 1"
    );
    assert.ok(pinchMsgs.some((m) => m.phase === "end"), "expected pinch end");

    // 5) Toggle button starts hidden by default in remote mode, then shows/hides physical mouse buttons
    const mouseRow = doc.getElementById("mouse-buttons");
    const toggleBtn = doc.getElementById("mouse-btns-toggle-btn");
    assert.equal(mouseRow.hidden, true);
    assert.equal(ctrl.isMouseButtonsVisible(), false);
    toggleBtn.click();
    assert.equal(mouseRow.hidden, false);
    assert.equal(ctrl.isMouseButtonsVisible(), true);
    toggleBtn.click();
    assert.equal(mouseRow.hidden, true);
  });

  it("presentation laser surface emits only visual laser frames (no OS mouse/click/scroll)", () => {
    const { doc } = installDomEnv();
    const wsSent = [];
    const ctrl = createPointerController({
      sendWs: (msg) => {
        wsSent.push(msg);
        return true;
      },
      isWsOpen: () => true,
      postJson: async () => ({}),
      postFastMouse: async () => true,
      setStatus() {},
      haptic() {},
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      isTouchDevice: () => true,
    });
    ctrl.applyConfig({ pointer_mode: false, scroll_mode: "natural" });
    ctrl.openLaserModal(null);

    const laserSurface = doc.getElementById("laser-surface");
    laserSurface.dispatchEvent("touchstart", { touches: [makeTouch(1, 100, 100)] });
    laserSurface.dispatchEvent("touchmove", { touches: [makeTouch(1, 140, 120)] });
    laserSurface.dispatchEvent("touchend", { touches: [], changedTouches: [makeTouch(1, 140, 120)] });

    assert.ok(wsSent.length >= 2);
    assert.ok(
      wsSent.every((m) => m.t === "lz"),
      `expected only visual laser frames, got ${JSON.stringify(wsSent)}`
    );
    assert.equal(wsSent[0].active, true);
    assert.equal(wsSent.at(-1).active, false);
  });
});
