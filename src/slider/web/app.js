import { createAdminController } from "./admin.js";
import {
  attachSheetSwipeToClose,
  copyTextWithFallback,
  getFocusableElements,
  initSegmentedIndicators,
  isModalVisible,
  syncPreviewSurfaceBar,
} from "./dom_utils.js";
import { createFullscreenController } from "./fullscreen.js";
import { t } from "./i18n.js";
import { createMediaDeckView, createNavJoystickView } from "./media_nav_ui.js";
import { createPresenterController } from "./presenter.js";
import { createAnnotateController } from "./presenter_annotate.js";
import { createQaRehearsalController } from "./presenter_qa_rehearsal.js";
import { createPointerController } from "./remote_pad.js";
import { createStageUiController } from "./stage_ui.js";
import { createTabMetaController } from "./tab_meta.js";

const tabMetaCtrl = createTabMetaController();

const isAdminPathname = (pathname) => /\/admin\/?$/.test(pathname || "");
let currentRouteIsAdmin = isAdminPathname(window.location.pathname);
const getIsAdminRoute = () => currentRouteIsAdmin;
const basePath = window.location.pathname
  .replace(/\/(?:admin|qa|confidence|captions)\/?$/, "")
  .replace(/\/+$/, "");

const controlsEl = document.getElementById("controls");
const titleEl = document.getElementById("remote-title");
const statusDot = document.getElementById("status-dot");
const statusTextEl = document.getElementById("status-text");
const offlineBannerEl = document.getElementById("offline-banner");
const offlineBannerTextEl = document.getElementById("offline-banner-text");
const offlineRetryBtn = document.getElementById("offline-retry-btn");
const mutedBannerEl = document.getElementById("muted-banner");
const toastEl = document.getElementById("toast");
const slidesModal = document.getElementById("slides-modal");
const settingsBtnEl = document.getElementById("settings-btn");
const settingsModalEl = document.getElementById("settings-modal");
const settingsClipboardGroup = document.getElementById("settings-clipboard-group");
const settingsClipboardInput = document.getElementById("settings-clipboard-input");
const settingsClipboardSend = document.getElementById("settings-clipboard-send");
const settingsClipboardPull = document.getElementById("settings-clipboard-pull");
const remoteClipboardBtn = document.getElementById("remote-clipboard-btn");
const clipboardModalEl = document.getElementById("clipboard-modal");
const clipboardHostTextEl = document.getElementById("clipboard-host-text");
const clipboardSendTextEl = document.getElementById("clipboard-send-text");
const clipboardPullBtn = document.getElementById("clipboard-pull-btn");
const clipboardCopyLocalBtn = document.getElementById("clipboard-copy-local-btn");
const clipboardPasteLocalBtn = document.getElementById("clipboard-paste-local-btn");
const clipboardSendBtn = document.getElementById("clipboard-send-btn");
const clipboardSendPasteBtn = document.getElementById("clipboard-send-paste-btn");
const deckInfoModalEl = document.getElementById("deck-info-modal");
const adminBtnEl = document.getElementById("admin-btn");
const adminBackLinkEl = document.getElementById("admin-back-link");
const adminDeniedBackEl = document.getElementById("admin-denied-back");
const hostStudioPanelEl = document.getElementById("host-studio-panel");
const hostStudioFullEl = document.getElementById("host-studio-full");
const hostStudioDebugBarEl = document.getElementById("host-studio-debug-bar");
const hostStudioAdminBtn = document.getElementById("host-studio-admin-btn");
const hostStudioClearInkBtn = document.getElementById("host-studio-clear-ink-btn");
const hostStudioDebugBtn = document.getElementById("host-studio-debug-btn");
const hostStudioExitDebugBtn = document.getElementById("host-studio-exit-debug-btn");
const hostStudioDeckNameEl = document.getElementById("host-studio-deck-name");
const hostStudioSlideBadgeEl = document.getElementById("host-studio-slide-badge");
const hostStudioDiagModeEl = document.getElementById("host-studio-diag-mode");
const hostStudioDiagOverlayEl = document.getElementById("host-studio-diag-overlay");
const hostStudioDiagPhaseEl = document.getElementById("host-studio-diag-phase");
const hostStudioNotesBodyEl = document.getElementById("host-studio-notes-body");
const pinModalEl = document.getElementById("pin-modal");
const settingsMediaVolSeg = document.getElementById("settings-media-vol-seg");
const settingsMediaAudioBtn = document.getElementById("settings-media-audio-btn");
const settingsNavStyleSeg = document.getElementById("settings-nav-style-seg");
const settingsRemoteMediaBtn = document.getElementById("settings-remote-media-btn");
let latestRemoteAudioState = { enabled: false, available: false };

const MEDIA_VOL_STYLE_KEY = "slider_media_vol_style";
const NAV_STYLE_KEY = "slider_nav_style";
const REMOTE_MEDIA_CONTROLS_KEY = "slider_remote_media_controls";
let mediaVolStyle = "slider";
let navControlStyle = "arrows";
let showRemoteMediaControls = false;
try {
  if (localStorage.getItem(MEDIA_VOL_STYLE_KEY) === "buttons") {
    mediaVolStyle = "buttons";
  }
  if (localStorage.getItem(NAV_STYLE_KEY) === "joystick") {
    navControlStyle = "joystick";
  }
  if (localStorage.getItem(REMOTE_MEDIA_CONTROLS_KEY) === "1") {
    showRemoteMediaControls = true;
  }
} catch (_) {}
let activeMediaDeck = null;
let activeNavJoystick = null;
const pinVerifyForm = document.getElementById("pin-verify-form");
const pinVerifyInput = document.getElementById("pin-verify-input");
const pinVerifyError = document.getElementById("pin-verify-error");
const pinVerifySubmit = document.getElementById("pin-verify-submit");

const CLIENT_PROTOCOL_VERSION = 2;
let serverBootEpoch = null;
let protocolReloadScheduled = false;

function handleProtocolVersion(serverVersion) {
  if (typeof serverVersion !== "number" || serverVersion === CLIENT_PROTOCOL_VERSION) {
    return;
  }
  if (protocolReloadScheduled) {
    return;
  }
  protocolReloadScheduled = true;
  showToast(`Server protocol v${serverVersion} detected — reloading UI…`);
  try {
    const key = `slider_proto_reload_${serverVersion}`;
    if (typeof sessionStorage !== "undefined" && sessionStorage.getItem(key) === "1") {
      return;
    }
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.setItem(key, "1");
    }
  } catch (_) {}
  setTimeout(() => {
    window.location.reload();
  }, 600);
}
let toastTimer = null;
let clientMuted = false;
let isBlackScreen = false;
let currentPresentationPhase = "";
let blankBtnEl = null;
let blankBaseColor = "#424242";
let hostDebugRemote = false;

function syncBlankAvailability() {
  if (!blankBtnEl) {
    return;
  }
  const inSlideshow = currentPresentationPhase === "presenting";
  blankBtnEl.hidden = !inSlideshow;
  blankBtnEl.classList.toggle("is-unavailable", !inSlideshow);
  blankBtnEl.setAttribute("aria-disabled", String(!inSlideshow));
  blankBtnEl.title = inSlideshow
    ? "Toggle black screen (B) during fullscreen slideshow"
    : "Black screen (B) only works in fullscreen slideshow mode (press F5 first)";
}

function setBlackScreenState(active) {
  isBlackScreen = Boolean(active);
  if (!blankBtnEl) {
    return;
  }
  const iconEl = blankBtnEl.querySelector(".btn-icon");
  const labelEl = blankBtnEl.querySelector(".btn-label");
  blankBtnEl.classList.toggle("is-blacked", isBlackScreen);
  blankBtnEl.setAttribute("aria-pressed", String(isBlackScreen));
  if (isBlackScreen) {
    if (iconEl) {
      iconEl.replaceChildren();
      appendActionIcon(iconEl, "sun");
    }
    if (labelEl) labelEl.textContent = t("unblack", "Unblack");
  } else {
    if (iconEl) {
      iconEl.replaceChildren();
      appendActionIcon(iconEl, "blank");
    }
    if (labelEl) labelEl.textContent = t("black_screen", "Black");
    blankBtnEl.style.backgroundColor = blankBaseColor;
  }
  syncBlankAvailability();
}

function syncHostStudioState(state) {
  if (!state || !hostStudioPanelEl) {
    return;
  }
  const isPres = Boolean(state.is_presenting);
  const deckTitle = state.deck_name || (state.window && state.window.title) || "No active deck detected";
  if (hostStudioDeckNameEl) {
    hostStudioDeckNameEl.textContent = deckTitle;
  }
  if (hostStudioSlideBadgeEl) {
    const cur = state.current_slide || 1;
    const total = state.total_slides || 0;
    const phase = state.presentation_phase || "";
    if (!isPres) {
      hostStudioSlideBadgeEl.textContent = "Standby";
    } else if (phase === "deck_open") {
      hostStudioSlideBadgeEl.textContent = total > 0 ? `Editor · ${cur}/${total}` : "Editor";
    } else {
      hostStudioSlideBadgeEl.textContent = total > 0 ? `Slide ${cur}/${total}` : `Slide ${cur}`;
    }
  }
  if (hostStudioDiagModeEl) {
    const modeName = state.mode || (lastRenderedConfig && lastRenderedConfig.mode) || "—";
    hostStudioDiagModeEl.textContent = `Mode: ${modeName}`;
  }
  if (hostStudioDiagOverlayEl) {
    const ov = state.overlay_status;
    if (!ov || !ov.enabled) {
      hostStudioDiagOverlayEl.textContent = "Overlay: disabled";
    } else if (ov.failed || ov.available === false) {
      hostStudioDiagOverlayEl.textContent = "Overlay: browser fallback";
      hostStudioDiagOverlayEl.title = ov.fallback_reason || "Native overlay unavailable";
    } else if (ov.active) {
      hostStudioDiagOverlayEl.textContent = `Overlay: ${ov.backend || "active"}`;
    } else {
      hostStudioDiagOverlayEl.textContent = "Overlay: ready (idle)";
    }
  }
  if (hostStudioDiagPhaseEl) {
    const phase = state.presentation_phase || (isPres ? "presenting" : "idle");
    hostStudioDiagPhaseEl.textContent = `Stage: ${phase}`;
  }
  if (hostStudioNotesBodyEl) {
    const notes = typeof state.current_notes === "string" ? state.current_notes.trim() : "";
    hostStudioNotesBodyEl.textContent =
      notes || "Speaker notes for the active slide will appear here automatically.";
    hostStudioNotesBodyEl.classList.toggle("is-empty", !notes);
  }
}

let lastKnownClientIp = "";
let lastKnownClientName = "";
let muteCountdownTimer = null;
let muteCountdownUntilMs = 0;
let lastMutedRole = "";

function formatMuteCountdown(seconds) {
  const s = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (s <= 0) return "";
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return mins > 0 ? `${mins}m ${String(rem).padStart(2, "0")}s` : `${rem}s`;
}

function renderMutedBanner() {
  if (!mutedBannerEl) return;
  const isViewer = lastMutedRole === "viewer";
  const isModerator = lastMutedRole === "moderator";
  mutedBannerEl.hidden = !(clientMuted || isViewer || isModerator);
  if (isViewer) {
    mutedBannerEl.textContent = t("view_only_qa", "Viewer mode · Q&A & Reactions active");
    return;
  }
  if (isModerator) {
    mutedBannerEl.textContent = t("moderator_mode", "Moderator · Q&A triage");
    return;
  }
  const remS = muteCountdownUntilMs > Date.now() ? (muteCountdownUntilMs - Date.now()) / 1000 : 0;
  const remTxt = formatMuteCountdown(remS);
  const baseMuted = t("muted_banner", "View-only mode — input muted by admin");
  mutedBannerEl.textContent = remTxt ? `${baseMuted} (${remTxt})` : baseMuted;
}

function setMutedState(muted, role = "", muteRemainingS = 0) {
  clientMuted = Boolean(muted);
  if (role !== undefined && role !== null && role !== "") {
    lastMutedRole = role;
  } else if (!clientMuted) {
    lastMutedRole = "";
  }
  const isViewer = lastMutedRole === "viewer";
  const isModerator = lastMutedRole === "moderator";
  if (muteCountdownTimer !== null) {
    clearInterval(muteCountdownTimer);
    muteCountdownTimer = null;
  }
  const rem = Number(muteRemainingS) || 0;
  if (clientMuted && rem > 0 && !isViewer && !isModerator) {
    muteCountdownUntilMs = Date.now() + rem * 1000;
    muteCountdownTimer = setInterval(() => {
      if (!clientMuted || Date.now() >= muteCountdownUntilMs) {
        clearInterval(muteCountdownTimer);
        muteCountdownTimer = null;
        muteCountdownUntilMs = 0;
        renderMutedBanner();
        reloadRemoteConfig().catch(() => {});
        return;
      }
      renderMutedBanner();
    }, 1000);
  } else if (!clientMuted) {
    muteCountdownUntilMs = 0;
  }
  renderMutedBanner();
  document.body.classList.toggle("is-client-muted", clientMuted);
  document.body.classList.toggle("is-viewer-role", isViewer);
  document.body.classList.toggle("is-moderator-role", isModerator);
}
let controlWs = null;
let wsReconnectTimer = null;
let wsPingTimer = null;
let wsRetryMs = 800;
let lastWsAttemptAt = 0;
let wsOpenedOnce = false;
let wsFallbackNoticeShown = false;
let configReloadInFlight = false;
let configReloadPending = false;
let wakeLockSentinel = null;
let wakeLockInFlight = false;
let pendingHistoryBack = 0;
let navSeq = 0;

function disconnectControlSocket() {
  clearTimeout(wsReconnectTimer);
  wsReconnectTimer = null;
  clearInterval(wsPingTimer);
  wsPingTimer = null;
  if (controlWs) {
    const sock = controlWs;
    controlWs = null;
    try {
      sock.close();
    } catch (_) {}
  }
}

async function reloadRemoteConfig() {
  if (currentRouteIsAdmin) {
    return;
  }
  if (configReloadInFlight) {
    configReloadPending = true;
    return;
  }
  configReloadInFlight = true;
  try {
    const resp = await fetch(`${basePath}/api/config`);
    if (!resp.ok) {
      return;
    }
    const config = await resp.json();
    renderControls(config);
    syncPointerSocket();
    if (presenterCtrl.isHudEnabled() || presenterCtrl.isPointerMode()) {
      presenterCtrl.fetchState();
    }
  } catch (_) {
  } finally {
    configReloadInFlight = false;
    if (configReloadPending) {
      configReloadPending = false;
      reloadRemoteConfig();
    }
  }
}
let swipeConfig = { left: null, right: null };
let touchStartX = null;
let touchStartY = null;
let lastSwipeAt = 0;
const modalTriggers = new WeakMap();
const modalCloseTimers = new WeakMap();

function describeAccessError(code, fallback) {
  switch (code) {
    case "pin_required":
      return "Room PIN required — enter the Join PIN to unlock.";
    case "single_client_locked":
      return "Room is in Single-Client mode and locked to another device.";
    case "token_expired":
      return "Session link expired (token rotated). Scan the new QR code on the host.";
    case "client_banned":
      return "This device has been banned by the session admin.";
    case "admin_already_claimed":
      return "Admin QR was already claimed by another device. Use a Presenter, Moderator, or Viewer link.";
    case "join_rejected":
      return "Host is currently rejecting new connections.";
    case "server_standby":
      return t("server_standby_banner", "Server in Standby — waiting to resume…");
    default:
      return fallback || "Server unreachable — reconnecting…";
  }
}

let lastAccessProbeAt = 0;
let currentConnectionStatus = "connecting";
let lastNotifiedConnState = "connected";
let standbyPollTimer = null;
let standbyMissCount = 0;
let offlinePollTimer = null;

function stopStandbyPoll() {
  standbyMissCount = 0;
  if (standbyPollTimer !== null) {
    clearInterval(standbyPollTimer);
    standbyPollTimer = null;
  }
}

function stopOfflinePoll() {
  if (offlinePollTimer !== null) {
    clearInterval(offlinePollTimer);
    offlinePollTimer = null;
  }
}

function notifyConnectionTransition(nextState, msg) {
  if (lastNotifiedConnState === nextState) {
    return;
  }
  lastNotifiedConnState = nextState;
  if (msg) {
    showToast(msg);
  }
}

function startOfflinePoll() {
  if (offlinePollTimer !== null) {
    return;
  }
  offlinePollTimer = setInterval(async () => {
    if (typeof document !== "undefined" && document.visibilityState === "hidden") {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/health`, { cache: "no-store" });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        stopOfflinePoll();
        setStatus("connected");
        notifyConnectionTransition("connected", t("reconnected_to_server", "Reconnected to server"));
        if (!lastRenderedConfig && !currentRouteIsAdmin) {
          init();
        } else if (currentRouteIsAdmin && adminCtrl) {
          if (!lastRenderedConfig) {
            init();
          } else {
            adminCtrl.refreshIfOpen();
          }
        } else {
          presenterCtrl.connectEvents();
          presenterCtrl.fetchState();
        }
      } else if (resp.status === 503 && data && data.error_code === "server_standby") {
        stopOfflinePoll();
        handleServerStatusEvent({ status: "standby" });
      }
    } catch (_) {}
  }, 4000);
}

function startStandbyPoll() {
  stopOfflinePoll();
  if (standbyPollTimer !== null) {
    return;
  }
  standbyMissCount = 0;
  standbyPollTimer = setInterval(async () => {
    if (typeof document !== "undefined" && document.visibilityState === "hidden") {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/health`, { cache: "no-store" });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        stopStandbyPoll();
        setStatus("connected");
        notifyConnectionTransition("connected", t("reconnected_to_server", "Reconnected to server"));
        if (!lastRenderedConfig) {
          init();
        } else if (currentRouteIsAdmin && adminCtrl) {
          adminCtrl.refreshIfOpen();
        } else {
          presenterCtrl.connectEvents();
          presenterCtrl.fetchState();
        }
        return;
      }
      if (resp.status === 503 && data && data.error_code === "server_standby") {
        standbyMissCount = 0;
        return;
      }
    } catch (_) {
      standbyMissCount += 1;
      if (standbyMissCount >= 2) {
        // Host completely quit Slider (socket closed) -> transition orange -> red cleanly once
        stopStandbyPoll();
        const stoppedMsg = t("server_stopped_banner", "Server offline — Slider was closed");
        setStatus("error", stoppedMsg);
        notifyConnectionTransition("error", stoppedMsg);
        startOfflinePoll();
      }
    }
  }, 2200);
}

function handleServerStatusEvent(payload) {
  const st = String((payload && payload.status) || "").toLowerCase();
  if (st === "standby") {
    stopOfflinePoll();
    const msg = t("server_standby_banner", "Server in Standby — waiting to resume…");
    setStatus("standby", msg);
    notifyConnectionTransition("standby", msg);
    startStandbyPoll();
  } else if (st === "stopped") {
    stopStandbyPoll();
    const msg = t("server_stopped_banner", "Server offline — Slider was closed");
    setStatus("error", msg);
    notifyConnectionTransition("error", msg);
    startOfflinePoll();
  } else if (st === "running" || st === "online") {
    stopStandbyPoll();
    stopOfflinePoll();
    setStatus("connected");
    notifyConnectionTransition("connected", "");
  }
}

async function probeConnectionDiagnosis() {
  const now = Date.now();
  if (now - lastAccessProbeAt < 1200) {
    return;
  }
  lastAccessProbeAt = now;
  try {
    const resp = await fetch(`${basePath}/api/config`);
    const data = await resp.json().catch(() => ({}));
    if (resp.ok) {
      stopStandbyPoll();
      stopOfflinePoll();
      if (data && data.pin_required && !data.pin_verified && pinModalEl) {
        setStatus("connected");
        if (!isModalVisible(pinModalEl)) {
          openModal(pinModalEl);
          if (pinVerifyInput) pinVerifyInput.focus();
        }
        return;
      }
      setStatus("connected");
      return;
    }
    if (resp.status === 503 && data && data.error_code === "server_standby") {
      handleServerStatusEvent({ status: "standby" });
      return;
    }
    if (resp.status === 401 || resp.status === 403 || resp.status === 404 || resp.status === 410) {
      const code =
        data && data.error_code
          ? data.error_code
          : resp.status === 410
            ? "token_expired"
            : "";
      if (code === "pin_required" && pinModalEl) {
        setStatus("connected");
        if (!isModalVisible(pinModalEl)) {
          openModal(pinModalEl);
          if (pinVerifyInput) pinVerifyInput.focus();
        }
        return;
      }
      setStatus(
        "error",
        describeAccessError(code, (data && data.error) || (resp.status === 404 ? "Endpoint not found (HTTP 404)" : ""))
      );
      return;
    }
    setStatus("error", (data && data.error) || `Server error (HTTP ${resp.status})`);
  } catch (_) {
    if (currentConnectionStatus === "standby") {
      standbyMissCount += 1;
      if (standbyMissCount < 2) {
        startStandbyPoll();
        return;
      }
      stopStandbyPoll();
    }
    const errMsg =
      typeof navigator !== "undefined" && navigator.onLine === false
        ? "Device offline — waiting for Wi-Fi…"
        : "Server is offline or unreachable — retrying…";
    setStatus("error", errMsg);
    notifyConnectionTransition("error", errMsg);
    startOfflinePoll();
  }
}

function setStatus(state, detailMsg = "") {
  currentConnectionStatus = state;
  statusDot.className = `status-dot ${state}`;
  tabMetaCtrl.update({ connectionStatus: state, isAdminRoute: currentRouteIsAdmin });
  if (statusTextEl) {
    statusTextEl.textContent =
      state === "connected"
        ? "Connected"
        : state === "standby"
          ? "Standby"
          : state === "error"
            ? "Connection error"
            : "Connecting";
  }
  if (offlineBannerEl) {
    if (state === "connected") {
      stopStandbyPoll();
      stopOfflinePoll();
      lastNotifiedConnState = "connected";
      offlineBannerEl.hidden = true;
    } else if (state === "standby") {
      offlineBannerEl.hidden = false;
      if (offlineBannerTextEl) {
        offlineBannerTextEl.textContent =
          detailMsg || t("server_standby_banner", "Server in Standby — waiting to resume…");
      }
    } else if (state === "error") {
      offlineBannerEl.hidden = false;
      if (offlineBannerTextEl) {
        offlineBannerTextEl.textContent =
          detailMsg ||
          (typeof navigator !== "undefined" && navigator.onLine === false
            ? "Device offline — waiting for Wi-Fi…"
            : "Server unreachable — reconnecting…");
      }
    }
  }
}

let toastHideTimer = null;
let toastSeq = 0;
let toastDragActive = false;
let toastDragStartX = 0;
let toastDragStartY = 0;
let toastDragDx = 0;
let toastDragDy = 0;

function hideToast({ animated = false, exitX = 0, exitY = 14 } = {}) {
  clearTimeout(toastTimer);
  toastTimer = null;
  clearTimeout(toastHideTimer);
  toastHideTimer = null;
  if (!toastEl || toastEl.hidden) {
    return;
  }
  toastDragActive = false;
  toastEl.classList.remove("is-entering", "is-dragging");
  if (!animated) {
    toastEl.hidden = true;
    toastEl.classList.remove("is-help", "is-dismissing");
    toastEl.style.transform = "";
    toastEl.style.opacity = "";
    return;
  }
  const mySeq = ++toastSeq;
  toastEl.classList.add("is-dismissing");
  // Ensure any inline drag transform is committed before transitioning to the exit position.
  void toastEl.offsetWidth;
  toastEl.style.transform = `translate3d(calc(-50% + ${Math.round(exitX)}px), ${Math.round(exitY)}px, 0)`;
  toastEl.style.opacity = "0";
  toastHideTimer = setTimeout(() => {
    if (toastSeq !== mySeq) {
      return;
    }
    toastHideTimer = null;
    toastEl.hidden = true;
    toastEl.classList.remove("is-help", "is-dismissing");
    toastEl.style.transform = "";
    toastEl.style.opacity = "";
  }, 190);
}

function showToast(message, { isHelp = false, durationMs = 0 } = {}) {
  if (!toastEl) {
    return;
  }
  toastSeq += 1;
  clearTimeout(toastTimer);
  clearTimeout(toastHideTimer);
  toastHideTimer = null;
  toastDragActive = false;

  const bodySpan = document.createElement("span");
  bodySpan.className = "toast-body";
  bodySpan.textContent = String(message || "");
  toastEl.replaceChildren(bodySpan);
  if (isHelp) {
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-close-btn";
    closeBtn.setAttribute("aria-label", "Dismiss help message");
    closeBtn.textContent = "✕";
    closeBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      hideToast({ animated: true, exitX: 0, exitY: 14 });
    });
    toastEl.appendChild(closeBtn);
  }
  toastEl.classList.remove("is-dragging", "is-dismissing", "is-entering");
  toastEl.classList.toggle("is-help", Boolean(isHelp));
  toastEl.style.transform = "";
  toastEl.style.opacity = "";
  toastEl.hidden = false;
  void toastEl.offsetWidth;
  toastEl.classList.add("is-entering");

  const timeout = durationMs || (isHelp ? 6000 : 2600);
  toastTimer = setTimeout(() => {
    hideToast({ animated: true, exitX: 0, exitY: 14 });
  }, timeout);
}

if (toastEl) {
  toastEl.addEventListener("pointerdown", (e) => {
    if (e.target && e.target.closest && e.target.closest(".toast-close-btn")) {
      return;
    }
    if (toastEl.classList.contains("is-dismissing")) {
      return;
    }
    toastDragActive = true;
    toastDragStartX = e.clientX;
    toastDragStartY = e.clientY;
    toastDragDx = 0;
    toastDragDy = 0;
    clearTimeout(toastTimer);
    toastEl.classList.remove("is-entering");
    toastEl.classList.add("is-dragging");
    if (typeof toastEl.setPointerCapture === "function") {
      try {
        toastEl.setPointerCapture(e.pointerId);
      } catch (_) {}
    }
  });
  toastEl.addEventListener("pointermove", (e) => {
    if (!toastDragActive) return;
    toastDragDx = e.clientX - toastDragStartX;
    toastDragDy = Math.max(0, e.clientY - toastDragStartY);
    const dist = Math.hypot(toastDragDx, toastDragDy);
    toastEl.style.transform = `translate3d(calc(-50% + ${Math.round(toastDragDx)}px), ${Math.round(toastDragDy)}px, 0)`;
    toastEl.style.opacity = String(Math.max(0.2, 1 - dist / 180));
  });
  const finishToastDrag = () => {
    if (!toastDragActive) return;
    toastDragActive = false;
    toastEl.classList.remove("is-dragging");
    const absX = Math.abs(toastDragDx);
    const absY = toastDragDy;
    if (absX >= 52 || absY >= 36) {
      // Dismiss cleanly along the dominant swipe axis (left, right, or down) without bouncing down.
      if (absX >= absY) {
        hideToast({
          animated: true,
          exitX: Math.sign(toastDragDx || 1) * 280,
          exitY: Math.round(toastDragDy),
        });
      } else {
        hideToast({
          animated: true,
          exitX: Math.round(toastDragDx),
          exitY: 110,
        });
      }
      return;
    }
    toastEl.style.transform = "";
    toastEl.style.opacity = "";
    const isHelp = toastEl.classList.contains("is-help");
    toastTimer = setTimeout(
      () => hideToast({ animated: true, exitX: 0, exitY: 14 }),
      isHelp ? 5000 : 2200
    );
  };
  toastEl.addEventListener("pointerup", finishToastDrag);
  toastEl.addEventListener("pointercancel", finishToastDrag);
}

document.addEventListener("click", (e) => {
  const helpBtn = e.target && e.target.closest ? e.target.closest("[data-help]") : null;
  if (!helpBtn) {
    return;
  }
  const msg = helpBtn.getAttribute("data-help");
  if (msg) {
    showToast(msg, { isHelp: true, durationMs: 6000 });
  }
});

function haptic() {
  if (typeof navigator.vibrate === "function") {
    navigator.vibrate(20);
  }
}

function sendWs(payload) {
  if (!controlWs || controlWs.readyState !== WebSocket.OPEN || controlWs.bufferedAmount > 16384) {
    return false;
  }
  try {
    controlWs.send(JSON.stringify(payload));
    return true;
  } catch (_) {
    return false;
  }
}

const isWsOpen = () => Boolean(controlWs && controlWs.readyState === WebSocket.OPEN);

let adminCtrl = null;

async function postControlJson(path, payload = undefined) {
  try {
    const opts = { method: "POST" };
    if (payload !== undefined) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(payload);
    }
    const resp = await fetch(`${basePath}${path}`, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      if (resp.status === 423) {
        setMutedState(true);
        setStatus("connected");
      } else if (resp.status === 403 && data && data.error_code === "pin_required" && pinModalEl) {
        setStatus("connected");
        if (!isModalVisible(pinModalEl)) {
          openModal(pinModalEl);
          if (pinVerifyInput) pinVerifyInput.focus();
        }
        return null;
      } else if (resp.status === 503 && data && data.error_code === "server_standby") {
        handleServerStatusEvent({ status: "standby" });
        return null;
      } else if (resp.status === 403 || resp.status === 401 || resp.status === 410) {
        const msg = describeAccessError(
          (data && data.error_code) || (resp.status === 410 ? "token_expired" : ""),
          data && data.error
        );
        setStatus("error", msg);
        showToast(msg);
        return null;
      } else if (resp.status === 404) {
        if (data && data.error_code === "token_expired") {
          const msg = describeAccessError("token_expired", data.error);
          setStatus("error", msg);
          showToast(msg);
        } else {
          showToast((data && data.error) || "Action not available");
        }
        return null;
      } else if (resp.status >= 500) {
        setStatus("error");
      }
      showToast((data && data.error) || `HTTP ${resp.status}`);
      return null;
    }
    if (clientMuted) {
      setMutedState(false);
    }
    setStatus("connected");
    return data;
  } catch (_) {
    setStatus("error");
    showToast("Connection lost");
    return null;
  }
}

async function postFastMouse(endpoint, payload) {
  try {
    const resp = await fetch(`${basePath}/api/mouse/${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      if (clientMuted) {
        setMutedState(false);
      }
      return true;
    }
    if (resp.status === 423) {
      setMutedState(true);
    }
    return false;
  } catch (_) {
    return false;
  }
}

async function postFastLaser(payload) {
  try {
    const resp = await fetch(`${basePath}/api/annotate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      if (clientMuted) {
        setMutedState(false);
      }
      return true;
    }
    if (resp.status === 423) {
      setMutedState(true);
    }
    return false;
  } catch (_) {
    return false;
  }
}

function getAllModalElements() {
  return [
    adminCtrl ? adminCtrl.confirmModalElement : null,
    adminCtrl ? adminCtrl.transferModalElement : null,
    adminCtrl ? adminCtrl.inviteModalElement : null,
    document.getElementById("report-export-modal"),
    deckInfoModalEl,
    clipboardModalEl,
    pinModalEl,
    settingsModalEl,
    slidesModal,
    annotateCtrl ? annotateCtrl.modalElement : null,
    ...(qaRehearsalCtrl ? qaRehearsalCtrl.modalElements : []),
    pointerCtrl ? pointerCtrl.modalElement : null,
  ].filter(Boolean);
}

function getActiveModal() {
  return getAllModalElements().find((el) => isModalVisible(el)) || null;
}

function dismissActiveModal(activeModal, opts = {}) {
  if (!activeModal) {
    return;
  }
  if (adminCtrl && activeModal === adminCtrl.confirmModalElement) {
    adminCtrl.closeConfirmModal(opts);
  } else if (adminCtrl && activeModal === adminCtrl.transferModalElement) {
    adminCtrl.closeTransferPrompt({ ...opts, dismissed: true });
  } else {
    closeModal(activeModal, opts);
  }
}

function restoreTriggerFocus(modalEl) {
  const trigger = modalTriggers.get(modalEl);
  modalTriggers.delete(modalEl);
  if (
    !getActiveModal() &&
    trigger &&
    trigger.isConnected !== false &&
    typeof trigger.focus === "function"
  ) {
    trigger.focus();
  }
}

function openModal(modalEl, triggerEl) {
  const prevTimer = modalCloseTimers.get(modalEl);
  if (prevTimer) {
    clearTimeout(prevTimer);
    modalCloseTimers.delete(modalEl);
  }
  const wasClosed = modalEl.hidden || modalEl.classList.contains("is-closing");
  modalTriggers.set(modalEl, triggerEl || document.activeElement);
  modalEl.classList.remove("is-closing");
  modalEl.hidden = false;
  if (wasClosed && modalEl.id) {
    if (!(history.state && history.state.psModal === modalEl.id)) {
      history.pushState({ psModal: modalEl.id }, "");
    }
  }
  const sheet = modalEl.querySelector(".modal-sheet");
  if (sheet) {
    sheet.style.transform = "";
    sheet.style.transition = "";
  }
  const openNow = () => {
    modalEl.classList.add("is-open");
    syncSegmentedIndicators();
    const quickFocus =
      (sheet && sheet.querySelector("[data-autofocus], .modal-close")) ||
      getFocusableElements(sheet || modalEl)[0];
    if (quickFocus && typeof quickFocus.focus === "function") {
      quickFocus.focus();
    }
  };
  // Force initial closed layout flush before adding .is-open so top/bottom sheets always animate smoothly.
  if (typeof modalEl.getBoundingClientRect === "function") {
    void modalEl.getBoundingClientRect();
  }
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(() => {
      requestAnimationFrame(openNow);
    });
  } else {
    openNow();
  }
}

function closeModal(modalEl, { fromDrag = false, fromPopstate = false, suppressFocusRestore = false } = {}) {
  if (modalEl.hidden || modalEl.classList.contains("is-closing")) {
    return;
  }
  if (suppressFocusRestore) {
    modalTriggers.delete(modalEl);
  }
  if (!fromPopstate && modalEl.id && history.state && history.state.psModal === modalEl.id) {
    pendingHistoryBack += 1;
    history.back();
  }
  const isLaserModal = Boolean(pointerCtrl && modalEl === pointerCtrl.modalElement);
  const isAnnotateModal = Boolean(annotateCtrl && modalEl === annotateCtrl.modalElement);
  if (isLaserModal && pointerCtrl && typeof pointerCtrl.releaseDrag === "function") {
    pointerCtrl.releaseDrag();
  }
  if (isAnnotateModal && annotateCtrl && typeof annotateCtrl.onModalClosed === "function") {
    annotateCtrl.onModalClosed();
  }
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const sheet = modalEl.querySelector(".modal-sheet");
  if (reduced) {
    modalEl.classList.remove("is-open", "is-closing");
    if (sheet) {
      sheet.style.transform = "";
      sheet.style.transition = "";
    }
    modalEl.hidden = true;
    if (isLaserModal || isAnnotateModal) {
      syncPointerSocket();
    }
    restoreTriggerFocus(modalEl);
    return;
  }

  modalEl.classList.add("is-closing");
  modalEl.classList.remove("is-open");
  if (isLaserModal || isAnnotateModal) {
    syncPointerSocket();
  }
  if (sheet) {
    sheet.style.transition = "";
    if (fromDrag) {
      requestAnimationFrame(() => {
        sheet.style.transform = "";
      });
    } else {
      sheet.style.transform = "";
    }
  }

  const timer = setTimeout(() => {
    modalCloseTimers.delete(modalEl);
    modalEl.hidden = true;
    modalEl.classList.remove("is-closing");
    if (sheet) {
      sheet.style.transform = "";
      sheet.style.transition = "";
    }
    if (isLaserModal || isAnnotateModal) {
      syncPointerSocket();
    }
    restoreTriggerFocus(modalEl);
  }, 230);
  modalCloseTimers.set(modalEl, timer);
}

const presenterCtrl = createPresenterController({
  basePath,
  isAdminRoute: getIsAdminRoute,
  isUiSuppressed: () => isHostStudioActive(),
  openModal,
  closeModal,
  postJson: postControlJson,
  onProtocolVersion: handleProtocolVersion,
  setStatus,
  showToast,
  haptic,
  onMutedChange: setMutedState,
  onPresentingChange(active) {
    if (!active && isBlackScreen) {
      setBlackScreenState(false);
    }
  },
  onAdminChange(isAdmin) {
    const granted = Boolean(isAdmin);
    if (lastRenderedConfig) {
      lastRenderedConfig.is_admin = granted;
      if (granted) {
        lastRenderedConfig.client_role = "admin";
      } else if (lastRenderedConfig.client_role === "admin") {
        lastRenderedConfig.client_role = "presenter";
      }
      syncClipboardUi(
        Boolean(lastRenderedConfig.clipboard_enabled),
        granted,
        Boolean(lastRenderedConfig.pointer_mode)
      );
      syncSettingsIdentity(lastRenderedConfig);
      syncSettingsVisibility(lastRenderedConfig);
      if (granted) {
        syncDrawButtonVisibility(true);
      }
    }
    if (adminCtrl) {
      adminCtrl.setAdminStatus(granted);
    }
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.setAdminStatus(granted);
    }
    if (annotateCtrl && typeof annotateCtrl.syncSettingsUi === "function") {
      annotateCtrl.syncSettingsUi();
    }
    if (stageUiCtrl && typeof stageUiCtrl.syncFromState === "function") {
      stageUiCtrl.syncFromState(presenterCtrl.getLatestState());
    }
  },
  onBlackChange(blacked) {
    setBlackScreenState(blacked);
  },
  onTransferChange(pending) {
    if (adminCtrl) {
      adminCtrl.handleTransferPrompt(pending);
    }
  },
  onAdminStateChanged() {
    if (currentRouteIsAdmin && adminCtrl) {
      adminCtrl.refreshIfOpen();
    }
  },
  onConfigChanged(patch) {
    if (
      patch &&
      typeof patch === "object" &&
      !patch.mode &&
      patch.client_paint_enabled === undefined &&
      patch.lock_ip === undefined &&
      (patch.auto_title_mode !== undefined || patch.title !== undefined)
    ) {
      if (lastRenderedConfig) {
        if (patch.auto_title_mode !== undefined) {
          lastRenderedConfig.auto_title_mode = patch.auto_title_mode;
        }
        if (patch.title !== undefined && patch.title) {
          lastRenderedConfig.title = patch.title;
        }
      }
      if (patch.title && titleEl) {
        titleEl.textContent = patch.title;
      }
      tabMetaCtrl.update({
        ...(patch.title ? { baseTitle: patch.title } : {}),
        ...(patch.auto_title_mode !== undefined ? { autoTitleMode: patch.auto_title_mode } : {}),
        isAdminRoute: currentRouteIsAdmin,
      });
      return;
    }
    reloadRemoteConfig();
  },
  onAnnotationUpdate(snap) {
    if (annotateCtrl) {
      annotateCtrl.applySnapshot(snap);
    }
  },
  onPresenterStateChange(state) {
    if (state && state.client_ip) {
      lastKnownClientIp = state.client_ip;
    }
    if (state && state.client_name) {
      lastKnownClientName = state.client_name;
    }
    currentPresentationPhase =
      (state && state.presentation_phase) || (state && state.is_presenting ? "presenting" : "idle");
    syncBlankAvailability();
    syncHostStudioState(state);
    if (state && state.clipboard_enabled !== undefined) {
      syncClipboardUi(Boolean(state.clipboard_enabled), Boolean(state.is_admin), Boolean(state.pointer_mode));
    }
    const role =
      (state && state.client_role) || (lastRenderedConfig && lastRenderedConfig.client_role) || "";
    const isAdminNow = Boolean(
      (state && state.is_admin !== undefined ? state.is_admin : false) ||
        (lastRenderedConfig && (lastRenderedConfig.is_admin || lastRenderedConfig.is_host_client)) ||
        role === "admin" ||
        role === "host"
    );
    if (state && typeof state.can_paint === "boolean") {
      syncDrawButtonVisibility(Boolean(role !== "viewer" && (isAdminNow || state.can_paint)));
    } else if (
      state &&
      (state.client_paint_enabled !== undefined || state.client_paint_blocked !== undefined)
    ) {
      const paintEnabled =
        state.client_paint_enabled !== undefined
          ? Boolean(state.client_paint_enabled)
          : Boolean(lastRenderedConfig && lastRenderedConfig.can_paint !== false);
      const paintBlocked = Boolean(state.client_paint_blocked);
      const canPaintNow = Boolean(role !== "viewer" && (isAdminNow || (paintEnabled && !paintBlocked)));
      syncDrawButtonVisibility(canPaintNow);
    } else {
      syncDrawButtonVisibility();
    }
    const laserWarnEl = document.getElementById("laser-overlay-warn");
    if (laserWarnEl && state && state.overlay_status) {
      const ov = state.overlay_status;
      const showWarn = Boolean(!ov.enabled || !ov.available || ov.failed);
      laserWarnEl.hidden = !showWarn;
      if (showWarn) {
        laserWarnEl.textContent = !ov.enabled
          ? "Host screen overlay is disabled in settings."
          : ov.fallback_reason || "Host screen overlay unavailable — laser dot cannot be drawn on host.";
      }
    }
    if (state && typeof state.media_playing === "boolean") {
      setMediaPlayingState(state.media_playing);
    }
    syncSettingsIdentity(state);
    if (annotateCtrl) {
      annotateCtrl.syncFromPresenterState(state);
    }
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.syncFromPresenterState(state);
    }
    if (stageUiCtrl) {
      stageUiCtrl.syncFromState(state);
    }
    if (state && state.remote_audio) {
      syncSettingsMediaAudioBtn(state.remote_audio);
    }
    if (activeMediaDeck) {
      activeMediaDeck.syncAudioStream();
    }
    const curSlideNum = Number((state && state.current_slide) || 0);
    const matchedSlideObj =
      state && Array.isArray(state.slides)
        ? state.slides.find((s) => s && Number(s.number) === curSlideNum)
        : null;
    const resolvedSlideTitle =
      (state && (state.current_slide_title || state.slide_title)) ||
      (matchedSlideObj && matchedSlideObj.title) ||
      "";
    const qaSummary = state && state.qa_summary && typeof state.qa_summary === "object" ? state.qa_summary : null;
    const qaBadgeCount = qaSummary
      ? Number(qaSummary.pending_count) > 0
        ? Number(qaSummary.pending_count)
        : Number(qaSummary.open_count) || 0
      : undefined;
    tabMetaCtrl.update({
      isAdminRoute: currentRouteIsAdmin,
      deckName: (state && state.deck_name) || "",
      slideTitle: resolvedSlideTitle,
      currentSlide: curSlideNum,
      totalSlides: Number((state && state.total_slides) || 0),
      isPresenting: Boolean(state && state.is_presenting),
      ...(qaBadgeCount !== undefined ? { qaCount: qaBadgeCount } : {}),
      handoffPending: Boolean(
        state &&
          state.stage_handoff &&
          Array.isArray(state.stage_handoff.queue) &&
          state.stage_handoff.queue.length > 0
      ),
    });
  },
  onRehearsalUpdate(snap) {
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.applyRehearsalState(snap);
    }
  },
  onQaUpdate(snap) {
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.applyQaState(snap);
    }
    if (snap && typeof snap === "object") {
      const pending =
        typeof snap.pending_count === "number"
          ? snap.pending_count
          : Array.isArray(snap.pending)
            ? snap.pending.length
            : 0;
      const openQ =
        typeof snap.open_count === "number"
          ? snap.open_count
          : Array.isArray(snap.items)
            ? snap.items.filter((q) => q && !q.answered).length
            : Array.isArray(snap.questions)
              ? snap.questions.filter((q) => q && !q.answered).length
              : 0;
      tabMetaCtrl.update({ qaCount: pending > 0 ? pending : openQ });
    }
  },
  onReactionsUpdate(snap) {
    if (stageUiCtrl) {
      stageUiCtrl.renderReactions(snap);
    }
  },
  onMediaAudioUpdate(data) {
    if (activeMediaDeck) {
      activeMediaDeck.applyStatus(data);
    }
  },
  onTokenRotated(data) {
    if (!data || !data.new_base_path) return;
    const grace = Number(data.grace_seconds);
    const msg =
      Number.isFinite(grace) && grace > 0
        ? `Session link rotated (${grace}s grace) — switching…`
        : "Session link rotated — switching…";
    showToast(msg);
    const suffix = currentRouteIsAdmin ? "/admin" : "/";
    setTimeout(() => {
      window.location.replace(`${data.new_base_path}${suffix}`);
    }, 600);
  },
  onServerStatus(data) {
    handleServerStatusEvent(data);
  },
  onRequestKeyframe() {
    return sendWs({ t: "kf" });
  },
  onSseError() {
    probeConnectionDiagnosis();
  },
});

let lastRenderedConfig = null;
let annotateCtrl = null;
let qaRehearsalCtrl = null;
let stageUiCtrl = null;

function isHostStudioActive(config = lastRenderedConfig) {
  return Boolean(
    !currentRouteIsAdmin &&
      config &&
      config.is_host_client &&
      !hostDebugRemote &&
      (!stageUiCtrl || stageUiCtrl.getActiveView() === "presenter")
  );
}

function wantsControlSocket() {
  if (isHostStudioActive()) {
    return false;
  }
  return Boolean(
    (pointerCtrl && pointerCtrl.isEnabled()) || (annotateCtrl && annotateCtrl.isOpen())
  );
}

function syncPointerSocket() {
  if (wantsControlSocket()) {
    wsRetryMs = 800;
    connectControlSocket();
  } else {
    disconnectControlSocket();
  }
}

annotateCtrl = createAnnotateController({
  basePath,
  sendWs,
  isWsOpen,
  postJson: postControlJson,
  openModal,
  closeModal,
  haptic,
  onTriggerAction: triggerAction,
  isAdmin: () =>
    Boolean(lastRenderedConfig && (lastRenderedConfig.is_admin || lastRenderedConfig.is_host_client)),
  getSelfIp: () => lastKnownClientIp,
  getSelfName: () => lastKnownClientName,
  showToast,
  onEnsureWs() {
    wsRetryMs = 800;
    connectControlSocket();
  },
});

qaRehearsalCtrl = createQaRehearsalController({
  basePath,
  isAdminRoute: getIsAdminRoute,
  openModal,
  closeModal,
  showToast,
  haptic,
});

stageUiCtrl = createStageUiController({
  basePath,
  isAdminRoute: getIsAdminRoute,
  isWsOpen,
  hasEventSource: () => presenterCtrl.hasEventSource(),
  showToast,
  haptic,
  openSettings: (triggerEl) => {
    if (settingsModalEl) {
      openModal(settingsModalEl, triggerEl || settingsBtnEl);
    }
  },
  openQaInline: () => {
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.openQaInline();
    }
  },
  onNetworkStats: (stats) => {
    if (presenterCtrl && typeof presenterCtrl.updateDebugNetworkStats === "function") {
      presenterCtrl.updateDebugNetworkStats(stats);
    }
  },
  getMyClientIp: () => lastKnownClientIp,
  getIsAdmin: () => Boolean(adminCtrl && adminCtrl.isAdmin()),
  getRehearsalLive: () =>
    qaRehearsalCtrl
      ? {
          state: qaRehearsalCtrl.getRehearsalState(),
          elapsed: qaRehearsalCtrl.liveRehearsalElapsed(),
        }
      : null,
});
stageUiCtrl.onAudioStateChange(() => {
  if (activeMediaDeck) {
    activeMediaDeck.syncAudioStream();
  }
});

let lastSentWsTier = "";
let wsViewportZoom = 1.0;
let wsViewportDebounce = null;

function sendWsViewport({ force = false } = {}) {
  if (!isWsOpen()) {
    return;
  }
  const previewCardNode = document.getElementById("preview-card");
  const w =
    previewCardNode && previewCardNode.clientWidth > 0
      ? previewCardNode.clientWidth
      : window.innerWidth || 0;
  const h =
    previewCardNode && previewCardNode.clientHeight > 0
      ? previewCardNode.clientHeight
      : window.innerHeight || 0;
  const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
  const zoom = Math.min(5, Math.max(1, wsViewportZoom || 1));
  const tier =
    presenterCtrl && typeof presenterCtrl.getPreviewTier === "function"
      ? presenterCtrl.getPreviewTier()
      : zoom > 1.35
        ? "high"
        : Math.max(w, h) * dpr <= 760
          ? "low"
          : Math.max(w, h) * dpr <= 1360
            ? "med"
            : "high";
  if (!force && tier === lastSentWsTier) {
    return;
  }
  lastSentWsTier = tier;
  sendWs({
    t: "vp",
    w: Math.round(w),
    h: Math.round(h),
    dpr: Number(dpr.toFixed(2)),
    zoom: Number(zoom.toFixed(2)),
    tier,
  });
}

function scheduleWsViewportSync(delayMs = 220) {
  clearTimeout(wsViewportDebounce);
  wsViewportDebounce = setTimeout(() => {
    wsViewportDebounce = null;
    sendWsViewport();
  }, delayMs);
}

window.addEventListener("resize", () => {
  scheduleWsViewportSync(250);
});

const pointerCtrl = createPointerController({
  sendWs,
  isWsOpen,
  postJson: postControlJson,
  postFastMouse,
  postFastLaser,
  setStatus,
  haptic,
  openModal,
  closeModal,
  onLaserOpen() {
    connectControlSocket();
  },
  onTouchEnsureWs() {
    if (!isWsOpen() && Date.now() - lastWsAttemptAt > 1200) {
      wsRetryMs = 800;
      connectControlSocket();
    }
  },
  onViewportZoomChange(scale) {
    wsViewportZoom = Number(scale) || 1.0;
    if (presenterCtrl && typeof presenterCtrl.setInspectZoomScale === "function") {
      presenterCtrl.setInspectZoomScale(wsViewportZoom);
    }
    scheduleWsViewportSync(200);
  },
  isTouchDevice: isMobileTouchDevice,
});

const fullscreenCtrl = createFullscreenController({
  haptic,
});

const syncSegmentedIndicators = initSegmentedIndicators();

function syncClipboardUi(enabled, isAdmin, isRemote) {
  const canUse = Boolean(enabled && isAdmin);
  if (settingsClipboardGroup) {
    settingsClipboardGroup.hidden = !canUse;
  }
  if (remoteClipboardBtn) {
    remoteClipboardBtn.hidden = !(canUse && isRemote && !(lastRenderedConfig && lastRenderedConfig.is_host_client));
  }
  syncPreviewSurfaceBar();
}

async function pullHostClipboard({ copyToLocal = false } = {}) {
  try {
    const resp = await fetch(`${basePath}/api/clipboard`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showToast(data.error || `HTTP ${resp.status}`);
      return null;
    }
    const text = String(data.text || "");
    if (clipboardHostTextEl) {
      clipboardHostTextEl.value = text;
    }
    if (settingsClipboardInput) {
      settingsClipboardInput.value = text;
    }
    if (copyToLocal && text) {
      const copied = await copyTextWithFallback(text);
      showToast(copied ? "Copied host clipboard to this device" : "Pulled host clipboard — select text to copy");
    } else {
      showToast(text ? "Pulled host clipboard" : "Host clipboard is empty");
    }
    return text;
  } catch (_) {
    showToast("Clipboard pull failed");
    return null;
  }
}

async function pushHostClipboard(text, { paste = false } = {}) {
  if (!text) {
    showToast("Enter or paste text to send to host");
    return false;
  }
  const res = await postControlJson("/api/clipboard", { text, paste });
  if (res) {
    showToast(paste ? "Copied & pasted on host (Ctrl+V)" : "Copied to host clipboard");
    if (clipboardHostTextEl) {
      clipboardHostTextEl.value = text;
    }
    return true;
  }
  return false;
}

if (remoteClipboardBtn && clipboardModalEl) {
  remoteClipboardBtn.addEventListener("click", () => {
    haptic();
    openModal(clipboardModalEl, remoteClipboardBtn);
    pullHostClipboard({ copyToLocal: false });
  });
}

if (clipboardPullBtn) {
  clipboardPullBtn.addEventListener("click", () => {
    haptic();
    pullHostClipboard({ copyToLocal: false });
  });
}

if (clipboardCopyLocalBtn && clipboardHostTextEl) {
  clipboardCopyLocalBtn.addEventListener("click", async () => {
    haptic();
    const txt = clipboardHostTextEl.value;
    if (!txt) {
      showToast("Host clipboard text is empty — tap Pull first");
      return;
    }
    const ok = await copyTextWithFallback(txt);
    showToast(ok ? "Copied to device clipboard" : "Select the text box to copy manually");
  });
}

if (clipboardPasteLocalBtn && clipboardSendTextEl) {
  clipboardPasteLocalBtn.addEventListener("click", async () => {
    haptic();
    if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
      try {
        const txt = await navigator.clipboard.readText();
        if (txt) {
          clipboardSendTextEl.value = txt;
          showToast("Read from device clipboard");
          return;
        }
      } catch (_) {}
    }
    clipboardSendTextEl.focus();
    showToast("Paste directly into the box (browser blocks auto-read over plain HTTP)");
  });
}

if (clipboardSendBtn && clipboardSendTextEl) {
  clipboardSendBtn.addEventListener("click", async () => {
    haptic();
    if (await pushHostClipboard(clipboardSendTextEl.value, { paste: false })) {
      clipboardSendTextEl.value = "";
    }
  });
}

if (clipboardSendPasteBtn && clipboardSendTextEl) {
  clipboardSendPasteBtn.addEventListener("click", async () => {
    haptic();
    if (await pushHostClipboard(clipboardSendTextEl.value, { paste: true })) {
      clipboardSendTextEl.value = "";
    }
  });
}

if (settingsClipboardSend && settingsClipboardInput) {
  settingsClipboardSend.addEventListener("click", async () => {
    if (await pushHostClipboard(settingsClipboardInput.value, { paste: false })) {
      settingsClipboardInput.value = "";
    }
  });
}

if (settingsClipboardPull) {
  settingsClipboardPull.addEventListener("click", () => {
    pullHostClipboard({ copyToLocal: true });
  });
}

if (settingsBtnEl && settingsModalEl) {
  settingsBtnEl.addEventListener("click", () => {
    haptic();
    if (lastRenderedConfig) {
      syncSettingsIdentity(lastRenderedConfig);
      syncSettingsVisibility(lastRenderedConfig);
    }
    if (annotateCtrl && typeof annotateCtrl.syncSettingsUi === "function") {
      annotateCtrl.syncSettingsUi();
    }
    if (pointerCtrl && typeof pointerCtrl.syncSettingsUi === "function") {
      pointerCtrl.syncSettingsUi();
    }
    openModal(settingsModalEl, settingsBtnEl);
  });
}

if (offlineRetryBtn) {
  offlineRetryBtn.addEventListener("click", () => {
    haptic();
    reconnectAfterNetworkOrResume();
  });
}
window.addEventListener("offline", () => {
  setStatus("error");
});

// Reveal autohide scrollbars smoothly while actively scrolling any container, then fade out
if (typeof document !== "undefined") {
  const scrollTimers = new WeakMap();
  document.addEventListener(
    "scroll",
    (ev) => {
      const target = ev && ev.target === document ? document.documentElement : ev && ev.target;
      if (!target || !target.classList) {
        return;
      }
      target.classList.add("is-scrolling");
      const prev = scrollTimers.get(target);
      if (prev) {
        clearTimeout(prev);
      }
      const tid = setTimeout(() => {
        target.classList.remove("is-scrolling");
        scrollTimers.delete(target);
      }, 900);
      scrollTimers.set(target, tid);
    },
    { capture: true, passive: true }
  );
}

[
  { id: "rehearsal-modal", scroll: ".rehearsal-scroll" },
  { id: "qa-modal", scroll: ".qa-list", ignore: "textarea, input" },
  { id: "settings-modal", scroll: ".settings-scroll", ignore: "input, select, button" },
  { id: "invite-modal", scroll: ".invite-scroll" },
  { id: "report-export-modal", scroll: null },
  { id: "deck-info-modal", scroll: ".deck-info-body" },
  { id: "clipboard-modal", scroll: null, ignore: "textarea, input" },
  { id: "confirm-modal", scroll: null },
  { id: "transfer-modal", scroll: null, ignore: "input" },
].forEach(({ id, scroll, ignore }) => {
  const modalNode = document.getElementById(id);
  if (modalNode) {
    attachSheetSwipeToClose(modalNode, {
      direction: "down",
      scrollSelector: scroll,
      ignoreSelector: ignore,
      onClose: closeModal,
    });
  }
});

adminCtrl = createAdminController({
  basePath,
  isAdminRoute: getIsAdminRoute,
  openModal,
  closeModal,
  showToast,
  titleEl,
  controlsEl,
  onServerStatus: handleServerStatusEvent,
  hideRemoteUi() {
    if (hostStudioPanelEl) {
      hostStudioPanelEl.hidden = true;
    }
    presenterCtrl.hideAll();
    pointerCtrl.hideAll();
    if (annotateCtrl) {
      annotateCtrl.close();
    }
    if (qaRehearsalCtrl) {
      qaRehearsalCtrl.hideAll();
    }
    if (stageUiCtrl) {
      stageUiCtrl.hideForAdmin();
    }
  },
  onAdminAuthChange(isAdmin) {
    if (isAdmin) {
      if (!presenterCtrl.hasEventSource()) {
        presenterCtrl.connectEvents();
      }
    } else if (currentRouteIsAdmin) {
      presenterCtrl.disconnectEvents();
    }
  },
  onAdminAccepted() {
    if (lastRenderedConfig) {
      lastRenderedConfig.is_admin = true;
      lastRenderedConfig.client_role = "admin";
    }
    if (qaRehearsalCtrl && typeof qaRehearsalCtrl.setAdminStatus === "function") {
      qaRehearsalCtrl.setAdminStatus(true);
    }
    if (annotateCtrl && typeof annotateCtrl.syncSettingsUi === "function") {
      annotateCtrl.syncSettingsUi();
    }
    reloadRemoteConfig().catch(() => {});
  },
});

function connectControlSocket() {
  if (!wantsControlSocket() || typeof WebSocket !== "function") {
    return;
  }
  if (controlWs && (controlWs.readyState === WebSocket.OPEN || controlWs.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(wsReconnectTimer);
  lastWsAttemptAt = Date.now();
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}${basePath}/ws`);
  ws.binaryType = "arraybuffer";
  controlWs = ws;

  ws.onopen = () => {
    if (controlWs !== ws) {
      return;
    }
    wsOpenedOnce = true;
    wsRetryMs = 800;
    lastSentWsTier = "";
    sendWsViewport({ force: true });
    let lastWsRttMs = null;
    let lastPongAt = Date.now();
    let pingSentAt = 0;
    clearInterval(wsPingTimer);
    pingSentAt = Date.now();
    sendWs({ t: "ping", ts: pingSentAt });
    const pingIntervalMs = pointerCtrl && pointerCtrl.isEnabled() ? 3000 : 12000;
    wsPingTimer = setInterval(() => {
      if (controlWs !== ws || ws.readyState !== WebSocket.OPEN) {
        return;
      }
      const nowMs = Date.now();
      // Recover automatically from half-open Wi-Fi sockets where pings stop receiving pongs
      if (
        document.visibilityState === "visible" &&
        pingSentAt > lastPongAt &&
        nowMs - pingSentAt >= 4500
      ) {
        try {
          ws.close();
        } catch (_) {}
        return;
      }
      pingSentAt = nowMs;
      sendWs({ t: "ping", ts: nowMs, ...(lastWsRttMs !== null ? { rtt_ms: lastWsRttMs } : {}) });
    }, pingIntervalMs);
    ws._setLastRtt = (v) => {
      lastWsRttMs = v;
      lastPongAt = Date.now();
    };
    if (stageUiCtrl) {
      stageUiCtrl.updateNetworkIndicator({ transport: "ws" });
    }
    setStatus("connected");
  };
  ws.onerror = () => {
    if (controlWs !== ws) {
      return;
    }
    try {
      ws.close();
    } catch (_) {}
  };
  ws.onmessage = (evt) => {
    if (controlWs !== ws) {
      return;
    }
    if (evt.data instanceof ArrayBuffer) {
      presenterCtrl.handleBinaryPreview(evt.data);
      return;
    }
    try {
      const msg = JSON.parse(evt.data);
      if (msg && msg.t === "pong" && typeof msg.ts === "number") {
        if (typeof msg.protocol_version === "number") {
          handleProtocolVersion(msg.protocol_version);
        }
        const rtt = Math.max(0, Date.now() - msg.ts);
        if (typeof ws._setLastRtt === "function") {
          ws._setLastRtt(rtt);
        }
        if (stageUiCtrl) {
          stageUiCtrl.updateNetworkIndicator({ rttMs: rtt, transport: "ws" });
        }
        return;
      }
      if (msg && msg.t === "err" && msg.error) {
        if (msg.error.toLowerCase().includes("muted")) {
          setMutedState(true);
        }
        showToast(msg.error);
      }
    } catch (_) {}
  };
  ws.onclose = () => {
    if (controlWs !== ws) {
      return;
    }
    clearInterval(wsPingTimer);
    wsPingTimer = null;
    controlWs = null;
    if (!wsOpenedOnce && !wsFallbackNoticeShown && wantsControlSocket()) {
      wsFallbackNoticeShown = true;
      showToast("Switched to SSE/HTTP fallback (WebSocket upgrade unavailable)");
      fetch(`${basePath}/api/telemetry`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ transport: presenterCtrl.hasEventSource() ? "sse" : "poll", fallback: true }),
      }).catch(() => {});
    }
    if (stageUiCtrl) {
      stageUiCtrl.updateNetworkIndicator({
        transport: presenterCtrl.hasEventSource() ? "sse" : "poll",
      });
    }
    if (wantsControlSocket() && document.visibilityState === "visible") {
      wsReconnectTimer = setTimeout(connectControlSocket, wsRetryMs);
      wsRetryMs = Math.min(wsRetryMs * 2, 5000);
    }
  };
}

async function triggerAction(actionId, buttonEl) {
  if (actionId === "blank" && currentPresentationPhase === "deck_open") {
    showToast("Black screen (B) only works in fullscreen slideshow mode (press F5 first)");
    return false;
  }
  haptic();
  if (buttonEl) {
    buttonEl.classList.add("active-press");
    setTimeout(() => buttonEl.classList.remove("active-press"), 120);
  }
  const data = await postControlJson(`/api/trigger/${encodeURIComponent(actionId)}`);
  if (!data) {
    return false;
  }
  if (data.suppressed) {
    if (data.reason) {
      showToast(data.reason);
    }
    return false;
  }
  if (typeof data.is_blacked === "boolean") {
    setBlackScreenState(data.is_blacked);
  } else if (actionId === "blank") {
    setBlackScreenState(!isBlackScreen);
  } else if (actionId === "exit") {
    setBlackScreenState(false);
  }
  if (typeof data.media_playing === "boolean") {
    setMediaPlayingState(data.media_playing);
  } else if (actionId === "play_pause") {
    setMediaPlayingState(!isMediaPlaying);
  }
  if (presenterCtrl.isHudEnabled() && !presenterCtrl.hasEventSource()) {
    presenterCtrl.fetchState();
  }
  return true;
}

function makeLaserToggleButton() {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "laser-open-btn";
  btn.className = "btn btn-compact btn-laser";

  const iconSpan = document.createElement("span");
  iconSpan.className = "btn-icon";
  iconSpan.setAttribute("aria-hidden", "true");
  appendActionIcon(iconSpan, "laser");
  btn.appendChild(iconSpan);

  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  labelSpan.setAttribute("data-i18n", "laser");
  labelSpan.textContent = t("laser", "Laser");
  btn.appendChild(labelSpan);

  btn.addEventListener("click", () => {
    if (Date.now() - lastSwipeAt < 350) {
      return;
    }
    haptic();
    pointerCtrl.openLaserModal(btn);
  });
  return btn;
}

function makeAnnotateToggleButton() {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "annotate-open-btn";
  btn.className = "btn btn-compact btn-annotate";

  const iconSpan = document.createElement("span");
  iconSpan.className = "btn-icon";
  iconSpan.setAttribute("aria-hidden", "true");
  appendActionIcon(iconSpan, "draw");
  btn.appendChild(iconSpan);

  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  labelSpan.setAttribute("data-i18n", "draw");
  labelSpan.textContent = t("draw", "Draw");
  btn.appendChild(labelSpan);

  btn.addEventListener("click", () => {
    if (Date.now() - lastSwipeAt < 350) {
      return;
    }
    haptic();
    if (annotateCtrl) {
      annotateCtrl.open(btn, presenterCtrl.getLatestState());
    }
  });
  return btn;
}

const VECTOR_ACTION_ICONS = {
  vol_down: ["M11 5L6 9H3v6h3l5 4V5z", "M15.5 8.5a5 5 0 0 1 0 7"],
  vol_up: [
    "M11 5L6 9H3v6h3l5 4V5z",
    "M15.5 8.5a5 5 0 0 1 0 7",
    "M18.5 5.5a9 9 0 0 1 0 13",
  ],
  mute: ["M11 5L6 9H3v6h3l5 4V5z", "M22 9l-6 6", "M16 9l6 6"],
  prev: ["M15 18l-6-6 6-6"],
  next: ["M9 18l6-6-6-6"],
  left: ["M15 18l-6-6 6-6"],
  right: ["M9 18l6-6-6-6"],
  up: ["M18 15l-6-6-6 6"],
  down: ["M6 9l6 6 6-6"],
  track_prev: ["M19 18l-7-6 7-6v12z", "M6 6v12"],
  track_next: ["M5 18l7-6-7-6v12z", "M18 6v12"],
  play: ["M8 5.5a1.5 1.5 0 0 1 2.28-1.28l9.5 6.5a1.5 1.5 0 0 1 0 2.56l-9.5 6.5A1.5 1.5 0 0 1 8 18.5v-13z"],
  pause: [
    "M7.5 5h2a1.5 1.5 0 0 1 1.5 1.5v11a1.5 1.5 0 0 1-1.5 1.5h-2A1.5 1.5 0 0 1 6 17.5v-11A1.5 1.5 0 0 1 7.5 5z",
    "M14.5 5h2A1.5 1.5 0 0 1 18 6.5v11a1.5 1.5 0 0 1-1.5 1.5h-2a1.5 1.5 0 0 1-1.5-1.5v-11A1.5 1.5 0 0 1 14.5 5z",
  ],
  blank: ["M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z", "M8 12h8"],
  sun: [
    "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
    "M12 2v2",
    "M12 20v2",
    "M4.93 4.93l1.41 1.41",
    "M17.66 17.66l1.41 1.41",
    "M2 12h2",
    "M20 12h2",
    "M6.34 17.66l-1.41 1.41",
    "M19.07 4.93l-1.41 1.41",
  ],
  exit: ["M18 6L6 18", "M6 6l12 12"],
  enter: ["M9 10l-5 5 5 5", "M20 5v7a3 3 0 0 1-3 3H4"],
  space: ["M4 13v2.5A1.5 1.5 0 0 0 5.5 17h13a1.5 1.5 0 0 0 1.5-1.5V13"],
  laser: ["M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z", "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"],
  draw: ["M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z"],
};

const UNICODE_ICON_ALIAS = {
  "◀": "prev",
  "▶": "next",
  "▲": "up",
  "▼": "down",
  "■": "blank",
  "✕": "exit",
  "⏮": "track_prev",
  "⏭": "track_next",
  "⏯": "play",
  "↵": "enter",
  "␣": "space",
  "◉": "laser",
  "✎": "draw",
};

let isMediaPlaying = false;
let playPauseBtnEl = null;

function appendPlayPauseMorphIcon(iconSpan) {
  if (typeof document.createElementNS !== "function") {
    iconSpan.textContent = isMediaPlaying ? "⏸" : "▶";
    return;
  }
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("class", "play-pause-morph-svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.1");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");

  const playGroup = document.createElementNS(svgNS, "g");
  playGroup.setAttribute("class", "pp-icon-play");
  for (const d of VECTOR_ACTION_ICONS.play) {
    const p = document.createElementNS(svgNS, "path");
    p.setAttribute("d", d);
    playGroup.appendChild(p);
  }
  const pauseGroup = document.createElementNS(svgNS, "g");
  pauseGroup.setAttribute("class", "pp-icon-pause");
  for (const d of VECTOR_ACTION_ICONS.pause) {
    const p = document.createElementNS(svgNS, "path");
    p.setAttribute("d", d);
    pauseGroup.appendChild(p);
  }
  svg.appendChild(playGroup);
  svg.appendChild(pauseGroup);
  iconSpan.appendChild(svg);
}

function syncPlayPauseButtonEl(btn) {
  if (!btn) return;
  btn.setAttribute("aria-pressed", String(isMediaPlaying));
  btn.classList.toggle("is-playing", isMediaPlaying);
  btn.classList.toggle("is-stopped", !isMediaPlaying);
  const labelSpan = btn.querySelector(".btn-label");
  if (labelSpan) {
    labelSpan.textContent = isMediaPlaying ? t("pause", "Pause") : t("play", "Play");
  }
  const iconSpan = btn.querySelector(".btn-icon");
  if (iconSpan && !iconSpan.querySelector(".play-pause-morph-svg")) {
    iconSpan.replaceChildren();
    appendPlayPauseMorphIcon(iconSpan);
  }
}

function setMediaPlayingState(playing) {
  isMediaPlaying = Boolean(playing);
  const buttons =
    typeof document.querySelectorAll === "function"
      ? document.querySelectorAll('[data-action-id="play_pause"]')
      : [];
  if (buttons.length > 0) {
    buttons.forEach((btn) => syncPlayPauseButtonEl(btn));
  } else if (playPauseBtnEl) {
    syncPlayPauseButtonEl(playPauseBtnEl);
  }
}

function appendActionIcon(iconSpan, iconKey) {
  const mappedKey = UNICODE_ICON_ALIAS[iconKey] || iconKey;
  const paths = VECTOR_ACTION_ICONS[mappedKey];
  if (paths && typeof document.createElementNS === "function") {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    paths.forEach((d) => {
      const p = document.createElementNS(svgNS, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    });
    iconSpan.appendChild(svg);
    return;
  }
  iconSpan.textContent = iconKey;
}

function makeButton(action) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `btn btn-${action.size || "normal"}`;
  if (action.id === "play_pause") {
    btn.classList.add("btn-play-pause");
  } else {
    btn.style.backgroundColor = action.color || "#263238";
  }
  btn.dataset.actionId = action.id;

  if (action.id === "blank") {
    btn.classList.add("btn-black");
    blankBaseColor = action.color || "#424242";
    blankBtnEl = btn;
    btn.setAttribute("aria-pressed", "false");
    syncBlankAvailability();
  }

  if (action.icon || action.id === "play_pause") {
    const iconSpan = document.createElement("span");
    iconSpan.className = "btn-icon";
    iconSpan.setAttribute("aria-hidden", "true");
    if (action.id === "play_pause") {
      appendPlayPauseMorphIcon(iconSpan);
    } else {
      appendActionIcon(iconSpan, action.icon || action.id);
    }
    btn.appendChild(iconSpan);
  }
  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  const i18nActionMap = { prev: "prev", next: "next", blank: "black_screen" };
  const i18nKey = i18nActionMap[action.id];
  if (action.id === "play_pause") {
    playPauseBtnEl = btn;
    btn.appendChild(labelSpan);
    syncPlayPauseButtonEl(btn);
  } else if (i18nKey) {
    labelSpan.setAttribute("data-i18n", i18nKey);
    labelSpan.textContent = t(i18nKey, action.label);
    btn.appendChild(labelSpan);
  } else {
    labelSpan.textContent = action.label;
    btn.appendChild(labelSpan);
  }

  btn.addEventListener("click", () => {
    if (Date.now() - lastSwipeAt < 350) {
      return;
    }
    triggerAction(action.id, btn);
  });
  return btn;
}

function isMobileTouchDevice() {
  if (window.matchMedia && window.matchMedia("(pointer: coarse)").matches) {
    return true;
  }
  const ua = navigator.userAgent || "";
  const isIpadOs = navigator.platform === "MacIntel" && (navigator.maxTouchPoints || 0) > 1;
  return (isIpadOs || /Android|iPhone|iPad|iPod|Mobile/i.test(ua)) && (navigator.maxTouchPoints || 0) > 0;
}

const coarsePointerMq =
  typeof window.matchMedia === "function" ? window.matchMedia("(pointer: coarse)") : null;
if (coarsePointerMq) {
  const onCoarsePointerChange = () => {
    if (currentRouteIsAdmin || !lastRenderedConfig) {
      return;
    }
    renderControls(lastRenderedConfig);
    syncPointerSocket();
    if (presenterCtrl.isHudEnabled() || presenterCtrl.isPointerMode()) {
      presenterCtrl.fetchState();
    }
  };
  if (typeof coarsePointerMq.addEventListener === "function") {
    coarsePointerMq.addEventListener("change", onCoarsePointerChange);
  } else if (typeof coarsePointerMq.addListener === "function") {
    coarsePointerMq.addListener(onCoarsePointerChange);
  }
}

function formatClientRoleLabel(role) {
  switch (String(role || "").toLowerCase()) {
    case "host":
      return t("role_host", "Host");
    case "admin":
      return t("role_admin", "Admin");
    case "moderator":
      return t("role_moderator", "Moderator");
    case "viewer":
      return t("role_viewer", "Viewer");
    case "presenter":
      return t("role_presenter", "Presenter");
    default:
      return role || "—";
  }
}

function syncSettingsIdentity(src) {
  if (!src) {
    return;
  }
  const nameEl = document.getElementById("settings-client-name");
  const roleEl = document.getElementById("settings-client-role");
  const roomEl = document.getElementById("settings-room-mode");
  if (nameEl && src.client_name) {
    nameEl.textContent = src.client_name;
  }
  if (roleEl && (src.client_role || src.is_admin !== undefined)) {
    const role = src.client_role || (src.is_admin ? "admin" : "presenter");
    roleEl.textContent = formatClientRoleLabel(role);
  }
  if (roomEl && (src.single_client_mode !== undefined || src.lock_ip !== undefined)) {
    const single = Boolean(
      src.single_client_mode !== undefined ? src.single_client_mode : src.lock_ip
    );
    roomEl.textContent = single
      ? t("single_client", "Single-Client")
      : t("multi_client", "Multi-Client");
  }
}

function syncSettingsVisibility(config) {
  if (!config) {
    return;
  }
  const isRemote = Boolean(config.pointer_mode);
  const isPres = Boolean(config.presentation_hud && !isRemote);
  const isViewer = (config.client_role || "") === "viewer";
  const isAdmin = Boolean(config.is_admin);
  const canPaint = Boolean(!isViewer && (isAdmin || config.can_paint !== false));
  const showLaserSpeed = Boolean(isRemote || (isPres && isMobileTouchDevice() && !isViewer));

  const setHidden = (id, hide) => {
    const el = document.getElementById(id);
    if (el) {
      el.hidden = Boolean(hide);
    }
  };

  // Remote & Touchpad rows — strictly scoped to current mode
  const showPreviewToggle = Boolean(config.enable_preview && (isRemote || isPres));
  setHidden("settings-preview-row", !showPreviewToggle);
  setHidden("settings-debug-hud-row", !isRemote);
  setHidden("settings-combined-row", !isRemote);
  setHidden("settings-pointer-mode-row", !isRemote);
  setHidden("settings-pointer-speed-row", !showLaserSpeed);
  setHidden("settings-mouse-btns-row", !isRemote);
  setHidden("settings-remote-media-row", !isRemote);
  setHidden("settings-scroll-dir-row", !isRemote);
  setHidden("settings-snail-row", !isRemote);
  setHidden("settings-palm-row", !isRemote);
  setHidden("settings-remote-group", !(isRemote || showPreviewToggle || showLaserSpeed));

  // Presentation Notes & Stylus rows
  const showNotesFont = Boolean(isPres && !isViewer);
  const showStylus = Boolean(isPres && canPaint);
  setHidden("settings-notes-font-row", !showNotesFont);
  setHidden("settings-stylus-pressure-row", !showStylus);
  setHidden("settings-notes-group", !(showNotesFont || showStylus));

  // Stage Handoff only in Presentation mode when enabled & not viewer
  const showHandoff = Boolean(isPres && config.stage_handoff_enabled && !isViewer);
  setHidden("settings-handoff-group", !showHandoff);

  // Media & Navigation mode-scoped settings
  const modeName = String(config.mode || "").toLowerCase();
  const isMediaMode = modeName === "media" && !isViewer;
  setHidden("settings-media-group", !isMediaMode);
  setHidden("settings-media-audio-row", !(isMediaMode && Boolean(config.is_admin)));
  if (config.remote_audio) {
    syncSettingsMediaAudioBtn(config.remote_audio);
  }
  setHidden("settings-nav-group", !(modeName === "navigation" && !isViewer));
}

function syncSettingsMediaAudioBtn(audioInfo) {
  if (audioInfo && typeof audioInfo === "object") {
    latestRemoteAudioState = {
      enabled: Boolean(audioInfo.enabled),
      available: Boolean(audioInfo.available),
    };
  }
  if (!settingsMediaAudioBtn) return;
  const avail = Boolean(latestRemoteAudioState.available);
  const enabled = Boolean(latestRemoteAudioState.enabled);
  settingsMediaAudioBtn.disabled = !avail;
  settingsMediaAudioBtn.setAttribute("aria-pressed", String(enabled));
  settingsMediaAudioBtn.classList.toggle("primary", enabled && avail);
  settingsMediaAudioBtn.textContent = !avail
    ? t("disabled", "Unavailable")
    : enabled
      ? t("on", "On")
      : t("off", "Off");
}

if (settingsMediaAudioBtn) {
  settingsMediaAudioBtn.addEventListener("click", async () => {
    if (settingsMediaAudioBtn.disabled) return;
    haptic();
    const next = !latestRemoteAudioState.enabled;
    settingsMediaAudioBtn.disabled = true;
    try {
      const resp = await fetch(`${basePath}/api/admin/audio/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
      } else {
        const info = data.remote_audio || { enabled: next, available: true };
        syncSettingsMediaAudioBtn(info);
        if (lastRenderedConfig) {
          lastRenderedConfig.remote_audio = info;
        }
        if (stageUiCtrl) {
          stageUiCtrl.syncFromState({ remote_audio: info });
        }
        if (activeMediaDeck) {
          activeMediaDeck.syncAudioStream();
        }
        showToast(
          info.enabled
            ? t("host_audio_enabled_toast", "Host audio streaming enabled")
            : t("host_audio_disabled_toast", "Host audio streaming disabled")
        );
      }
    } catch (_) {
      showToast("Failed to toggle host audio streaming");
    } finally {
      syncSettingsMediaAudioBtn();
    }
  });
}

function syncMediaNavSettingsButtons() {
  if (settingsMediaVolSeg) {
    settingsMediaVolSeg.querySelectorAll("[data-media-vol]").forEach((btn) => {
      const active = btn.getAttribute("data-media-vol") === mediaVolStyle;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  if (settingsNavStyleSeg) {
    settingsNavStyleSeg.querySelectorAll("[data-nav-style]").forEach((btn) => {
      const active = btn.getAttribute("data-nav-style") === navControlStyle;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  if (settingsRemoteMediaBtn) {
    settingsRemoteMediaBtn.classList.toggle("primary", showRemoteMediaControls);
    settingsRemoteMediaBtn.setAttribute("aria-pressed", String(showRemoteMediaControls));
    settingsRemoteMediaBtn.textContent = showRemoteMediaControls ? t("on", "On") : t("off", "Off");
  }
  syncSegmentedIndicators();
}

if (settingsRemoteMediaBtn) {
  settingsRemoteMediaBtn.addEventListener("click", () => {
    showRemoteMediaControls = !showRemoteMediaControls;
    try {
      localStorage.setItem(REMOTE_MEDIA_CONTROLS_KEY, showRemoteMediaControls ? "1" : "0");
    } catch (_) {}
    haptic();
    syncMediaNavSettingsButtons();
    if (lastRenderedConfig && lastRenderedConfig.mode === "remote") {
      renderControls(lastRenderedConfig);
    }
  });
}

if (settingsMediaVolSeg) {
  settingsMediaVolSeg.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-media-vol]");
    if (!btn) return;
    const next = btn.getAttribute("data-media-vol") === "buttons" ? "buttons" : "slider";
    if (next === mediaVolStyle) return;
    mediaVolStyle = next;
    try {
      localStorage.setItem(MEDIA_VOL_STYLE_KEY, mediaVolStyle);
    } catch (_) {}
    haptic();
    syncMediaNavSettingsButtons();
    if (activeMediaDeck) {
      activeMediaDeck.setUseSlider(mediaVolStyle !== "buttons");
    }
  });
}

if (settingsNavStyleSeg) {
  settingsNavStyleSeg.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-nav-style]");
    if (!btn) return;
    const next = btn.getAttribute("data-nav-style") === "joystick" ? "joystick" : "arrows";
    if (next === navControlStyle) return;
    navControlStyle = next;
    try {
      localStorage.setItem(NAV_STYLE_KEY, navControlStyle);
    } catch (_) {}
    haptic();
    syncMediaNavSettingsButtons();
    if (lastRenderedConfig && lastRenderedConfig.mode === "navigation") {
      renderControls(lastRenderedConfig);
    }
  });
}
syncMediaNavSettingsButtons();

function isSlideshowPresenting() {
  return currentPresentationPhase === "presenting" || currentPresentationPhase === "deck_open";
}

function syncDrawButtonVisibility(canPaintNow) {
  if (!lastRenderedConfig) {
    return;
  }
  const prev = lastRenderedConfig.can_paint !== false;
  const isAdminUser = Boolean(
    lastRenderedConfig.is_admin ||
      lastRenderedConfig.is_host_client ||
      lastRenderedConfig.client_role === "admin" ||
      lastRenderedConfig.client_role === "host"
  );
  const effectiveCanPaint =
    isAdminUser ? true : canPaintNow === undefined ? prev : Boolean(canPaintNow);
  lastRenderedConfig.can_paint = effectiveCanPaint;
  const isPres = Boolean(lastRenderedConfig.presentation_hud && !lastRenderedConfig.pointer_mode);
  const isViewer = (lastRenderedConfig.client_role || "") === "viewer";
  const inSlideshow = isSlideshowPresenting();
  const shouldShow = Boolean(isPres && !isViewer && effectiveCanPaint && inSlideshow);
  if (!shouldShow && annotateCtrl && annotateCtrl.isOpen()) {
    annotateCtrl.close();
    showToast(
      !effectiveCanPaint
        ? "Slide drawing was disabled by admin"
        : "Slideshow inactive — drawing paused"
    );
  }
  const existingBtn = document.getElementById("annotate-open-btn");
  if (existingBtn) {
    existingBtn.hidden = !shouldShow;
  } else if (shouldShow) {
    const compactWrap = controlsEl.querySelector(".section-compact");
    if (compactWrap) {
      compactWrap.appendChild(makeAnnotateToggleButton());
    }
  }
  if (prev !== effectiveCanPaint) {
    syncSettingsVisibility(lastRenderedConfig);
  }
}

function renderControls(config) {
  lastRenderedConfig = config;
  titleEl.textContent = config.title || "Remote";
  tabMetaCtrl.update({
    baseTitle: titleEl.textContent,
    autoTitleMode: config.auto_title_mode || "auto",
    isAdminRoute: currentRouteIsAdmin,
  });
  handleProtocolVersion(config.protocol_version);
  if (typeof config.epoch === "number") {
    if (serverBootEpoch !== null && serverBootEpoch !== config.epoch) {
      showToast("Server restarted — session synced");
    }
    serverBootEpoch = config.epoch;
  }
  syncClipboardUi(Boolean(config.clipboard_enabled), Boolean(config.is_admin), Boolean(config.pointer_mode));
  syncSettingsIdentity(config);
  syncSettingsVisibility(config);
  swipeConfig = config.swipe || { left: null, right: null };
  if (config.client_ip) {
    lastKnownClientIp = config.client_ip;
  }
  const clientRole = config.client_role || "";
  const isViewer = clientRole === "viewer";
  const isHost = Boolean(config.is_host_client);
  setMutedState(
    Boolean(config.client_muted),
    clientRole,
    Number(config.client_mute_remaining_s) || 0
  );

  // Prevent OBS-like mirror recursion on host loopback even in remote test mode.
  const effectiveConfig = isHost ? { ...config, enable_preview: false } : config;

  presenterCtrl.applyConfig(effectiveConfig);
  pointerCtrl.applyConfig(effectiveConfig);
  adminCtrl.applyRemoteConfig(config);
  syncPointerSocket();
  if (qaRehearsalCtrl) {
    qaRehearsalCtrl.applyConfig(config);
  }
  if (stageUiCtrl) {
    stageUiCtrl.applyConfig(config);
  }

  const showHostStudio = isHostStudioActive(config);
  if (hostStudioPanelEl) {
    const showDebugBar = Boolean(!currentRouteIsAdmin && isHost && hostDebugRemote);
    hostStudioPanelEl.hidden = !(showHostStudio || showDebugBar);
    if (hostStudioFullEl) {
      hostStudioFullEl.hidden = !showHostStudio;
    }
    if (hostStudioDebugBarEl) {
      hostStudioDebugBarEl.hidden = !showDebugBar;
    }
    if (hostStudioDebugBtn) {
      hostStudioDebugBtn.setAttribute("aria-pressed", String(hostDebugRemote));
    }
  }
  if (showHostStudio) {
    presenterCtrl.hideAll();
    pointerCtrl.hideAll();
    if (annotateCtrl) {
      annotateCtrl.close();
    }
    controlsEl.replaceChildren();
    controlsEl.hidden = true;
    blankBtnEl = null;
    isBlackScreen = false;
    return;
  }
  controlsEl.hidden = false;

  if (annotateCtrl && (!config.presentation_hud || config.pointer_mode || isViewer || config.can_paint === false)) {
    annotateCtrl.close();
  }
  controlsEl.classList.toggle("compact-footer", pointerCtrl.isEnabled());

  controlsEl.replaceChildren();
  if (activeMediaDeck) {
    activeMediaDeck.destroy();
    activeMediaDeck = null;
  }
  if (activeNavJoystick) {
    activeNavJoystick.destroy();
    activeNavJoystick = null;
  }
  blankBtnEl = null;
  playPauseBtnEl = null;
  isBlackScreen = false;
  if (typeof config.media_playing === "boolean") {
    isMediaPlaying = config.media_playing;
  }
  controlsEl.dataset.mode = config.mode || "";
  if (isViewer) {
    return;
  }
  const actions = Array.isArray(config.actions) ? config.actions : [];
  if (config.mode === "remote") {
    if (!showRemoteMediaControls) {
      controlsEl.hidden = true;
      return;
    }
    controlsEl.hidden = false;
    activeMediaDeck = createMediaDeckView({
      basePath,
      actions,
      makeButton,
      useSlider: mediaVolStyle !== "buttons",
      compactBar: true,
      stageUiCtrl,
      openConfirm: adminCtrl ? adminCtrl.confirmAction : null,
      showToast,
      haptic,
    });
    controlsEl.appendChild(activeMediaDeck.element);
    return;
  }
  if (config.mode === "media") {
    activeMediaDeck = createMediaDeckView({
      basePath,
      actions,
      makeButton,
      useSlider: mediaVolStyle !== "buttons",
      stageUiCtrl,
      openConfirm: adminCtrl ? adminCtrl.confirmAction : null,
      showToast,
      haptic,
    });
    controlsEl.appendChild(activeMediaDeck.element);
    return;
  }
  if (config.mode === "navigation" && navControlStyle === "joystick") {
    activeNavJoystick = createNavJoystickView({
      actions,
      makeButton,
      triggerAction: (act) => triggerAction(typeof act === "string" ? act : act && act.id),
      haptic,
    });
    controlsEl.appendChild(activeNavJoystick.element);
    return;
  }
  const large = actions.filter((a) => a.size === "large");
  const normal = actions.filter((a) => !a.size || a.size === "normal");
  const compact = actions.filter((a) => a.size === "compact");
  const showLaserBtn = Boolean(
    config.presentation_hud && !config.pointer_mode && isMobileTouchDevice()
  );
  const showAnnotateBtn = Boolean(
    config.presentation_hud &&
      !config.pointer_mode &&
      (config.is_admin || config.is_host_client || config.can_paint !== false) &&
      isSlideshowPresenting()
  );

  if (large.length > 0) {
    const largeWrap = document.createElement("div");
    largeWrap.className = "section-large";
    large.forEach((a) => largeWrap.appendChild(makeButton(a)));
    controlsEl.appendChild(largeWrap);
  }
  if (normal.length > 0) {
    const normalWrap = document.createElement("div");
    normalWrap.className = "section-grid section-normal";
    normal.forEach((a) => normalWrap.appendChild(makeButton(a)));
    controlsEl.appendChild(normalWrap);
  }
  if (compact.length > 0) {
    const compactWrap = document.createElement("div");
    compactWrap.className = "section-grid section-compact";
    compact.forEach((a, idx) => {
      compactWrap.appendChild(makeButton(a));
      if (showLaserBtn && idx === 0) {
        compactWrap.appendChild(makeLaserToggleButton());
      }
      if (showAnnotateBtn && idx === 0) {
        compactWrap.appendChild(makeAnnotateToggleButton());
      }
    });
    controlsEl.appendChild(compactWrap);
  }
}

async function requestWakeLock() {
  if (
    currentRouteIsAdmin ||
    wakeLockSentinel ||
    wakeLockInFlight ||
    document.visibilityState !== "visible"
  ) {
    return;
  }
  if (navigator.wakeLock && typeof navigator.wakeLock.request === "function") {
    wakeLockInFlight = true;
    try {
      const sentinel = await navigator.wakeLock.request("screen");
      if (currentRouteIsAdmin || document.visibilityState !== "visible") {
        await sentinel.release().catch(() => {});
        return;
      }
      wakeLockSentinel = sentinel;
      sentinel.addEventListener("release", () => {
        if (wakeLockSentinel === sentinel) {
          wakeLockSentinel = null;
        }
      });
    } catch (_) {
    } finally {
      wakeLockInFlight = false;
    }
  }
}

async function releaseWakeLock() {
  if (!wakeLockSentinel) {
    return;
  }
  const sentinel = wakeLockSentinel;
  wakeLockSentinel = null;
  try {
    await sentinel.release();
  } catch (_) {}
}

async function refreshHealth() {
  try {
    const resp = await fetch(`${basePath}/api/health`, { cache: "no-store" });
    if (resp.ok) {
      stopStandbyPoll();
      stopOfflinePoll();
      setStatus("connected");
      return;
    }
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 503 && data && data.error_code === "server_standby") {
      handleServerStatusEvent({ status: "standby" });
      return;
    }
    setStatus("error");
  } catch (_) {
    setStatus("error");
  }
}

document.querySelectorAll("[data-close]").forEach((el) => {
  el.addEventListener("click", () => {
    const targetId = el.getAttribute("data-close");
    const target = targetId ? document.getElementById(targetId) : null;
    if (target) {
      closeModal(target);
    }
  });
});

function reconnectAfterNetworkOrResume() {
  refreshHealth();
  if (currentRouteIsAdmin) {
    if (adminCtrl.isAdmin() && !presenterCtrl.hasEventSource()) {
      presenterCtrl.connectEvents();
    }
    adminCtrl.refreshIfOpen();
    return;
  }
  requestWakeLock();
  wsRetryMs = 800;
  if (isWsOpen()) {
    sendWs({ t: "ping" });
  } else {
    connectControlSocket();
  }
  if (!presenterCtrl.hasEventSource()) {
    presenterCtrl.connectEvents();
  }
  presenterCtrl.fetchState();
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    releaseWakeLock();
    if (pointerCtrl && typeof pointerCtrl.releaseDrag === "function") {
      pointerCtrl.releaseDrag();
    }
    if (annotateCtrl && typeof annotateCtrl.onModalClosed === "function") {
      annotateCtrl.onModalClosed();
    }
    return;
  }
  if (document.visibilityState === "visible") {
    reconnectAfterNetworkOrResume();
  }
});

window.addEventListener("online", () => {
  reconnectAfterNetworkOrResume();
});

let allowTouchMovePrevent = false;
document.addEventListener(
  "touchstart",
  (e) => {
    if (currentRouteIsAdmin || pointerCtrl.isEnabled() || getActiveModal() || e.touches.length !== 1) {
      touchStartX = null;
      touchStartY = null;
      allowTouchMovePrevent = false;
      return;
    }
    const inScrollable =
      e.target instanceof Element &&
      Boolean(
        e.target.closest(
          '.admin-page, .modal-sheet, .log-feed, .slides-grid, .speaker-notes-body, input, select, textarea, .media-slider-wrap, .media-compact-bar, .nav-joystick-pad'
        )
      );
    if (inScrollable) {
      touchStartX = null;
      touchStartY = null;
      allowTouchMovePrevent = false;
      return;
    }
    touchStartX = e.touches[0].clientX;
    touchStartY = e.touches[0].clientY;
    allowTouchMovePrevent = document.documentElement.scrollHeight <= window.innerHeight + 2;
  },
  { passive: true }
);

document.addEventListener(
  "touchmove",
  (e) => {
    if (
      currentRouteIsAdmin ||
      !allowTouchMovePrevent ||
      pointerCtrl.isEnabled() ||
      touchStartY === null ||
      e.touches.length !== 1 ||
      getActiveModal()
    ) {
      return;
    }
    e.preventDefault();
  },
  { passive: false }
);

document.addEventListener(
  "touchend",
  (e) => {
    allowTouchMovePrevent = false;
    if (
      currentRouteIsAdmin ||
      pointerCtrl.isEnabled() ||
      getActiveModal() ||
      touchStartX === null ||
      touchStartY === null ||
      e.changedTouches.length !== 1
    ) {
      touchStartX = null;
      touchStartY = null;
      return;
    }
    const dx = e.changedTouches[0].clientX - touchStartX;
    const dy = e.changedTouches[0].clientY - touchStartY;
    touchStartX = null;
    touchStartY = null;

    if (Math.abs(dx) > 65 && Math.abs(dx) > Math.abs(dy) * 1.6) {
      const targetAction = dx < 0 ? swipeConfig.left : swipeConfig.right;
      if (targetAction) {
        lastSwipeAt = Date.now();
        const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(targetAction)}"]`);
        triggerAction(targetAction, btn);
      }
    } else if (
      presenterCtrl.isHudEnabled() &&
      presenterCtrl.isPresenting() &&
      dy < -70 &&
      Math.abs(dy) > Math.abs(dx) * 1.6
    ) {
      lastSwipeAt = Date.now();
      haptic();
      presenterCtrl.openSlidesModal();
    } else if (
      presenterCtrl.isHudEnabled() &&
      isMobileTouchDevice() &&
      dy > 70 &&
      Math.abs(dy) > Math.abs(dx) * 1.6
    ) {
      lastSwipeAt = Date.now();
      haptic();
      pointerCtrl.openLaserModal();
    }
  },
  { passive: true }
);

document.addEventListener("touchcancel", () => {
  allowTouchMovePrevent = false;
  touchStartX = null;
  touchStartY = null;
});

function closeAllModalsForRouteChange() {
  for (const modalEl of getAllModalElements()) {
    modalTriggers.delete(modalEl);
    if (isModalVisible(modalEl)) {
      dismissActiveModal(modalEl, { fromPopstate: true, suppressFocusRestore: true });
    }
  }
}

if (pinVerifyForm && pinVerifyInput) {
  pinVerifyForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (pinVerifyError) pinVerifyError.hidden = true;
    if (pinVerifySubmit) pinVerifySubmit.disabled = true;
    try {
      const urlParams = new URLSearchParams(window.location.search || "");
      const roleKey = (urlParams.get("role_key") || "").trim();
      const bodyPayload = { pin: pinVerifyInput.value.trim() };
      if (roleKey) bodyPayload.role_key = roleKey;
      const resp = await fetch(`${basePath}/api/pin/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bodyPayload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (pinVerifyError) {
          pinVerifyError.textContent = data.error || `HTTP ${resp.status}`;
          pinVerifyError.hidden = false;
        }
        return;
      }
      pinVerifyInput.value = "";
      if (pinModalEl && !pinModalEl.hidden) {
        closeModal(pinModalEl);
      }
      showToast("Session unlocked");
      await init();
    } catch (_) {
      if (pinVerifyError) {
        pinVerifyError.textContent = "Connection error — retry";
        pinVerifyError.hidden = false;
      }
    } finally {
      if (pinVerifySubmit) pinVerifySubmit.disabled = false;
    }
  });
}

async function applyRouteConfig(toAdmin, config) {
  currentRouteIsAdmin = Boolean(toAdmin);
  if (config && config.pin_required && !config.pin_verified && pinModalEl) {
    setStatus("connected");
    openModal(pinModalEl);
    if (pinVerifyInput) pinVerifyInput.focus();
    return;
  }
  if (currentRouteIsAdmin) {
    disconnectControlSocket();
    releaseWakeLock();
    adminCtrl.renderAdminRoute(config);
    setStatus("connected");
    return;
  }
  adminCtrl.stopPolling();
  renderControls(config);
  setStatus("connected");
  presenterCtrl.connectEvents();
  syncPointerSocket();
  if (presenterCtrl.isHudEnabled() || presenterCtrl.isPointerMode()) {
    presenterCtrl.fetchState();
  }
  requestWakeLock();
}

async function navigateRoute(toAdmin, { pushHistory = true } = {}) {
  const targetAdmin = Boolean(toAdmin);
  const reqSeq = ++navSeq;
  closeAllModalsForRouteChange();
  const targetUrl = targetAdmin ? `${basePath}/admin` : `${basePath}/`;
  try {
    const resp = await fetch(`${basePath}/api/config`);
    if (reqSeq !== navSeq) {
      return;
    }
    if (!resp.ok) {
      throw new Error(`Config load failed (${resp.status})`);
    }
    const config = await resp.json();
    if (reqSeq !== navSeq) {
      return;
    }
    if (pushHistory && isAdminPathname(window.location.pathname) !== targetAdmin) {
      history.pushState({ psRoute: targetAdmin ? "admin" : "remote" }, "", targetUrl);
    }
    await applyRouteConfig(targetAdmin, config);
  } catch (err) {
    if (reqSeq !== navSeq) {
      return;
    }
    if (!pushHistory && isAdminPathname(window.location.pathname) !== currentRouteIsAdmin) {
      const currentUrl = currentRouteIsAdmin ? `${basePath}/admin` : `${basePath}/`;
      history.replaceState({ psRoute: currentRouteIsAdmin ? "admin" : "remote" }, "", currentUrl);
    }
    setStatus("error");
    showToast(err.message || "Failed to switch view");
  }
}

function bindSpaRouteLink(linkEl, toAdmin) {
  if (!linkEl) {
    return;
  }
  linkEl.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
      return;
    }
    e.preventDefault();
    haptic();
    navigateRoute(toAdmin, { pushHistory: true });
  });
}

bindSpaRouteLink(adminBtnEl, true);
bindSpaRouteLink(hostStudioAdminBtn, true);
bindSpaRouteLink(adminBackLinkEl, false);
bindSpaRouteLink(adminDeniedBackEl, false);

if (hostStudioClearInkBtn) {
  hostStudioClearInkBtn.addEventListener("click", async () => {
    haptic();
    if (annotateCtrl) {
      annotateCtrl.clearAll();
      showToast("Cleared all slide paints");
    } else {
      const res = await postControlJson("/api/annotate", { t: "clear_all" });
      if (res) showToast("Cleared all slide paints");
    }
  });
}

if (hostStudioDebugBtn) {
  hostStudioDebugBtn.addEventListener("click", () => {
    haptic();
    hostDebugRemote = true;
    if (lastRenderedConfig) {
      renderControls(lastRenderedConfig);
      syncPointerSocket();
      presenterCtrl.fetchState();
    }
  });
}

if (hostStudioExitDebugBtn) {
  hostStudioExitDebugBtn.addEventListener("click", () => {
    haptic();
    hostDebugRemote = false;
    if (lastRenderedConfig) {
      renderControls(lastRenderedConfig);
      syncPointerSocket();
    }
  });
}

window.addEventListener("popstate", () => {
  if (pendingHistoryBack > 0) {
    pendingHistoryBack -= 1;
    return;
  }
  const activeModal = getActiveModal();
  if (activeModal && !(history.state && history.state.psModal === activeModal.id)) {
    dismissActiveModal(activeModal, { fromPopstate: true });
    return;
  }
  const nextIsAdmin = isAdminPathname(window.location.pathname);
  if (nextIsAdmin !== currentRouteIsAdmin) {
    navigateRoute(nextIsAdmin, { pushHistory: false });
  }
});

document.addEventListener("keydown", (e) => {
  const activeModal = getActiveModal();
  if (activeModal) {
    if (e.key === "Escape") {
      dismissActiveModal(activeModal);
      return;
    }
    if (e.key === "Tab") {
      const sheet = activeModal.querySelector(".modal-sheet") || activeModal;
      const focusables = getFocusableElements(sheet);
      if (focusables.length > 0) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const inside = activeModal.contains(document.activeElement);
        if (e.shiftKey && (document.activeElement === first || !inside)) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !inside)) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    return;
  }
  if (currentRouteIsAdmin) {
    return;
  }
  if (e.target instanceof HTMLElement && e.target.closest("input, select, textarea")) {
    return;
  }
  if (
    pointerCtrl &&
    typeof pointerCtrl.handleDesktopKeydown === "function" &&
    pointerCtrl.handleDesktopKeydown(e)
  ) {
    return;
  }
  if (e.altKey || e.ctrlKey || e.metaKey) {
    return;
  }
  if (e.key === "ArrowLeft" && swipeConfig.right) {
    const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(swipeConfig.right)}"]`);
    triggerAction(swipeConfig.right, btn);
  } else if (e.key === "ArrowRight" && swipeConfig.left) {
    const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(swipeConfig.left)}"]`);
    triggerAction(swipeConfig.left, btn);
  }
});

async function init() {
  try {
    const resp = await fetch(`${basePath}/api/config`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      if (resp.status === 503 && data && data.error_code === "server_standby") {
        handleServerStatusEvent({ status: "standby" });
        return;
      }
      const code = (data && data.error_code) || (resp.status === 410 ? "token_expired" : "");
      if (code === "pin_required" && pinModalEl) {
        setStatus("connected");
        openModal(pinModalEl);
        if (pinVerifyInput) pinVerifyInput.focus();
        return;
      }
      const msg = describeAccessError(code, (data && data.error) || `Config load failed (${resp.status})`);
      setStatus("error", msg);
      showToast(msg);
      return;
    }
    await applyRouteConfig(currentRouteIsAdmin, data);
  } catch (err) {
    const msg =
      typeof navigator !== "undefined" && navigator.onLine === false
        ? "Device offline — waiting for Wi-Fi…"
        : err.message || "Server is offline or unreachable — retrying…";
    setStatus("error", msg);
    showToast(msg);
    startOfflinePoll();
  }
}

  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key && e.key.toLowerCase() === "x") {
      if (annotateCtrl) {
        e.preventDefault();
        annotateCtrl.clearAll();
        showToast("Panic-cleared all slide overlays");
      }
    }
  });

  if (
    typeof navigator !== "undefined" &&
    navigator.serviceWorker &&
    typeof navigator.serviceWorker.register === "function" &&
    (window.location.protocol === "https:" ||
      window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1")
  ) {
    navigator.serviceWorker.register(`${basePath}/sw.js`, { scope: `${basePath}/` }).catch(() => {});
  }

init();
