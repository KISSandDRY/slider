import assert from "node:assert/strict";
import test from "node:test";

import { createAdminController } from "../../src/slider/web/admin.js";
import { renderAdminHealthCharts } from "../../src/slider/web/admin_charts.js";
import { renderFilteredClients } from "../../src/slider/web/admin_clients.js";
import { createAdminLogPanelController } from "../../src/slider/web/admin_log_panel.js";
import { createAdminModalsController } from "../../src/slider/web/admin_modals.js";
import { buildStatusSections } from "../../src/slider/web/admin_status.js";
import { attachSegmentedIndicator, syncPreviewSurfaceBar } from "../../src/slider/web/dom_utils.js";
import { applyTranslations, MESSAGES, setLocale, SUPPORTED_LOCALES } from "../../src/slider/web/i18n.js";
import { formatSlideDiffToast } from "../../src/slider/web/presenter.js";
import {
  clampAnnotatePan,
  createAnnotateController,
  transformViewportPoint,
} from "../../src/slider/web/presenter_annotate.js";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";
import { createQaRehearsalController } from "../../src/slider/web/presenter_qa_rehearsal.js";
import {
  createPresenterStageController,
  decodeBinaryPreviewPacket,
} from "../../src/slider/web/presenter_stage.js";
import { createPointerController } from "../../src/slider/web/remote_pad.js";
import { createStageUiController } from "../../src/slider/web/stage_ui.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

test("decodeBinaryPreviewPacket decodes PSF2 dirty-tile delta packets cleanly", () => {
  const payload = new Uint8Array([0xff, 0xd8, 0x01, 0x02, 0xff, 0xd9]);
  const buf = new ArrayBuffer(14 + 12 + payload.length);
  const bytes = new Uint8Array(buf);
  const view = new DataView(buf);
  bytes.set([0x50, 0x53, 0x46, 0x32], 0); // PSF2
  bytes[4] = 0x02; // jpeg delta (non-keyframe)
  view.setUint32(5, 42, false);
  view.setUint16(9, 960, false);
  view.setUint16(11, 540, false);
  bytes[13] = 1; // 1 rect
  view.setUint16(14, 120, false);
  view.setUint16(16, 60, false);
  view.setUint16(18, 160, false);
  view.setUint16(20, 90, false);
  view.setUint32(22, payload.length, false);
  bytes.set(payload, 26);

  const decoded = decodeBinaryPreviewPacket(buf);
  assert.ok(decoded);
  assert.equal(decoded.format, "psf2");
  assert.equal(decoded.keyframe, false);
  assert.equal(decoded.version, 42);
  assert.equal(decoded.width, 960);
  assert.equal(decoded.height, 540);
  assert.equal(decoded.rects.length, 1);
  assert.equal(decoded.rects[0].x, 120);
  assert.equal(decoded.rects[0].y, 60);
  assert.equal(decoded.rects[0].payload.length, payload.length);
});

test("formatSlideDiffToast formats updated, added, removed, and empty diffs cleanly", () => {
  assert.equal(formatSlideDiffToast(null), "");
  assert.equal(
    formatSlideDiffToast({ changed_slides: [3], added_slides: [], removed_count: 0 }),
    "Deck reloaded · Updated slide #3"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [2, 5], added_slides: [7], removed_count: 0 }),
    "Deck reloaded · Updated slides #2, #5 · Added #7"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [], added_slides: [], removed_count: 2 }),
    "Deck reloaded · Removed 2"
  );
  assert.equal(
    formatSlideDiffToast({ changed_slides: [], added_slides: [], removed_count: 0 }),
    "Deck reloaded · No slide changes"
  );
});

test("buildStatusSections displays Retention status for ephemeral and auto-purge policies", () => {
  const sections = buildStatusSections(
    {
      mode: "presentation",
      backend: "mock",
      platform: "linux",
      admin_mode: "first",
      uptime_s: 42,
      retention: { ephemeral: true, zero_trace: true, purge_on_exit: true },
    },
    {
      clientsMuted: false,
      currentJoinPolicy: "allow",
      trustStoreEnabled: false,
      trustedCount: 0,
      onToggleMuteAll: () => {},
      onReleaseIpLock: () => {},
      onJumpToTrusted: () => {},
    }
  );
  const overview = sections.find((s) => s.key === "overview");
  assert.ok(overview);
  const retentionPair = overview.pairs.find(([k]) => k === "Retention");
  assert.deepEqual(retentionPair, ["Retention", "Zero-Trace"]);
});

test("renderFilteredClients displays decoded MAC OUI vendor alongside MAC and searches by vendor", () => {
  installDomEnv();
  const listEl = new FakeNode("div");
  const searchEl = new FakeNode("input");
  searchEl.value = "apple";
  renderFilteredClients({
    listEl,
    searchEl,
    clients: [
      {
        ip: "192.168.1.50",
        display_name: "Swift-Fox",
        mac: "3c:22:fb:01:02:03",
        vendor: "Apple",
        role: "presenter",
        online: true,
        ws: true,
        requests: 3,
        last_seen_ago_s: 1,
      },
    ],
    activeFilters: new Set(),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: false,
    postAdmin: () => {},
    confirmAction: async () => true,
  });
  const text = listEl.textContent || "";
  assert.ok(text.includes("3c:22:fb:01:02:03 (Apple)"), `Expected vendor in: ${text}`);
});

test("showCustomInvite populates TLS SHA-256 fingerprint box for 1-use HTTPS invites", () => {
  const { doc } = installDomEnv();
  const inviteModal = doc.registerElement("invite-modal", new FakeNode("div"));
  const inviteUrlInput = doc.registerElement("invite-url-input", new FakeNode("input"));
  const inviteMdnsRow = doc.registerElement("invite-mdns-row", new FakeNode("div"));
  const inviteTlsBox = doc.registerElement("invite-tls-box", new FakeNode("div"));
  inviteTlsBox.hidden = true;
  const inviteTlsInput = doc.registerElement("invite-tls-input", new FakeNode("input"));
  const inviteQrFrame = doc.registerElement("invite-qr-frame", new FakeNode("div"));
  void inviteModal;
  void inviteUrlInput;
  void inviteMdnsRow;
  void inviteQrFrame;
  const modals = createAdminModalsController({
    basePath: "/tok",
    checkIsAdmin: () => true,
    showToast: () => {},
    onTransferSettled: () => {},
  });
  modals.showCustomInvite({
    url: "https://192.168.1.10:41458/invite/abc",
    qrSvg: "<svg></svg>",
    tlsSha256: "AA:BB:CC",
    isTls: true,
  });
  assert.equal(inviteTlsBox.hidden, false);
  assert.equal(inviteTlsInput.value, "AA:BB:CC");
});

test("non-admin Moderator sees Q&A moderation toolbar in presenter_qa_rehearsal", () => {
  const { doc } = installDomEnv();
  const qaAdminBar = doc.registerElement("qa-admin-bar", new FakeNode("div"));
  qaAdminBar.hidden = true;
  doc.registerElement("qa-list", new FakeNode("div"));

  const ctrl = createQaRehearsalController({
    basePath: "/tok",
    openModal: () => {},
    closeModal: () => {},
    showToast: () => {},
    haptic: () => {},
  });
  ctrl.applyConfig({ is_admin: false, client_role: "moderator" });
  ctrl.applyQaState({
    enabled: true,
    items: [{ id: "q1", text: "Test question?", author: "Guest", status: "pending", upvotes: 0 }],
  });
  assert.equal(qaAdminBar.hidden, false);
});

test("presenter_drawer stops showing shimmer skeleton when thumbs_loading is false", () => {
  const { doc } = installDomEnv();
  const slidesModal = doc.registerElement("slides-modal", new FakeNode("div"));
  slidesModal.hidden = false;
  const slidesGrid = doc.registerElement("slides-grid", new FakeNode("div"));
  doc.registerElement("slides-modal-title", new FakeNode("h2"));
  doc.registerElement("slide-jump-input", new FakeNode("input"));
  doc.registerElement("slide-jump-btn", new FakeNode("button"));
  doc.registerElement("jump-mode-select", new FakeNode("select"));
  doc.registerElement("slides-pane", new FakeNode("div"));
  doc.registerElement("notes-pane", new FakeNode("div"));
  doc.registerElement("drawer-tab-slides", new FakeNode("button"));
  doc.registerElement("drawer-tab-notes", new FakeNode("button"));

  const drawer = createPresenterDrawerController({
    basePath: "/tok",
    openModal: () => {},
    closeModal: () => {},
    haptic: () => {},
    onJumpToSlide: async () => true,
    onUpdateSlideSettings: async () => {},
  });

  // Loading state: shows shimmer wrapper
  drawer.syncSlideControls({
    deck_id: 7,
    deck_name: "Talk.pptx",
    current_slide: 1,
    thumbs_ready: false,
    thumbs_loading: true,
    slides: [{ number: 1, title: "Intro", has_thumbnail: false }],
  });
  assert.ok(
    slidesGrid.children[0].children.some((c) => c.className.includes("is-loading")),
    "Expected loading shimmer while thumbs_loading is true"
  );

  // Finished without thumbnails (e.g. LibreOffice unavailable): NO infinite shimmer
  drawer.syncSlideControls({
    deck_id: 7,
    deck_name: "Talk.pptx",
    current_slide: 1,
    thumbs_ready: false,
    thumbs_loading: false,
    slides: [{ number: 1, title: "Intro", has_thumbnail: false }],
  });
  assert.ok(
    !slidesGrid.children[0].children.some((c) => c.className.includes("is-loading")),
    "Must not render infinite loading shimmer after thumbs_loading becomes false"
  );
});

test("stage_ui excludes host from handoff request button and defaults label to Any presenter", () => {
  const { doc } = installDomEnv();
  const handoffStatus = doc.registerElement("settings-handoff-status", new FakeNode("div"));
  const handoffReqBtn = doc.registerElement("settings-handoff-req-btn", new FakeNode("button"));
  const handoffCancelBtn = doc.registerElement("settings-handoff-cancel-btn", new FakeNode("button"));
  doc.registerElement("settings-handoff-queue", new FakeNode("div"));

  const ctrl = createStageUiController({
    basePath: "/tok",
    showToast: () => {},
    haptic: () => {},
    openSettings: () => {},
    openQaInline: () => {},
    getMyClientIp: () => "127.0.0.1",
    getIsAdmin: () => true,
  });
  ctrl.applyConfig({ is_host_client: true, presentation_hud: true, pointer_mode: false });
  ctrl.renderHandoff({ active_ip: null, active_name: "", next_name: "", queue: [] });

  assert.equal(handoffStatus.textContent, "On stage: Any presenter");
  assert.equal(handoffReqBtn.hidden, true);
  assert.equal(handoffCancelBtn.hidden, true);
});

test("presenter_annotate inverse-maps zoomed/panned stylus coordinates and shows eager overlay fallback", () => {
  // Pure viewport math: 2x zoom panned (-100, -50) on a 400x200 stage at (10, 20).
  const rect = { left: 10, top: 20, width: 400, height: 200 };
  const clamped = clampAnnotatePan(-999, 50, 2.0, 400, 200);
  assert.deepEqual(clamped, { scale: 2.0, panX: -400, panY: 0 });

  // Screen click at (110, 70) -> local (100, 50) -> minus pan (-100, -50) = (200, 100) / 2 = (100, 50) -> (0.25, 0.25)
  const pt = transformViewportPoint(110, 70, rect, { scale: 2.0, panX: -100, panY: -50 });
  assert.deepEqual(pt, [0.25, 0.25]);

  // Controller eager fallback banner + contextual dock popover toggle
  const { doc } = installDomEnv();
  const modal = doc.registerElement("annotate-modal", new FakeNode("div"));
  modal.hidden = false;
  const warnEl = doc.registerElement("annotate-overlay-warn", new FakeNode("div"));
  warnEl.hidden = true;
  const toolToggle = doc.registerElement("annotate-tool-toggle", new FakeNode("button"));
  const toolPopover = doc.registerElement("annotate-tool-popover", new FakeNode("div"));
  toolPopover.hidden = true;

  const ctrl = createAnnotateController({
    basePath: "/tok",
    sendWs: () => false,
    isWsOpen: () => false,
    postJson: async () => ({}),
    openModal: () => {},
    closeModal: () => {},
    haptic: () => {},
  });

  ctrl.syncFromPresenterState({
    overlay_status: {
      enabled: true,
      available: false,
      failed: false,
      fallback_reason: "GTK3 missing",
    },
  });
  assert.equal(warnEl.hidden, false);
  assert.ok(warnEl.textContent.includes("GTK3 missing"));

  toolToggle.dispatchEvent("click", { stopPropagation: () => {} });
  assert.equal(toolPopover.hidden, false);
  toolToggle.dispatchEvent("click", { stopPropagation: () => {} });
  assert.equal(toolPopover.hidden, true);
});

test("renderFilteredClients surfaces mac_unavailable_reason when MAC cannot be observed", () => {
  installDomEnv();
  const listEl = new FakeNode("div");
  renderFilteredClients({
    listEl,
    clients: [
      {
        ip: "10.20.30.40",
        display_name: "Calm-Owl",
        mac: null,
        mac_unavailable_reason: "routed subnet or OS ARP restriction (LAN segment only)",
        vendor: "",
        role: "viewer",
        online: true,
        ws: false,
        requests: 2,
        last_seen_ago_s: 1,
      },
    ],
    activeFilters: new Set(),
    pendingTransferState: null,
    adminMode: "first",
    trustStoreEnabled: false,
    postAdmin: () => {},
    confirmAction: async () => true,
  });
  const helpTip = listEl.querySelector(".help-tip-inline");
  assert.ok(helpTip, "Expected inline ? help tip button for unavailable MAC");
  assert.ok(
    String((helpTip.dataset && helpTip.dataset.help) || "").includes("routed subnet"),
    `Expected MAC limitation hint in ? popover: ${helpTip.dataset && helpTip.dataset.help}`
  );
});

test("presenter_stage never flashes loading overlay or spinner in remote mode", () => {
  const { doc } = installDomEnv();
  const previewCard = doc.registerElement("preview-card", new FakeNode("section"));
  const previewEmpty = doc.registerElement("preview-empty", new FakeNode("div"));
  const previewSpinner = doc.registerElement("preview-spinner", new FakeNode("span"));
  previewSpinner.hidden = true;
  doc.registerElement("preview-toggle-btn", new FakeNode("button"));
  doc.registerElement("preview-refresh-btn", new FakeNode("button"));
  doc.registerElement("window-icon", new FakeNode("span"));
  doc.registerElement("presenter-stage", new FakeNode("section"));
  void previewEmpty;

  const stage = createPresenterStageController({
    basePath: "/tok",
    getFlags: () => ({
      presentationHud: false,
      pointerMode: true,
      isPresenting: false,
      isBlacked: false,
      previewEnabled: true,
      latestState: null,
    }),
  });

  stage.loadPreviewFrame(1, { force: false });
  assert.equal(previewCard.classList.contains("is-loading"), false);
  assert.equal(previewSpinner.hidden, true);

  stage.loadPreviewFrame(2, { force: true });
  assert.equal(previewCard.classList.contains("is-loading"), false);
  assert.equal(previewSpinner.hidden, true);
});

test("remote_pad supports desktop client mouse/wheel and unified combined preview zoom reset", () => {
  const { doc } = installDomEnv();
  const sent = [];
  const previewCard = doc.getElementById("preview-card");
  const zoomResetBtn = doc.getElementById("preview-zoom-reset-btn");
  zoomResetBtn.hidden = true;

  const ctrl = createPointerController({
    sendWs: (msg) => {
      sent.push(msg);
      return true;
    },
    isWsOpen: () => true,
    postJson: async () => ({}),
    postFastMouse: async () => true,
    setStatus() {},
    haptic() {},
    openModal() {},
    closeModal() {},
    isTouchDevice: () => false,
  });

  ctrl.applyConfig({ pointer_mode: true, is_host_client: false, scroll_mode: "natural" });
  assert.equal(ctrl.isEnabled(), true);

  // Desktop Ctrl+wheel zooms local preview smoothly and reveals zoom reset badge
  previewCard.dispatchEvent("wheel", {
    ctrlKey: true,
    deltaY: -120,
    preventDefault() {},
  });
  assert.equal(zoomResetBtn.hidden, false);
  assert.ok(zoomResetBtn.textContent.includes("%"));

  // Clicking zoom reset returns to 100% and hides badge
  zoomResetBtn.click();
  assert.equal(zoomResetBtn.hidden, true);

  // Desktop left-click on combined preview dispatches VM-direct absolute click (or fallback click)
  previewCard.dispatchEvent("mousedown", { button: 0, clientX: 50, clientY: 50, preventDefault() {} });
  previewCard.dispatchEvent("mouseup", { button: 0, clientX: 50, clientY: 50 });
  assert.ok(
    sent.some((m) => (m.t === "c" || m.t === "tc") && m.button === "left")
  );
});

test("i18n bundles define every English key across all 7 locales and toggle RTL cleanly", () => {
  const enKeys = Object.keys(MESSAGES.en);
  assert.ok(enKeys.length >= 60, "Expected comprehensive English i18n dictionary");
  for (const { code } of SUPPORTED_LOCALES) {
    const dict = MESSAGES[code];
    assert.ok(dict, `Missing MESSAGES bundle for locale ${code}`);
    for (const key of enKeys) {
      assert.ok(
        typeof dict[key] === "string" && dict[key].trim().length > 0,
        `Missing or empty translation for ${code}.${key}`
      );
    }
  }

  const { doc } = installDomEnv();
  doc.documentElement = { lang: "en", dir: "ltr" };
  const el = new FakeNode("span");
  el.setAttribute("data-i18n", "admin_about");
  el.textContent = "About";
  doc.querySelectorAll = (sel) => (sel === "[data-i18n]" ? [el] : []);

  setLocale("ar");
  assert.equal(doc.documentElement.dir, "rtl");
  assert.equal(doc.documentElement.lang, "ar");
  applyTranslations(doc);
  assert.equal(el.textContent, MESSAGES.ar.admin_about);

  setLocale("en");
  assert.equal(doc.documentElement.dir, "ltr");
});

test("admin_log_panel toggles line wrap (.is-nowrap) and lock-to-latest cleanly", () => {
  const { doc } = installDomEnv();
  const feedEl = doc.registerElement("admin-logs-feed", new FakeNode("div"));
  const wrapBtn = doc.registerElement("admin-logs-wrap-btn", new FakeNode("button"));
  const followBtn = doc.registerElement("admin-logs-follow-btn", new FakeNode("button"));

  createAdminLogPanelController({
    basePath: "/tok",
    showToast: () => {},
    onAuthRevoked: () => {},
    confirmAction: async () => true,
  });

  // Toggle Wrap Off -> adds .is-nowrap
  wrapBtn.click();
  assert.equal(feedEl.classList.contains("is-nowrap"), true);
  assert.equal(wrapBtn.getAttribute("aria-pressed"), "false");

  // Toggle Wrap On -> removes .is-nowrap
  wrapBtn.click();
  assert.equal(feedEl.classList.contains("is-nowrap"), false);
  assert.equal(wrapBtn.getAttribute("aria-pressed"), "true");

  // Toggle Lock Latest Off -> updates aria-pressed
  followBtn.click();
  assert.equal(followBtn.getAttribute("aria-pressed"), "false");
  followBtn.click();
  assert.equal(followBtn.getAttribute("aria-pressed"), "true");
});

test("admin report export modal builds scoped URLs and hides card when session data is empty", async () => {
  const { doc } = installDomEnv();
  const adminPanel = doc.registerElement("admin-console-panel", new FakeNode("div"));
  const tabStatus = doc.registerElement("admin-tab-status", new FakeNode("div"));
  const tabClients = doc.registerElement("admin-tab-clients", new FakeNode("div"));
  const tabLogs = doc.registerElement("admin-tab-logs", new FakeNode("div"));
  const tabAbout = doc.registerElement("admin-tab-about", new FakeNode("div"));
  tabAbout.hidden = true;
  const reportsCard = doc.registerElement("admin-reports-card", new FakeNode("div"));
  reportsCard.hidden = true;
  const reportsSummary = doc.registerElement("admin-reports-summary", new FakeNode("div"));
  const reportDownloadBtn = doc.registerElement("report-download-btn", new FakeNode("a"));
  const reportRedactBtn = doc.registerElement("admin-report-redact-toggle", new FakeNode("button"));
  const reportScopeSeg = doc.registerElement("report-scope-seg", new FakeNode("div"));
  const scopeModBtn = new FakeNode("button");
  scopeModBtn.setAttribute("data-report-scope", "moderation");
  reportScopeSeg.appendChild(scopeModBtn);
  const reportFormatSeg = doc.registerElement("report-format-seg", new FakeNode("div"));
  const fmtJsonBtn = new FakeNode("button");
  fmtJsonBtn.setAttribute("data-report-format", "json");
  reportFormatSeg.appendChild(fmtJsonBtn);
  doc.registerElement("admin-status-summary", new FakeNode("div"));
  doc.registerElement("admin-status-cards", new FakeNode("div"));
  doc.registerElement("admin-about-version", new FakeNode("div"));
  doc.registerElement("admin-about-details", new FakeNode("div"));
  void adminPanel;
  void tabStatus;
  void tabClients;
  void tabLogs;
  void reportsSummary;

  let mockState = {
    mode: "presentation",
    backend: "mock",
    platform: "linux",
    admin_mode: "first",
    version_full: "1.3.1",
    qa: { total: 0, items: [] },
    rehearsal: { visited_slides: 0, slides: [] },
    moderation_count: 0,
    clients: [],
  };
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => mockState });

  const ctrl = createAdminController({
    basePath: "/tok",
    isAdminRoute: () => true,
    openModal: () => {},
    closeModal: () => {},
    showToast: () => {},
    titleEl: new FakeNode("h1"),
    controlsEl: new FakeNode("main"),
    hideRemoteUi: () => {},
  });

  ctrl.renderAdminRoute({ is_admin: true, admin_mode: "first" });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(reportsCard.hidden, true, "Report card must stay hidden when no report data exists");

  mockState = {
    ...mockState,
    moderation_count: 2,
    qa: { total: 1, open_count: 1, pending_count: 0, items: [] },
  };
  ctrl.refreshIfOpen();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(reportsCard.hidden, false, "Report card must appear once report data exists");

  // Select Moderation scope + JSON format + Redact Off -> URL reflects exact params
  reportScopeSeg.dispatchEvent("click", { target: scopeModBtn });
  reportFormatSeg.dispatchEvent("click", { target: fmtJsonBtn });
  reportRedactBtn.click();
  assert.equal(
    reportDownloadBtn.href,
    "/tok/api/admin/reports/export?format=json&scope=moderation&redact=0"
  );
  ctrl.stopPolling();
});

test("presenter_drawer disables slide clicking in deck_open editor mode", () => {
  const { doc } = installDomEnv();
  const slidesModal = doc.registerElement("slides-modal", new FakeNode("div"));
  slidesModal.hidden = false;
  const slidesGrid = doc.registerElement("slides-grid", new FakeNode("div"));
  const jumpInput = doc.registerElement("jump-input", new FakeNode("input"));
  const jumpGoBtn = doc.registerElement("jump-go-btn", new FakeNode("button"));
  doc.registerElement("jump-mode-select", new FakeNode("select"));
  doc.registerElement("deck-open-hint", new FakeNode("div"));
  doc.registerElement("drawer-tab-slides", new FakeNode("button"));
  doc.registerElement("drawer-tab-notes", new FakeNode("button"));

  let jumped = 0;
  const drawer = createPresenterDrawerController({
    basePath: "/tok",
    openModal: () => {},
    closeModal: () => {},
    haptic: () => {},
    onJumpToSlide: async () => {
      jumped += 1;
      return true;
    },
    onUpdateSlideSettings: async () => {},
  });

  drawer.syncSlideControls({
    deck_id: 2,
    deck_name: "Deck.pptx",
    current_slide: 1,
    presentation_phase: "deck_open",
    slides: [
      { number: 1, title: "Intro", has_thumbnail: false },
      { number: 2, title: "Next", has_thumbnail: false },
    ],
  });
  assert.equal(jumpInput.disabled, true);
  assert.equal(jumpGoBtn.disabled, true);
  assert.equal(slidesGrid.children[1].disabled, true);
  slidesGrid.children[1].click();
  assert.equal(jumped, 0, "Clicking slides in editor mode must not jump");
});

test("presenter_annotate shows Live Screen and hides slide arrows when presentation is unfocused", () => {
  const { doc } = installDomEnv();
  const labelEl = doc.registerElement("annotate-slide-label", new FakeNode("span"));
  const prevBtn = doc.registerElement("annotate-prev-btn", new FakeNode("button"));
  const nextBtn = doc.registerElement("annotate-next-btn", new FakeNode("button"));

  const ctrl = createAnnotateController({
    basePath: "/tok",
    sendWs: () => false,
    isWsOpen: () => false,
    postJson: async () => ({}),
    openModal: () => {},
    closeModal: () => {},
    haptic: () => {},
  });

  ctrl.syncFromPresenterState({
    is_presenting: false,
    presentation_phase: "idle",
    current_slide: 3,
    total_slides: 12,
  });
  assert.equal(labelEl.textContent, "Live Screen");
  assert.equal(prevBtn.hidden, true);
  assert.equal(nextBtn.hidden, true);
});

test("stage_ui hides handoff group when disabled or when solo remote client", () => {
  const { doc } = installDomEnv();
  const handoffGroup = doc.registerElement("settings-handoff-group", new FakeNode("div"));
  const handoffReqBtn = doc.registerElement("settings-handoff-req-btn", new FakeNode("button"));
  doc.registerElement("settings-handoff-status", new FakeNode("div"));
  doc.registerElement("settings-handoff-queue", new FakeNode("div"));

  const ctrl = createStageUiController({
    basePath: "/tok",
    showToast: () => {},
    haptic: () => {},
    openSettings: () => {},
    openQaInline: () => {},
    getMyClientIp: () => "192.168.1.50",
    getIsAdmin: () => false,
  });
  ctrl.applyConfig({ is_host_client: false, presentation_hud: true, stage_handoff_enabled: false });
  ctrl.renderHandoff({ enabled: false, peer_count: 2, queue: [] });
  assert.equal(handoffGroup.hidden, true);

  ctrl.renderHandoff({ enabled: true, peer_count: 1, queue: [] });
  assert.equal(handoffGroup.hidden, true, "Solo client must not see Request Control");
  assert.equal(handoffReqBtn.hidden, true);
});

test("admin_charts renders SVG telemetry charts, histogram, and per-client RTT chips safely", () => {
  installDomEnv();
  const host = new FakeNode("div");
  renderAdminHealthCharts(host, {
    rtt_ms: { last: 14, avg: 15.2, p50: 14, p95: 22, jitter: 2.1, samples: 8 },
    encode_ms: {
      last: 7.4,
      avg: 8.1,
      p50: 7.5,
      p95: 14.0,
      fps: 19.5,
      kbps: 142.3,
      avg_kb: 7.3,
      keyframes: 2,
      deltas: 40,
      skipped_identical: 12,
      buckets: { lt_5ms: 5, "5_15ms": 30, "15_30ms": 7, "30_60ms": 0, gt_60ms: 0 },
    },
    frames_sent: 42,
    dropped_frames: 1,
    packet_loss_pct: 2.3,
    queue_depth: 1,
    max_queue_depth: 3,
    ws_connections: 2,
    sse_connections: 2,
    ws_fallbacks: 0,
    per_client_rtt: {
      "192.168.1.44": { last_ms: 14, avg_ms: 15, jitter_ms: 2, transport: "ws" },
    },
    history: [
      { ts: 1000, fps: 18.0, rtt_ms: 16, jitter_ms: 1.5, encode_ms: 8.0, kbps: 120 },
      { ts: 2000, fps: 19.5, rtt_ms: 14, jitter_ms: 2.1, encode_ms: 7.4, kbps: 142 },
    ],
  });
  const svgs = host.querySelectorAll("svg");
  assert.equal(svgs.length, 3, "Expected FPS, RTT/Jitter, and Encode Latency SVG charts");
  const allText = host.textContent;
  assert.match(allText, /19\.5 FPS/);
  assert.match(allText, /14 ms/);
  assert.match(allText, /192\.168\.1\.44/);
});

test("attachSegmentedIndicator and syncPreviewSurfaceBar manage indicator and audio/clipboard bar", () => {
  const { doc } = installDomEnv();
  const seg = new FakeNode("div");
  seg.className = "segmented";
  const b1 = new FakeNode("button");
  b1.className = "seg-btn active";
  b1.offsetLeft = 2;
  b1.offsetTop = 2;
  b1.offsetWidth = 80;
  b1.offsetHeight = 40;
  const b2 = new FakeNode("button");
  b2.className = "seg-btn";
  b2.offsetLeft = 86;
  b2.offsetTop = 2;
  b2.offsetWidth = 90;
  b2.offsetHeight = 40;
  seg.append(b1, b2);

  const sync = attachSegmentedIndicator(seg);
  assert.equal(seg.classList.contains("has-indicator"), true);
  const pill = seg.querySelector(".seg-indicator");
  assert.ok(pill, "Expected .seg-indicator element");
  assert.equal(pill.style.width, "80px");

  b1.classList.remove("active");
  b2.classList.add("active");
  sync();
  assert.equal(pill.style.width, "90px");
  assert.equal(pill.style.transform, "translate3d(86px, 2px, 0)");

  const bar = doc.registerElement("preview-surface-bar", new FakeNode("div"));
  bar.hidden = true;
  const audioBtn = new FakeNode("button");
  audioBtn.hidden = false;
  const zoomBtn = new FakeNode("button");
  zoomBtn.hidden = true;
  bar.append(audioBtn, zoomBtn);
  syncPreviewSurfaceBar();
  assert.equal(bar.hidden, false, "Surface bar must remain visible when Audio button is shown");
  audioBtn.hidden = true;
  syncPreviewSurfaceBar();
  assert.equal(bar.hidden, true);
});
