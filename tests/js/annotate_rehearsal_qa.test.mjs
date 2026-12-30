import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  createAnnotateController,
  normalizeCanvasPoint,
  strokeWidthForTool,
} from "../../src/slider/web/presenter_annotate.js";
import {
  createQaRehearsalController,
  formatDuration,
  formatPaceSummary,
} from "../../src/slider/web/presenter_qa_rehearsal.js";
import { installDomEnv } from "./_dom_mock.mjs";

describe("presenter_annotate.js", () => {
  beforeEach(() => {
    installDomEnv();
    globalThis.performance = { now: () => Date.now() };
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ strokes: [], laser: { active: false } }) });
  });

  it("normalizes and clamps canvas coordinates and scales tool widths", () => {
    const pt = normalizeCanvasPoint(150, 50, { left: 100, top: 0, width: 200, height: 100 });
    assert.deepEqual(pt, [0.25, 0.5]);
    assert.deepEqual(
      normalizeCanvasPoint(-50, 999, { left: 0, top: 0, width: 100, height: 100 }),
      [0, 1]
    );
    assert.equal(normalizeCanvasPoint(10, 10, { left: 0, top: 0, width: 0, height: 0 }), null);
    assert.ok(strokeWidthForTool("highlighter", 1) > strokeWidthForTool("pen", 1));
  });

  it("manages tools, colors, size, per-slide snapshots, undo, and clear actions", () => {
    const { doc } = installDomEnv();
    const sent = [];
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
      haptic() {},
    });

    ctrl.setTool("highlighter");
    assert.equal(ctrl.getState().tool, "highlighter");
    assert.equal(ctrl.getState().color, "#facc15");

    ctrl.setColor("#38bdf8");
    ctrl.setSize(0);
    assert.equal(ctrl.getState().size, "S");
    ctrl.setSize(2);
    assert.equal(ctrl.getState().color, "#38bdf8");
    assert.equal(ctrl.getState().size, "L");

    // Top grab handle swipe-down closes fullscreen Slide Paint modal (Pointer Events: touch & mouse)
    const modal = doc.getElementById("annotate-modal");
    const dragHandle = doc.getElementById("annotate-drag-handle");
    modal.hidden = false;
    dragHandle.dispatchEvent("pointerdown", { pointerId: 1, pointerType: "touch", clientX: 100, clientY: 20 });
    dragHandle.dispatchEvent("pointermove", { pointerId: 1, pointerType: "touch", clientX: 104, clientY: 110 });
    dragHandle.dispatchEvent("pointerup", { pointerId: 1, pointerType: "touch", clientX: 104, clientY: 110 });
    assert.equal(modal.hidden, true);

    ctrl.applySnapshot({
      active_slide_key: "3:2",
      strokes: [
        { id: "a", tool: "pen", color: "#ef4444", width: 0.006, points: [[0.1, 0.1]] },
        { id: "b", tool: "pen", color: "#4ade80", width: 0.006, points: [[0.5, 0.5]] },
      ],
      laser: { active: false },
    });
    assert.equal(ctrl.getState().slideKey, "3:2");
    assert.equal(ctrl.getState().strokeCount, 2);

    ctrl.undo();
    assert.equal(ctrl.getState().strokeCount, 1);
    assert.deepEqual(sent.at(-1), { t: "an", op: "undo", slide_key: "3:2" });

    ctrl.clearSlide();
    assert.equal(ctrl.getState().strokeCount, 0);
    assert.deepEqual(sent.at(-1), { t: "an", op: "clear_slide", slide_key: "3:2" });

    ctrl.clearAll();
    assert.deepEqual(sent.at(-1), { t: "an", op: "clear_all" });
    assert.ok(doc.getElementById("annotate-modal"));
  });
});

describe("presenter_qa_rehearsal.js", () => {
  beforeEach(() => {
    installDomEnv();
    globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
  });

  it("formats durations and rehearsal pacing labels", () => {
    assert.equal(formatDuration(0), "00:00");
    assert.equal(formatDuration(125), "02:05");
    assert.equal(formatDuration(3661), "1:01:01");

    assert.equal(formatPaceSummary({ enabled: false }).status, "idle");
    assert.equal(
      formatPaceSummary({ enabled: true, pace_status: "behind", pace_delta_s: 45 }).text,
      "+00:45 behind"
    );
    assert.equal(
      formatPaceSummary({ enabled: true, pace_status: "ahead", pace_delta_s: -30 }).text,
      "-00:30 ahead"
    );
    assert.equal(
      formatPaceSummary({ enabled: true, pace_status: "on_track", pace_delta_s: 4 }).text,
      "On pace"
    );
  });

  it("renders rehearsal pill, slide bars, and Live Q&A cards with admin moderation buttons", () => {
    const { doc } = installDomEnv();
    const qaModal = doc.getElementById("qa-modal");
    const rehModal = doc.getElementById("rehearsal-modal");
    qaModal.hidden = false;
    rehModal.hidden = false;

    const ctrl = createQaRehearsalController({
      basePath: "/tok",
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      showToast() {},
      haptic() {},
    });

    ctrl.applyConfig({ presentation_hud: true, is_admin: true, qa_enabled: true });
    ctrl.applyRehearsalState({
      enabled: true,
      running: false,
      paused: false,
      current_slide: 2,
      elapsed_s: 95,
      current_slide_elapsed_s: 35,
      target_minutes: 10,
      target_s: 600,
      pace_status: "on_track",
      pace_delta_s: 2,
      avg_seconds_per_slide: 47.5,
      slowest_slide: { slide: 1, seconds: 60 },
      slides: [
        { slide: 1, title: "Intro", seconds: 60, visits: 1, share_pct: 63.2 },
        { slide: 2, title: "Demo", seconds: 35, visits: 1, share_pct: 36.8 },
      ],
    });
    assert.equal(doc.getElementById("rehearsal-pill").hidden, false);
    assert.equal(doc.getElementById("rehearsal-pill-text").textContent, "01:35 / 10:00");
    assert.equal(doc.getElementById("rehearsal-bars").children.length, 2);

    ctrl.applyQaState({
      enabled: true,
      total: 1,
      open_count: 1,
      starred_count: 1,
      items: [
        {
          id: "q1",
          text: "How does mDNS work?",
          author: "Alex",
          upvotes: 3,
          upvoted: false,
          starred: true,
          answered: false,
        },
      ],
    });
    assert.equal(doc.getElementById("qa-open-btn").hidden, false);
    assert.equal(doc.getElementById("qa-badge").textContent, "1");
    const qaList = doc.getElementById("qa-list");
    assert.equal(qaList.children.length, 1);
    assert.ok(qaList.children[0].textContent.includes("How does mDNS work?"));
    // Admin sees 1 upvote + 3 moderation buttons (star, answer, dismiss) = 4 buttons
    assert.equal(qaList.children[0].querySelectorAll("button").length, 4);
  });
});
