import { createAdminController } from "./admin.js";
import { createPresenterController } from "./presenter.js";
import { createPointerController } from "./remote_pad.js";

const isAdminRoute = /\/admin\/?$/.test(window.location.pathname);
const basePath = window.location.pathname.replace(/\/admin\/?$/, "").replace(/\/+$/, "");

const controlsEl = document.getElementById("controls");
const titleEl = document.getElementById("remote-title");
const statusDot = document.getElementById("status-dot");
const statusTextEl = document.getElementById("status-text");
const mutedBannerEl = document.getElementById("muted-banner");
const swipeHintEl = document.getElementById("swipe-hint");
const toastEl = document.getElementById("toast");
const slidesModal = document.getElementById("slides-modal");

let toastTimer = null;
let clientMuted = false;
let slideShowPhase = "ready";
let comboBtnEl = null;
let comboStartColor = "#37474f";
let comboBlankColor = "#424242";
let laserBtnEl = null;

function setSlideShowPhase(phase) {
  slideShowPhase = phase;
  if (!comboBtnEl) {
    return;
  }
  const iconEl = comboBtnEl.querySelector(".btn-icon");
  const labelEl = comboBtnEl.querySelector(".btn-label");
  comboBtnEl.classList.remove("is-started", "is-blacked");
  if (phase === "blacked") {
    if (iconEl) iconEl.textContent = "☀";
    if (labelEl) labelEl.textContent = "Unblack";
    comboBtnEl.style.backgroundColor = "#b45309";
    comboBtnEl.classList.add("is-started", "is-blacked");
    comboBtnEl.setAttribute("aria-pressed", "true");
    comboBtnEl.dataset.actionId = "blank";
  } else if (phase === "live") {
    if (iconEl) iconEl.textContent = "■";
    if (labelEl) labelEl.textContent = "Black";
    comboBtnEl.style.backgroundColor = comboBlankColor;
    comboBtnEl.classList.add("is-started");
    comboBtnEl.setAttribute("aria-pressed", "false");
    comboBtnEl.dataset.actionId = "blank";
  } else {
    if (iconEl) iconEl.textContent = "▶";
    if (labelEl) labelEl.textContent = "Start";
    comboBtnEl.style.backgroundColor = comboStartColor;
    comboBtnEl.setAttribute("aria-pressed", "false");
    comboBtnEl.dataset.actionId = "start";
  }
}

function setMutedState(muted) {
  clientMuted = Boolean(muted);
  if (mutedBannerEl) {
    mutedBannerEl.hidden = !clientMuted;
  }
  document.body.classList.toggle("is-client-muted", clientMuted);
}
let controlWs = null;
let wsReconnectTimer = null;
let wsRetryMs = 800;
let swipeConfig = { left: null, right: null };
let touchStartX = null;
let touchStartY = null;
let lastSwipeAt = 0;
let lastFocusedTrigger = null;
const modalCloseTimers = new WeakMap();

function setStatus(state) {
  statusDot.className = `status-dot ${state}`;
  if (statusTextEl) {
    statusTextEl.textContent =
      state === "connected" ? "Connected" : state === "error" ? "Connection error" : "Connecting";
  }
}

function showToast(message) {
  toastEl.textContent = message;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toastEl.hidden = true;
  }, 2400);
}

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

function getActiveModal() {
  if (!slidesModal.hidden && !slidesModal.classList.contains("is-closing")) {
    return slidesModal;
  }
  const adminModalEl = adminCtrl ? adminCtrl.modalElement : null;
  if (adminModalEl && !adminModalEl.hidden && !adminModalEl.classList.contains("is-closing")) {
    return adminModalEl;
  }
  return null;
}

function openModal(modalEl, triggerEl) {
  const prevTimer = modalCloseTimers.get(modalEl);
  if (prevTimer) {
    clearTimeout(prevTimer);
    modalCloseTimers.delete(modalEl);
  }
  const wasClosed = modalEl.hidden || modalEl.classList.contains("is-closing");
  lastFocusedTrigger = triggerEl || document.activeElement;
  modalEl.classList.remove("is-closing");
  modalEl.hidden = false;
  if (wasClosed && !isAdminRoute && modalEl.id) {
    if (!(history.state && history.state.psModal === modalEl.id)) {
      history.pushState({ psModal: modalEl.id }, "");
    }
  }
  const sheet = modalEl.querySelector(".modal-sheet");
  if (sheet) {
    sheet.style.transform = "";
    sheet.style.transition = "";
    void sheet.offsetHeight;
  }
  modalEl.classList.add("is-open");
  const firstFocusable = sheet
    ? sheet.querySelector('button, [href], input, select, textarea, summary, [tabindex]:not([tabindex="-1"])')
    : null;
  if (firstFocusable && typeof firstFocusable.focus === "function") {
    firstFocusable.focus();
  }
}

function closeModal(modalEl, { fromDrag = false, fromPopstate = false } = {}) {
  if (modalEl.hidden || modalEl.classList.contains("is-closing")) {
    return;
  }
  if (!fromPopstate && !isAdminRoute && modalEl.id && history.state && history.state.psModal === modalEl.id) {
    history.back();
  }
  if (adminCtrl && modalEl === adminCtrl.modalElement && !isAdminRoute) {
    adminCtrl.stopPolling();
  }
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const sheet = modalEl.querySelector(".modal-sheet");
  const adminClosed = !adminCtrl || !adminCtrl.isModalOpen();
  if (reduced) {
    modalEl.classList.remove("is-open", "is-closing");
    if (sheet) {
      sheet.style.transform = "";
      sheet.style.transition = "";
    }
    modalEl.hidden = true;
    if (slidesModal.hidden && adminClosed && lastFocusedTrigger && typeof lastFocusedTrigger.focus === "function") {
      const target = lastFocusedTrigger;
      lastFocusedTrigger = null;
      target.focus();
    }
    return;
  }

  modalEl.classList.add("is-closing");
  modalEl.classList.remove("is-open");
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
    const stillAdminClosed = !adminCtrl || !adminCtrl.isModalOpen();
    if (slidesModal.hidden && stillAdminClosed && lastFocusedTrigger && typeof lastFocusedTrigger.focus === "function") {
      const target = lastFocusedTrigger;
      lastFocusedTrigger = null;
      target.focus();
    }
  }, 230);
  modalCloseTimers.set(modalEl, timer);
}

const presenterCtrl = createPresenterController({
  basePath,
  openModal,
  closeModal,
  setStatus,
  showToast,
  haptic,
  onMutedChange: setMutedState,
  onPresentingChange(active) {
    if (!active && slideShowPhase !== "ready") {
      setSlideShowPhase("ready");
    }
  },
});

const pointerCtrl = createPointerController({
  basePath,
  sendWs,
  isWsOpen,
  setStatus,
  showToast,
  haptic,
  onMutedChange: setMutedState,
  onLaserChange(active) {
    document.body.classList.toggle("laser-active", active);
    controlsEl.classList.toggle("compact-footer", pointerCtrl.isEnabled());
    if (laserBtnEl) {
      laserBtnEl.classList.toggle("is-active", active);
      laserBtnEl.setAttribute("aria-pressed", String(active));
    }
    if (active) {
      connectControlSocket();
    }
  },
});

adminCtrl = createAdminController({
  basePath,
  isAdminRoute,
  openModal,
  showToast,
  titleEl,
  controlsEl,
  hideRemoteUi() {
    swipeHintEl.hidden = true;
    presenterCtrl.hideAll();
    pointerCtrl.hideAll();
  },
});

function connectControlSocket() {
  if (!pointerCtrl.isEnabled() || typeof WebSocket !== "function") {
    return;
  }
  if (controlWs && (controlWs.readyState === WebSocket.OPEN || controlWs.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(wsReconnectTimer);
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}${basePath}/ws`);
  controlWs = ws;

  ws.onopen = () => {
    wsRetryMs = 800;
    setStatus("connected");
  };
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg && msg.t === "err" && msg.error) {
        if (msg.error.toLowerCase().includes("muted")) {
          setMutedState(true);
        }
        showToast(msg.error);
      }
    } catch (_) {}
  };
  ws.onclose = () => {
    if (controlWs === ws) {
      controlWs = null;
    }
    if (pointerCtrl.isEnabled() && document.visibilityState === "visible") {
      wsReconnectTimer = setTimeout(connectControlSocket, wsRetryMs);
      wsRetryMs = Math.min(wsRetryMs * 2, 5000);
    }
  };
}

async function triggerAction(actionId, buttonEl) {
  haptic();
  if (buttonEl) {
    buttonEl.classList.add("active-press");
    setTimeout(() => buttonEl.classList.remove("active-press"), 120);
  }
  try {
    const resp = await fetch(`${basePath}/api/trigger/${encodeURIComponent(actionId)}`, {
      method: "POST",
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 423) {
        setMutedState(true);
        setStatus("connected");
      } else {
        setStatus("error");
      }
      showToast((data && data.error) || `HTTP ${resp.status}`);
      return false;
    }
    if (clientMuted) {
      setMutedState(false);
    }
    setStatus("connected");
    if (actionId === "exit") {
      setSlideShowPhase("ready");
    }
    if (presenterCtrl.isHudEnabled() && !presenterCtrl.hasEventSource()) {
      presenterCtrl.fetchState();
    }
    return true;
  } catch (_) {
    setStatus("error");
    showToast("Connection lost");
    return false;
  }
}

function makeStartBlackComboButton(startAction, blankAction) {
  comboStartColor = startAction.color || "#37474f";
  comboBlankColor = blankAction.color || "#424242";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn btn-compact btn-combo-start-black";
  btn.dataset.actionCombo = "start-blank";

  const iconSpan = document.createElement("span");
  iconSpan.className = "btn-icon";
  btn.appendChild(iconSpan);

  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  btn.appendChild(labelSpan);

  comboBtnEl = btn;
  setSlideShowPhase("ready");

  btn.addEventListener("click", async () => {
    if (Date.now() - lastSwipeAt < 350) {
      return;
    }
    const targetAction = slideShowPhase === "ready" ? "start" : "blank";
    const nextPhase = slideShowPhase === "ready" ? "live" : slideShowPhase === "live" ? "blacked" : "live";
    const ok = await triggerAction(targetAction, btn);
    if (ok) {
      setSlideShowPhase(nextPhase);
    }
  });
  return btn;
}

function makeLaserToggleButton() {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "laser-toggle-btn";
  btn.className = "btn btn-compact btn-laser";
  btn.setAttribute("aria-pressed", "false");

  const iconSpan = document.createElement("span");
  iconSpan.className = "btn-icon";
  iconSpan.textContent = "◉";
  btn.appendChild(iconSpan);

  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  labelSpan.textContent = "Laser";
  btn.appendChild(labelSpan);

  btn.addEventListener("click", () => {
    haptic();
    pointerCtrl.setLaserActive(!pointerCtrl.isLaserActive());
  });
  laserBtnEl = btn;
  return btn;
}

function makeButton(action) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `btn btn-${action.size || "normal"}`;
  btn.style.backgroundColor = action.color || "#263238";
  btn.dataset.actionId = action.id;

  if (action.icon) {
    const iconSpan = document.createElement("span");
    iconSpan.className = "btn-icon";
    iconSpan.textContent = action.icon;
    btn.appendChild(iconSpan);
  }
  const labelSpan = document.createElement("span");
  labelSpan.className = "btn-label";
  labelSpan.textContent = action.label;
  btn.appendChild(labelSpan);

  btn.addEventListener("click", () => {
    if (Date.now() - lastSwipeAt < 350) {
      return;
    }
    triggerAction(action.id, btn);
  });
  return btn;
}

function renderControls(config) {
  titleEl.textContent = config.title || "Remote";
  document.title = titleEl.textContent;
  swipeConfig = config.swipe || { left: null, right: null };
  swipeHintEl.hidden = !(swipeConfig.left || swipeConfig.right);
  setMutedState(Boolean(config.client_muted));

  presenterCtrl.applyConfig(config);
  pointerCtrl.applyConfig(config);
  adminCtrl.applyRemoteConfig(config);
  controlsEl.classList.toggle("compact-footer", pointerCtrl.isEnabled());

  controlsEl.innerHTML = "";
  comboBtnEl = null;
  laserBtnEl = null;
  controlsEl.dataset.profile = config.profile || "";
  const actions = Array.isArray(config.actions) ? config.actions : [];
  const large = actions.filter((a) => a.size === "large");
  const normal = actions.filter((a) => !a.size || a.size === "normal");
  const compact = actions.filter((a) => a.size === "compact");
  const startAct = compact.find((a) => a.id === "start");
  const blankAct = compact.find((a) => a.id === "blank");
  const combineStartBlank = Boolean(config.presentation_hud && !config.pointer_mode && startAct && blankAct);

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
    if (combineStartBlank) {
      compactWrap.appendChild(makeStartBlackComboButton(startAct, blankAct));
      compactWrap.appendChild(makeLaserToggleButton());
      compact
        .filter((a) => a.id !== "start" && a.id !== "blank")
        .forEach((a) => compactWrap.appendChild(makeButton(a)));
    } else {
      compact.forEach((a) => compactWrap.appendChild(makeButton(a)));
    }
    controlsEl.appendChild(compactWrap);
  }
}

async function requestWakeLock() {
  if (navigator.wakeLock && typeof navigator.wakeLock.request === "function") {
    try {
      await navigator.wakeLock.request("screen");
    } catch (_) {}
  }
}

async function refreshHealth() {
  try {
    const resp = await fetch(`${basePath}/api/health`);
    setStatus(resp.ok ? "connected" : "error");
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

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    requestWakeLock();
    refreshHealth();
    connectControlSocket();
    if (presenterCtrl.isHudEnabled()) {
      presenterCtrl.fetchState();
    }
    adminCtrl.refreshIfOpen();
  }
});

document.addEventListener(
  "touchstart",
  (e) => {
    if (pointerCtrl.isEnabled() || !slidesModal.hidden || adminCtrl.isModalOpen()) {
      return;
    }
    if (e.touches.length === 1) {
      touchStartX = e.touches[0].clientX;
      touchStartY = e.touches[0].clientY;
    }
  },
  { passive: true }
);

document.addEventListener(
  "touchmove",
  (e) => {
    if (pointerCtrl.isEnabled() || touchStartY === null || e.touches.length !== 1) {
      return;
    }
    if (!slidesModal.hidden || adminCtrl.isModalOpen()) {
      return;
    }
    if (document.documentElement.scrollHeight <= window.innerHeight + 2) {
      e.preventDefault();
    }
  },
  { passive: false }
);

document.addEventListener(
  "touchend",
  (e) => {
    if (pointerCtrl.isEnabled() || touchStartX === null || touchStartY === null || e.changedTouches.length !== 1) {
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
    }
  },
  { passive: true }
);

document.addEventListener("touchcancel", () => {
  touchStartX = null;
  touchStartY = null;
});

window.addEventListener("popstate", () => {
  if (isAdminRoute) {
    return;
  }
  const activeModal = getActiveModal();
  if (activeModal) {
    closeModal(activeModal, { fromPopstate: true });
  }
});

document.addEventListener("keydown", (e) => {
  const activeModal = getActiveModal();
  if (activeModal) {
    if (e.key === "Escape") {
      closeModal(activeModal);
      return;
    }
    if (e.key === "Tab") {
      const focusables = Array.from(
        activeModal.querySelectorAll(
          '.modal-sheet button:not([disabled]), .modal-sheet input:not([disabled]), .modal-sheet select:not([disabled]), .modal-sheet summary, .modal-sheet [tabindex]:not([tabindex="-1"])'
        )
      ).filter((el) => el.offsetParent !== null);
      if (focusables.length > 0) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && (document.activeElement === first || !activeModal.contains(document.activeElement))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    }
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
    if (!resp.ok) {
      throw new Error(`Config load failed (${resp.status})`);
    }
    const config = await resp.json();
    if (isAdminRoute) {
      adminCtrl.renderAdminRoute(config);
      setStatus("connected");
    } else {
      renderControls(config);
      setStatus("connected");
      presenterCtrl.connectEvents();
      connectControlSocket();
    }
  } catch (err) {
    setStatus("error");
    showToast(err.message || "Failed to connect");
  }
  requestWakeLock();
}

init();
