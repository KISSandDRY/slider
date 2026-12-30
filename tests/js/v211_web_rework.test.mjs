import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  createQaRehearsalController,
  formatPaceSummary,
} from "../../src/slider/web/presenter_qa_rehearsal.js";
import { installDomEnv } from "./_dom_mock.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(__dirname, "../../src/slider/web");

test("SVG #goo Preview Quality slider matches compact spring-physics filter, About icon, QA Approval gate & Rehearsal layout", () => {
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  const css = fs.readFileSync(path.join(WEB_DIR, "admin.css"), "utf8");
  const adminJs = fs.readFileSync(path.join(WEB_DIR, "admin.js"), "utf8");
  const presenterJs = fs.readFileSync(path.join(WEB_DIR, "presenter.js"), "utf8");
  const faviconSvg = fs.readFileSync(path.join(WEB_DIR, "favicon.svg"), "utf8");

  assert.match(html, /<filter id="goo"/);
  assert.match(html, /feGaussianBlur in="SourceGraphic" stdDeviation="6\.5"/);
  assert.match(
    html,
    /feColorMatrix values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 22 -8\.8"/
  );
  assert.match(html, /id="admin-quality-bridge"/);
  assert.match(html, /id="admin-quality-goo"/);
  assert.match(html, /id="admin-quality-pill"/);
  assert.match(html, /id="admin-quality-val"[^>]*>auto</);
  assert.match(css, /\.goo-fill\s*\{\s*filter:\s*url\(#goo\);/);
  assert.match(css, /\.admin-quality-bar\s*\{[\s\S]*height:\s*62px;/);
  assert.match(adminJs, /const GOO_STIFF = 180;/);
  assert.match(adminJs, /const GOO_AUTO_W = 58;/);
  assert.match(adminJs, /const GOO_CIRCLE = 36;/);
  assert.match(adminJs, /new ResizeObserver\(/);

  // Light/Dark-native About icon & favicon without pitch-black square background
  assert.doesNotMatch(faviconSvg, /fill="#0f1115"/);
  assert.match(html, /<svg class="admin-about-icon"/);

  // Q&A Approval is hidden/disabled whenever Live Q&A is disabled
  assert.match(adminJs, /adminQaModToggleBtn\.hidden = !currentQaEnabled;/);
  assert.match(adminJs, /adminQaModToggleBtn\.disabled = !currentQaEnabled;/);

  // Compact slide-change state events never replay stale initial rehearsal snapshots
  assert.match(presenterJs, /if \(data\.rehearsal === undefined\)\s*\{\s*delete latestState\.rehearsal;/);

  // Rehearsal modal places settings card above Per-Slide Breakdown inside .rehearsal-scroll
  assert.match(html, /class="rehearsal-scroll"/);
  const settingsPos = html.indexOf('class="rehearsal-settings-card"');
  const barsPos = html.indexOf('id="rehearsal-bars"');
  assert.ok(settingsPos > 0 && barsPos > settingsPos, "settings card must precede Per-Slide Breakdown");
});

test("Reworked Rehearsal modal renders hero clock + 4 summary stats and resists backward SSE clock jitter", () => {
  const { doc } = installDomEnv();
  globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
  const ctl = createQaRehearsalController({
    basePath: "/tok",
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    showToast: () => {},
    haptic: () => {},
  });
  ctl.applyConfig({ presentation_hud: true, is_admin: true });
  doc.getElementById("rehearsal-modal").hidden = false;
  ctl.applyRehearsalState({
    enabled: true,
    running: true,
    paused: false,
    qa_frozen: false,
    current_slide: 2,
    elapsed_s: 42.0,
    current_slide_elapsed_s: 12.0,
    target_minutes: 5,
    target_s: 300,
    pace_status: "on_track",
    pace_delta_s: 0,
    avg_seconds_per_slide: 21.0,
    slowest_slide: { slide: 1, seconds: 30 },
    slides: [
      { slide: 1, title: "Intro", seconds: 30, visits: 1 },
      { slide: 2, title: "Demo", seconds: 12, visits: 1 },
    ],
  });
  assert.equal(doc.getElementById("rehearsal-hero-clock").textContent, "00:42");
  assert.equal(doc.getElementById("rehearsal-summary").children.length, 4);

  // Slight backward SSE jitter (41.4s vs 42.0s) while running must NOT snap elapsed backward
  ctl.applyRehearsalState({
    enabled: true,
    running: true,
    paused: false,
    qa_frozen: false,
    current_slide: 3,
    elapsed_s: 41.4,
    current_slide_elapsed_s: 0.2,
    target_minutes: 5,
    target_s: 300,
    pace_status: "on_track",
    slides: [],
  });
  assert.ok(ctl.getRehearsalState().elapsed_s >= 42.0);
  ctl.hideAll();
});

test("Reworked Live Audience Q&A renders YouTube-style cards with left upvote, header Pin, divider & clear action labels", () => {
  const { doc } = installDomEnv();
  globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
  const ctl = createQaRehearsalController({
    basePath: "/tok",
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    showToast: () => {},
    haptic: () => {},
  });
  ctl.applyConfig({ presentation_hud: true, is_admin: true, qa_enabled: true, client_name: "Crab" });
  doc.getElementById("qa-modal").hidden = false;
  ctl.applyQaState({
    enabled: true,
    open_count: 1,
    items: [
      {
        id: "q1",
        text: "How does automatic slide sync recover from focus loss?",
        author: "Crab",
        slide_num: 3,
        upvotes: 4,
        upvoted: true,
        status: "approved",
        starred: false,
        answered: false,
        tags: ["sync"],
      },
    ],
  });

  const qaList = doc.getElementById("qa-list");
  const card = qaList.children[0];
  assert.ok(card, "expected rendered Q&A card");
  const upvoteBtn = card.querySelector(".qa-upvote-btn");
  assert.ok(upvoteBtn, "expected left borderless upvote pill");
  assert.equal(upvoteBtn.querySelector(".qa-upvote-count").textContent, "4");
  assert.equal(card.querySelector(".qa-avatar").textContent, "C");
  assert.equal(card.querySelector(".qa-author").textContent, "Crab");
  assert.equal(card.querySelector(".qa-slide-chip").textContent, "Slide #3");
  assert.ok(card.querySelector(".qa-pin-btn"), "expected header-right Pin button");
  assert.ok(card.querySelector(".qa-card-divider"), "expected hairline action divider");
  const modButtons = card.querySelectorAll(".qa-mod-btn").map((b) => b.textContent);
  assert.ok(modButtons.some((txt) => txt.includes("Mark Answered")));
  assert.ok(modButtons.some((txt) => txt.includes("Jump #3")));
  assert.ok(modButtons.some((txt) => txt.includes("Dismiss")));
  assert.ok(!modButtons.some((txt) => txt === "★" || txt === "✓" || txt === "✕"));
  ctl.hideAll();
});

test("Rehearsal modal includes status dot legend and live-ticking pace delta", () => {
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  assert.match(html, /class="rehearsal-legend"/);
  assert.match(html, /rehearsal-legend-dot is-on-track/);
  assert.match(html, /rehearsal-legend-dot is-ahead/);
  assert.match(html, /rehearsal-legend-dot is-behind/);
  assert.match(html, /rehearsal-legend-dot is-idle/);

  // Slide 10 of 10 with 300s target -> expectedElapsed = 0.9 * 300 = 270s
  const snap = {
    enabled: true,
    running: true,
    paused: false,
    current_slide: 10,
    total_slides: 10,
    target_s: 300,
    pace_status: "ahead",
    pace_delta_s: -211,
  };
  const p1 = formatPaceSummary(snap, 59);
  const p2 = formatPaceSummary(snap, 64);
  assert.equal(p1.status, "ahead");
  assert.equal(p1.text, "-03:31 ahead");
  assert.equal(p2.status, "ahead");
  assert.equal(p2.text, "-03:26 ahead");
  const pBehind = formatPaceSummary(snap, 295);
  assert.equal(pBehind.status, "behind");
  assert.equal(pBehind.text, "+00:25 behind");
});

test("Non-admin Q&A client sees You badge and Delete button only on own questions across SSE updates", async () => {
  const { doc } = installDomEnv();
  const calls = [];
  globalThis.fetch = async (url, opts) => {
    calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
    return {
      ok: true,
      json: async () => ({
        ok: true,
        qa: { enabled: true, open_count: 1, items: [{ id: "q2", text: "Other Q", author: "Fox", upvotes: 1, upvoted: false, is_mine: false, status: "approved" }] },
      }),
    };
  };
  const ctl = createQaRehearsalController({
    basePath: "/tok",
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    showToast: () => {},
    haptic: () => {},
  });
  ctl.applyConfig({ presentation_hud: true, is_admin: false, client_role: "viewer", qa_enabled: true });
  doc.getElementById("qa-modal").hidden = false;

  // Personal fetch marks q1 as is_mine
  ctl.applyQaState(
    {
      enabled: true,
      open_count: 2,
      items: [
        { id: "q1", text: "My Q", author: "Owl", upvotes: 1, upvoted: true, is_mine: true, status: "approved" },
        { id: "q2", text: "Other Q", author: "Fox", upvotes: 1, upvoted: false, is_mine: false, status: "approved" },
      ],
    },
    { personal: true }
  );

  // Subsequent broadcast SSE lacks per-client is_mine; controller must preserve ownership
  ctl.applyQaState(
    {
      enabled: true,
      open_count: 2,
      items: [
        { id: "q1", text: "My Q", author: "Owl", upvotes: 2, upvoted: false, is_mine: false, status: "approved" },
        { id: "q2", text: "Other Q", author: "Fox", upvotes: 1, upvoted: false, is_mine: false, status: "approved" },
      ],
    },
    { personal: false }
  );

  const qaList = doc.getElementById("qa-list");
  const ownCard = qaList.children[0];
  const otherCard = qaList.children[1];
  const delBtn = ownCard.querySelector(".qa-delete-own-btn");
  assert.ok(delBtn, "expected Delete button on client's own question");
  assert.ok(ownCard.querySelector(".qa-status-pill.is-you"), "expected You badge on client's own question");
  assert.equal(otherCard.querySelector(".qa-delete-own-btn"), null, "other clients' questions must not show Delete");

  delBtn.click();
  await new Promise((r) => setTimeout(r, 5));
  assert.ok(
    calls.some((c) => c.url === "/tok/api/qa/delete" && c.body && c.body.id === "q1"),
    "clicking Delete must POST /api/qa/delete with question id"
  );
  ctl.hideAll();
});

test("Laser surface supports pointer input + overlay warning, and Admin Draw button stays visible in presenting & deck_open phases", () => {
  const appJs = fs.readFileSync(path.join(WEB_DIR, "app.js"), "utf8");
  const padJs = fs.readFileSync(path.join(WEB_DIR, "remote_pad.js"), "utf8");
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  const css = fs.readFileSync(path.join(WEB_DIR, "style.css"), "utf8");

  // Draw button stays visible when deck_open or presenting, and Admin is never stripped by SSE without is_admin
  assert.match(
    appJs,
    /function isSlideshowPresenting\(\)\s*\{\s*return currentPresentationPhase === "presenting" \|\| currentPresentationPhase === "deck_open";/
  );
  assert.match(appJs, /const isAdminUser = Boolean\([\s\S]*lastRenderedConfig\.is_admin/);
  assert.match(appJs, /const isAdminNow = Boolean\(/);

  // Laser modal includes overlay warning banner, scoped combined CSS, and pointer/stylus listeners
  assert.match(html, /id="laser-overlay-warn"/);
  assert.match(css, /body\.is-combined-remote #pointer-panel \.pointer-surface/);
  assert.match(padJs, /surfaceEl\.addEventListener\("pointerdown"/);
  assert.match(padJs, /surfaceEl\.addEventListener\("pointermove"/);

  // Black button hides outside active slideshow (deck_open / idle) and appears only when presenting
  assert.match(
    appJs,
    /function syncBlankAvailability\(\)\s*\{[\s\S]*const inSlideshow = currentPresentationPhase === "presenting";[\s\S]*blankBtnEl\.hidden = !inSlideshow;/
  );
});

test("Slide Paint zoom persists across zoom-tier preview refresh and multi-touch pinch without resetting", async () => {
  const { doc } = installDomEnv();
  const { createAnnotateController } = await import("../../src/slider/web/presenter_annotate.js");
  const stage = doc.getElementById("annotate-stage");
  const canvas = doc.getElementById("annotate-canvas");
  stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 225, right: 400, bottom: 225 });
  canvas.getBoundingClientRect = stage.getBoundingClientRect;

  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ active_slide_key: "1:2", strokes: [], laser: { active: false } }),
  });

  const ctrl = createAnnotateController({
    basePath: "/tok",
    sendWs: () => false,
    isWsOpen: () => false,
    postJson: async () => ({ ok: true }),
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    haptic: () => {},
    isAdmin: () => true,
    showToast: () => {},
  });

  ctrl.open(null, {
    is_presenting: true,
    presentation_phase: "presenting",
    deck_id: 1,
    current_slide: 1,
    total_slides: 5,
    annotation_slide_key: "1:1",
    preview_available: true,
    preview_version: 1,
  });

  // Simulate snapshot arriving with active_slide_key 1:2 while latestPresenterState still had 1:1
  ctrl.applySnapshot({ active_slide_key: "1:2", strokes: [], laser: { active: false } });

  // Simulate 2-finger pinch zoom-in (> 1.35x triggers zoomUpgradeTimer after 180ms)
  const makeEvt = (pid, x, y) => ({
    pointerId: pid,
    pointerType: "touch",
    clientX: x,
    clientY: y,
    preventDefault() {},
  });
  canvas.dispatchEvent({ type: "pointerdown", ...makeEvt(1, 150, 110) });
  canvas.dispatchEvent({ type: "pointerdown", ...makeEvt(2, 250, 110) });
  canvas.dispatchEvent({ type: "pointermove", ...makeEvt(1, 80, 110) });
  canvas.dispatchEvent({ type: "pointermove", ...makeEvt(2, 320, 110) });
  canvas.dispatchEvent({ type: "pointerup", ...makeEvt(1, 80, 110) });
  canvas.dispatchEvent({ type: "pointerup", ...makeEvt(2, 320, 110) });

  const zoomedScale = ctrl.getViewport().scale;
  assert.ok(zoomedScale > 1.8, `expected pinch zoom > 1.8, got ${zoomedScale}`);

  // Wait past the 180ms zoomUpgradeTimer — zoom must NOT reset back to 1.0!
  await new Promise((r) => setTimeout(r, 230));
  assert.equal(ctrl.getViewport().scale, zoomedScale, "zoom must persist after preview quality upgrade");

  // Drawing a stroke while zoomed in + receiving SSE state updates must NOT reset zoom
  canvas.dispatchEvent({ type: "pointerdown", ...makeEvt(3, 180, 110) });
  canvas.dispatchEvent({ type: "pointermove", ...makeEvt(3, 210, 120) });
  ctrl.syncFromPresenterState({
    is_presenting: true,
    presentation_phase: "presenting",
    deck_id: 1,
    current_slide: 1,
    total_slides: 5,
    annotation_slide_key: "1:1",
    thumbs_ready: true,
    preview_available: true,
    preview_version: 2,
  });
  canvas.dispatchEvent({ type: "pointerup", ...makeEvt(3, 210, 120) });
  assert.equal(ctrl.getViewport().scale, zoomedScale, "zoom must persist while drawing");

  // Clear Slide must NOT reset zoom either
  ctrl.clearSlide();
  ctrl.syncFromPresenterState({
    is_presenting: true,
    presentation_phase: "presenting",
    deck_id: 1,
    current_slide: 1,
    total_slides: 5,
    annotation_slide_key: "1:1",
    thumbs_ready: true,
    preview_available: true,
    preview_version: 3,
  });
  assert.equal(ctrl.getViewport().scale, zoomedScale, "clearSlide must preserve zoom");

  // Zooming past 1.35x with ready deck thumbs must stay on clean /thumb (no /api/preview double-ink)
  const bgImg = doc.getElementById("annotate-bg-img");
  assert.ok(
    String(bgImg.src || "").includes("/api/slides/1/thumb?d=1"),
    `expected clean deck thumb while zoomed, got ${bgImg.src}`
  );

  // Loading a 5:4 image (1280x1024) dynamically matches --stage-ar so no black letterbox bars remain
  bgImg.naturalWidth = 1280;
  bgImg.naturalHeight = 1024;
  bgImg.dispatchEvent({ type: "load" });
  assert.equal(stage.style["--stage-ar"], "1.250000");

  // Pointerdown outside stage bounds must NOT start a stroke on the black backdrop
  const countBefore = ctrl.getState().strokeCount;
  canvas.dispatchEvent({ type: "pointerdown", ...makeEvt(4, -40, 110) });
  canvas.dispatchEvent({ type: "pointerup", ...makeEvt(4, -40, 110) });
  assert.equal(ctrl.getState().strokeCount, countBefore, "outside pointerdown must not draw");

  ctrl.close();
});
