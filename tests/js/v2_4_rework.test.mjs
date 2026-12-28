import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { installDomEnv } from "./_dom_mock.mjs";
import { createAnnotateController, eraseStrokesAt } from "../../src/slider/web/presenter_annotate.js";
import { createAdminController } from "../../src/slider/web/admin.js";

describe("v2.4 Web rework: Slide Paint Eraser brush & offline toast deduplication", () => {
  it("eraseStrokesAt splits touched stroke partially and removes fully covered stroke", () => {
    const line = {
      id: "s1",
      tool: "pen",
      color: "#ef4444",
      width: 0.006,
      author: "192.168.1.10",
      points: [
        [0.1, 0.5],
        [0.2, 0.5],
        [0.3, 0.5],
        [0.4, 0.5],
        [0.5, 0.5],
        [0.6, 0.5],
        [0.7, 0.5],
      ],
    };
    const res = eraseStrokesAt([line], [[0.4, 0.5]], 0.06, { selfIp: "192.168.1.10", allowAll: false });
    assert.equal(res.changed, true);
    assert.equal(res.strokes.length, 2, "Expected stroke split into left and right pieces");
    assert.ok(res.strokes[0].points.every((p) => p[0] < 0.4));
    assert.ok(res.strokes[1].points.every((p) => p[0] > 0.4));

    // Respects non-admin ownership check
    const blocked = eraseStrokesAt([line], [[0.4, 0.5]], 0.06, {
      selfIp: "192.168.1.99",
      allowAll: false,
    });
    assert.equal(blocked.changed, false);
    assert.equal(blocked.strokes.length, 1);
  });

  it("presenter_annotate eraser tool hides color picker, erases locally, and emits op='erase'", () => {
    const { doc } = installDomEnv();
    const mockCtx = {
      save() {},
      restore() {},
      clearRect() {},
      beginPath() {},
      moveTo() {},
      lineTo() {},
      quadraticCurveTo() {},
      arc() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      globalAlpha: 1,
      strokeStyle: "",
      fillStyle: "",
      lineCap: "round",
      lineJoin: "round",
      lineWidth: 2,
    };

    const modal = doc.registerElement("annotate-modal", doc.createElement("div"));
    modal.hidden = false;
    modal.classList.add("is-open");
    const stage = doc.registerElement("annotate-stage", doc.createElement("div"));
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 500, height: 500 });
    const canvas = doc.registerElement("annotate-canvas", doc.createElement("canvas"));
    canvas.width = 500;
    canvas.height = 500;
    canvas.getContext = () => mockCtx;
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 500, height: 500 });
    const colorWrap = doc.createElement("div");
    const colorToggle = doc.registerElement("annotate-color-toggle", doc.createElement("button"));
    colorWrap.appendChild(colorToggle);
    colorToggle.parentElement = colorWrap;
    doc.body.appendChild(modal);
    doc.body.appendChild(stage);
    doc.body.appendChild(canvas);
    doc.body.appendChild(colorWrap);

    const sent = [];
    const ctrl = createAnnotateController({
      basePath: "/tok",
      isAdmin: () => true,
      sendWs: (msg) => {
        sent.push(msg);
        return true;
      },
      isWsOpen: () => true,
      postJson: async () => ({}),
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      haptic: () => {},
      showToast: () => {},
    });

    ctrl.applySnapshot({
      active_slide_key: "0:1",
      strokes: [
        {
          id: "st1",
          tool: "pen",
          color: "#ef4444",
          width: 0.006,
          points: [
            [0.2, 0.2],
            [0.25, 0.2],
          ],
        },
      ],
    });
    assert.equal(ctrl.getState().strokeCount, 1);

    ctrl.setTool("eraser");
    assert.equal(ctrl.getState().tool, "eraser");
    assert.equal(colorWrap.hidden, true);

    canvas.dispatchEvent({ type: "pointerdown", pointerId: 1, clientX: 100, clientY: 100, preventDefault() {} });
    canvas.dispatchEvent({ type: "pointermove", pointerId: 1, clientX: 130, clientY: 100, preventDefault() {} });
    canvas.dispatchEvent({ type: "pointerup", pointerId: 1, clientX: 130, clientY: 100, preventDefault() {} });

    assert.equal(ctrl.getState().strokeCount, 0);
    assert.ok(sent.some((m) => m.op === "erase"), "Expected op='erase' message over WS");
  });

  it("admin console emits Connection hiccup toast only once across repeated offline polls", async () => {
    const { doc } = installDomEnv();
    const statusCards = doc.registerElement("admin-status-cards", doc.createElement("div"));
    statusCards.appendChild(doc.createElement("div")); // Simulate already-loaded admin UI
    doc.registerElement("admin-console-panel", doc.createElement("section"));

    const toasts = [];
    let shouldFail = true;
    const origFetch = globalThis.fetch;
    globalThis.fetch = async () => {
      if (shouldFail) {
        throw new Error("Network down");
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            mode: "presentation",
            clients: [],
            trusted_devices: [],
            telemetry: { history: [] },
            presentation: {},
            rehearsal: {},
          };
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
      // 3 consecutive offline polls -> only 1 hiccup toast!
      await adminCtrl.refreshIfOpen();
      await adminCtrl.refreshIfOpen();
      await adminCtrl.refreshIfOpen();
      assert.equal(
        toasts.filter((m) => m.includes("Connection hiccup")).length,
        1,
        `Expected single hiccup toast, got: ${JSON.stringify(toasts)}`
      );

      // Server comes back -> single Reconnected toast
      shouldFail = false;
      await adminCtrl.refreshIfOpen();
      assert.ok(toasts.some((m) => m.includes("Reconnected")));
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
