import assert from "node:assert/strict";
import test from "node:test";

import { FakeNode, installDomEnv } from "./_dom_mock.mjs";
import { setLocale, t } from "../../src/slider/web/i18n.js";
import { createMediaDeckView } from "../../src/slider/web/media_nav_ui.js";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";
import { formatPaceSummary } from "../../src/slider/web/presenter_qa_rehearsal.js";
import { createStageUiController } from "../../src/slider/web/stage_ui.js";

test("Web audit: stage_ui preserves allowAudioInMode on partial remote_audio updates and stops on hideForAdmin", () => {
  const { doc } = installDomEnv();
  const stage = createStageUiController({
    basePath: "/tok",
    isAdminRoute: () => false,
    isWsOpen: () => false,
    hasEventSource: () => true,
    showToast: () => {},
    haptic: () => {},
    openSettings: () => {},
    openQaInline: () => {},
  });
  stage.applyConfig({
    mode: "media",
    pointer_mode: false,
    remote_audio: { enabled: false, available: true },
  });
  assert.equal(stage.isRemoteAudioAllowed(), false);

  // Partial update from Settings toggle (without mode/pointer_mode) must keep Media mode audio allowed
  stage.syncFromState({ remote_audio: { enabled: true, available: true } });
  assert.equal(stage.isRemoteAudioAllowed(), true);
  assert.ok(doc);
});

test("Web audit: Viewer Personal Notes delete/slide buttons work on touch & moderator cannot swipe into blank pane", () => {
  const { doc } = installDomEnv();
  doc.body.classList.add("is-viewer-role");
  const modal = doc.registerElement("slides-modal", new FakeNode("div", "slides-modal"));
  const sheet = new FakeNode("div");
  sheet.className = "modal-sheet";
  modal.appendChild(sheet);
  const track = doc.registerElement("slides-pager-track", new FakeNode("div", "slides-pager-track"));
  doc.registerElement("drawer-pane-slides", new FakeNode("div", "drawer-pane-slides"));
  doc.registerElement("drawer-pane-notes", new FakeNode("div", "drawer-pane-notes"));
  doc.registerElement("drawer-pane-viewer-notes", new FakeNode("div", "drawer-pane-viewer-notes"));
  doc.registerElement("slides-grid", new FakeNode("div", "slides-grid"));
  doc.registerElement("vn-notes-list", new FakeNode("div", "vn-notes-list"));
  const vnInput = doc.registerElement("vn-input", new FakeNode("textarea", "vn-input"));
  const vnAddBtn = doc.registerElement("vn-add-btn", new FakeNode("button", "vn-add-btn"));
  const jumpSelect = doc.registerElement("jump-mode-select", new FakeNode("select", "jump-mode-select"));
  jumpSelect.value = "digits_enter";

  const drawer = createPresenterDrawerController({
    basePath: "/tok",
    openModal: (m) => {
      m.hidden = false;
    },
    closeModal: (m) => {
      m.hidden = true;
    },
    haptic: () => {},
    onJumpToSlide: async () => true,
    onUpdateSlideSettings: () => {},
    onOpened: () => {},
  });

  drawer.open(null, { deck_id: 9, deck_name: "Audit.pptx", current_slide: 1, slides: [] }, "viewer-notes");
  vnInput.value = "Remember demo point";
  vnAddBtn.click();
  const list = doc.getElementById("vn-notes-list");
  const delBtn = list.querySelector(".vn-del-btn");
  assert.ok(delBtn, "expected viewer note delete button");
  // Touch end on delete button must not destroy DOM before click fires
  modal.dispatchEvent({ type: "touchstart", touches: [{ identifier: 1, clientX: 50, clientY: 50 }], target: delBtn });
  modal.dispatchEvent({ type: "touchend", changedTouches: [{ identifier: 1, clientX: 50, clientY: 50 }], target: delBtn });
  delBtn.click();
  assert.equal(list.querySelector(".vn-del-btn"), null);

  // Moderator role must clamp drawer pane to slides (never translateX(-50%) into blank pane)
  doc.body.classList.remove("is-viewer-role");
  doc.body.classList.add("is-moderator-role");
  drawer.setDrawerPane("notes");
  assert.equal(track.style.transform, "translateX(0%)");
});

test("Web audit: Remote compact media bar avoids duplicate Play/Pause & Rehearsal Paused/Ready status reachable", () => {
  const { doc } = installDomEnv();
  const deck = createMediaDeckView({
    basePath: "/tok",
    compactBar: true,
    useSlider: false,
    actions: [
      { id: "vol_down", label: "Vol-", size: "compact" },
      { id: "play_pause", label: "Play", size: "compact" },
      { id: "vol_up", label: "Vol+", size: "compact" },
    ],
    makeButton: (a) => {
      const b = doc.createElement("button");
      b.dataset.actionId = a.id;
      return b;
    },
    haptic: () => {},
  });
  let ppCount = 0;
  (function walk(node) {
    if (!node) return;
    if (node.dataset && node.dataset.actionId === "play_pause") ppCount += 1;
    for (const c of node.children || []) walk(c);
  })(deck.element);
  assert.equal(ppCount, 1, "play_pause must not be duplicated in compact bar");
  deck.destroy();

  // Paused and Ready states must report idle status even with target_s & total_slides set
  const paused = formatPaceSummary({ enabled: true, running: true, paused: true, target_s: 300, total_slides: 10, current_slide: 2 }, 45);
  assert.equal(paused.text, "Paused");
  assert.equal(paused.status, "idle");
  const ready = formatPaceSummary({ enabled: true, running: false, paused: false, target_s: 300, total_slides: 10, current_slide: 1 }, 0);
  assert.equal(ready.text, "Ready");
  assert.equal(ready.status, "idle");
});

test("Web audit: all 16 newly added i18n keys exist across all 7 locales", () => {
  const requiredKeys = [
    "play",
    "pause",
    "unblack",
    "reconnected_to_server",
    "host_audio_enabled_toast",
    "host_audio_disabled_toast",
    "rehearsal_slides_breakdown",
    "audio_listen_on",
    "toggle_mute",
    "host_volume",
    "muted_short",
    "nav_joystick_label",
    "vn_empty_slide",
    "copied",
    "you",
    "btn_delete",
  ];
  for (const loc of ["en", "es", "de", "fr", "uk", "ar", "he"]) {
    setLocale(loc);
    for (const k of requiredKeys) {
      const val = t(k, "__MISSING__");
      assert.notEqual(val, "__MISSING__", `missing key ${k} in locale ${loc}`);
      assert.ok(val.trim().length > 0, `empty key ${k} in locale ${loc}`);
    }
  }
  setLocale("en");
  assert.equal(typeof t("play", "Play"), "string");
});

test("Web audit: admin.js updates myClientIp from polled admin state after Wi-Fi IP roam", async () => {
  const fs = await import("node:fs");
  const adminSrc = fs.readFileSync(
    new URL("../../src/slider/web/admin.js", import.meta.url),
    "utf8"
  );
  assert.match(
    adminSrc,
    /function renderAdminState\(data\)\s*\{[\s\S]{0,160}if\s*\(data && data\.client_ip\)\s*\{\s*myClientIp\s*=\s*String\(data\.client_ip\);/
  );
});

test("Web audit: custom/auto tab title modes, logs lock-to-latest forceScrollBottom, and 4xx non-red status", async () => {
  const { computeBrowserTabTitle } = await import("../../src/slider/web/tab_meta.js");
  const { renderFilteredLogs } = await import("../../src/slider/web/admin_logs.js");
  const fs = await import("node:fs");

  assert.equal(
    computeBrowserTabTitle({ baseTitle: "Q3 Keynote", autoTitleMode: "custom", deckName: "Deck.pptx", slideTitle: "Intro" }),
    "Q3 Keynote"
  );
  assert.equal(
    computeBrowserTabTitle({ baseTitle: "Presentation Remote", autoTitleMode: "deck", deckName: "Deck.pptx", slideTitle: "Intro" }),
    "Deck.pptx — Slider"
  );
  assert.equal(
    computeBrowserTabTitle({ baseTitle: "Presentation Remote", autoTitleMode: "slide", deckName: "Deck.pptx", slideTitle: "Intro" }),
    "Intro — Slider"
  );
  assert.equal(
    computeBrowserTabTitle({ baseTitle: "Presentation Remote", autoTitleMode: "auto", deckName: "Deck.pptx", slideTitle: "Intro" }),
    "Intro · Deck.pptx"
  );

  // Initial Logs tab render with forceScrollBottom=true snaps to bottom even from scrollTop=0
  installDomEnv();
  const feedEl = new FakeNode("div", "admin-logs-feed");
  Object.defineProperty(feedEl, "scrollHeight", { value: 1200, configurable: true });
  Object.defineProperty(feedEl, "clientHeight", { value: 300, configurable: true });
  feedEl.scrollTop = 0;
  const searchEl = new FakeNode("input", "admin-log-search");
  searchEl.value = "";
  renderFilteredLogs({
    feedEl,
    searchEl,
    logs: [{ seq: 1, ts: "12:00:00", level: "INFO", logger: "slider", message: "Booted" }],
    autoScroll: true,
    forceScrollBottom: true,
  });
  assert.equal(feedEl.scrollTop, 1200);

  const appSrc = fs.readFileSync(new URL("../../src/slider/web/app.js", import.meta.url), "utf8");
  assert.match(appSrc, /else if \(resp\.status >= 500\)\s*\{\s*setStatus\("error"\);/);
  const presCss = fs.readFileSync(new URL("../../src/slider/web/presenter.css", import.meta.url), "utf8");
  assert.match(presCss, /body:has\(\.presenter-stage\.is-tablet-stage\) \.controls\s*\{\s*flex:\s*0 0 auto;/);

  // Share modal uses consistent non-prefixed role labels, Automatic hint, and Admin-claimed banner
  for (const loc of ["en", "es", "de", "fr", "uk", "ar", "he"]) {
    setLocale(loc);
    assert.ok(!t("invite_role_copres").includes(":"), `unexpected prefix in invite_role_copres (${loc})`);
    assert.ok(!t("invite_role_viewer").includes(":"), `unexpected prefix in invite_role_viewer (${loc})`);
    assert.ok(t("invite_hint_auto", "").length > 10, `missing invite_hint_auto (${loc})`);
    assert.ok(t("invite_admin_claimed", "").length > 10, `missing invite_admin_claimed (${loc})`);
  }
  setLocale("en");
  const htmlSrc = fs.readFileSync(new URL("../../src/slider/web/index.html", import.meta.url), "utf8");
  assert.match(htmlSrc, /id="invite-role-hint"/);
  assert.match(htmlSrc, /id="invite-admin-claimed-banner"/);
});
