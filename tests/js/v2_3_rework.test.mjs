import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { buildSmoothPath, renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { computeImagePanBounds, computeMinimapViewport, minimapPointToPan } from "../../src/slider/web/minimap.js";
import { createAnnotateController } from "../../src/slider/web/presenter_annotate.js";
import { buildTabFaviconSvg, computeBrowserTabTitle, createTabMetaController } from "../../src/slider/web/tab_meta.js";
import { installDomEnv } from "./_dom_mock.mjs";

describe("v2.3 Web rework: tab meta, phone minimap clamping, smooth charts, delta ink & 10% cap", () => {
  it("computeBrowserTabTitle and buildTabFaviconSvg format titles and live status badges", () => {
    assert.equal(
      computeBrowserTabTitle({
        baseTitle: "Presentation Remote",
        autoTitleMode: "off",
        deckName: "Q4.pptx",
        slideTitle: "Roadmap",
      }),
      "Presentation Remote"
    );
    assert.equal(
      computeBrowserTabTitle({
        autoTitleMode: "deck",
        deckName: "Q4.pptx",
        slideTitle: "Roadmap",
      }),
      "Q4.pptx — Slider"
    );
    assert.equal(
      computeBrowserTabTitle({
        autoTitleMode: "slide",
        deckName: "Q4.pptx",
        slideTitle: "Roadmap",
      }),
      "Roadmap — Slider"
    );
    assert.equal(
      computeBrowserTabTitle({
        autoTitleMode: "auto",
        deckName: "Q4.pptx",
        slideTitle: "Roadmap",
        connectionStatus: "error",
        qaCount: 3,
      }),
      "[Offline] (3) Roadmap · Q4.pptx"
    );

    const onlineSvg = buildTabFaviconSvg({ connectionStatus: "connected", qaCount: 0 });
    assert.ok(onlineSvg.includes("#22c55e"));
    const offlineQaSvg = buildTabFaviconSvg({ connectionStatus: "error", qaCount: 14 });
    assert.ok(offlineQaSvg.includes("#ef4444"));
    assert.ok(offlineQaSvg.includes("9+"));

    const { doc } = installDomEnv();
    doc.head = doc.createElement("head");
    const ctrl = createTabMetaController();
    ctrl.update({
      autoTitleMode: "auto",
      deckName: "Deck.pptx",
      slideTitle: "Intro",
      connectionStatus: "connected",
      qaCount: 2,
    });
    assert.equal(doc.title, "(2) Intro · Deck.pptx");
  });

  it("minimap clamps portrait-phone zoom to rendered 16:9 image bounds + 30% overscroll margin", () => {
    // Portrait phone 360x640 showing 1920x1080 (16:9 -> rendered image is 360x202.5)
    const bounds = computeImagePanBounds({
      scale: 2.0,
      containerW: 360,
      containerH: 640,
      mediaW: 1920,
      mediaH: 1080,
    });
    assert.ok(Math.abs(bounds.drawW - 360) < 0.5);
    assert.ok(Math.abs(bounds.drawH - 202.5) < 0.5);
    // Old container-based clamping allowed maxY = 640*(2-1)/2 = 320px (deep in black void).
    // New image-bound clamping + 30% overscroll margin keeps maxY modest (~60.75px).
    assert.ok(bounds.maxY < 80, `Expected maxY < 80, got ${bounds.maxY}`);
    assert.ok(bounds.maxY > 45, `Expected 30% overscroll margin > 45, got ${bounds.maxY}`);

    const corner = minimapPointToPan({
      normX: 0,
      normY: 0,
      scale: 2.0,
      containerW: 360,
      containerH: 640,
      mediaW: 1920,
      mediaH: 1080,
      originMode: "center",
    });
    assert.ok(corner.ty <= bounds.maxY + 0.01);

    const vp = computeMinimapViewport({
      scale: 2.0,
      tx: 0,
      ty: 0,
      containerW: 360,
      containerH: 640,
      mediaW: 1920,
      mediaH: 1080,
      originMode: "center",
    });
    assert.equal(vp.widthPct, 50);
  });

  it("admin_charts emits monotone cubic Bezier paths and plays entrance animation only once", () => {
    const d = buildSmoothPath([
      { x: 0, y: 100 },
      { x: 50, y: 40 },
      { x: 100, y: 40 },
      { x: 150, y: 80 },
    ]);
    assert.ok(d.includes(" C "), `Expected cubic Bezier segments in ${d}`);

    const { doc } = installDomEnv();
    const host = doc.createElement("div");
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
    const secondTracks = host.querySelectorAll(".health-chart-stream-track");
    assert.equal(secondTracks[0], firstTracks[0], "Expected in-place SVG stream track reuse");
  });

  it("presenter_annotate applies incremental deltas and draws 10% opacity tail past line limit", () => {
    const { doc } = installDomEnv();
    const alphas = [];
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
      stroke() {
        alphas.push(this.globalAlpha);
      },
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
    doc.body.appendChild(modal);
    doc.body.appendChild(stage);
    doc.body.appendChild(canvas);

    const sent = [];
    const toasts = [];
    const ctrl = createAnnotateController({
      basePath: "/tok",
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
      showToast: (m) => toasts.push(m),
    });

    // Set a small max_points_per_stroke via snapshot to exercise the 10% opacity cap
    ctrl.applySnapshot({
      active_slide_key: "0:1",
      max_points_per_stroke: 50,
      strokes: [],
    });

    // Incremental remote begin + append delta updates stroke count without full snapshot
    ctrl.applySnapshot({
      delta: true,
      op: "begin",
      active_slide_key: "0:1",
      stroke: { id: "rem1", tool: "pen", color: "#38bdf8", width: 0.005, points: [[0.1, 0.1]] },
    });
    ctrl.applySnapshot({
      delta: true,
      op: "append",
      active_slide_key: "0:1",
      id: "rem1",
      points: [[0.2, 0.2], [0.3, 0.3]],
    });
    assert.equal(ctrl.getState().strokeCount, 1);

    // Draw locally beyond 50 points -> overflow tail renders at 0.10 opacity and stops sending appends
    canvas.dispatchEvent({ type: "pointerdown", pointerId: 1, clientX: 5, clientY: 5, preventDefault() {} });
    for (let i = 1; i <= 65; i += 1) {
      canvas.dispatchEvent({
        type: "pointermove",
        pointerId: 1,
        clientX: 5 + i * 6,
        clientY: 5 + i * 2,
        preventDefault() {},
      });
    }
    assert.ok(alphas.some((a) => Math.abs(a - 0.1) < 0.001), "Expected 10% opacity overflow stroke render");
    assert.ok(toasts.some((m) => m.toLowerCase().includes("max line length")));
    const appendedPts = sent
      .filter((m) => m.op === "append")
      .reduce((acc, m) => acc + (Array.isArray(m.points) ? m.points.length : 0), 0);
    assert.ok(appendedPts <= 50, `Expected <= 50 committed points sent, got ${appendedPts}`);

    canvas.dispatchEvent({ type: "pointerup", pointerId: 1, clientX: 400, clientY: 135, preventDefault() {} });
  });
});
