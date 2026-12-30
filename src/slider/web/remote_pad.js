// Pointer touchpad controller (remote mode: move/click/drag/2D-scroll/optical-pinch/keyboard)
// and dedicated visual-only Laser Pointer pad (presentation mode)

import { el, isModalVisible, safeStorageGet, safeStorageSet, syncPreviewSurfaceBar } from "./dom_utils.js";
import { t } from "./i18n.js";
import { computeImagePanBounds, createZoomMinimap } from "./minimap.js";

const SCROLL_PREF_KEY = "slider_scroll_mode";
const SPEED_PREF_KEY = "slider_pointer_speed";
const MOUSE_BTNS_PREF_KEY = "slider_mouse_btns_visible";
const COMBINED_PREF_KEY = "slider_remote_combined";
const POINTER_MODE_PREF_KEY = "slider_pointer_input_mode";
const SNAIL_PREF_KEY = "slider_pointer_snail";
const PALM_PREF_KEY = "slider_pointer_palm";
const DIRECT_DOUBLE_TAP_MS = 280;
const DIRECT_HOLD_DRAG_MS = 220;
const DIRECT_MOVE_DRAG_PX = 10;
const MAX_HTTP_IN_FLIGHT = 3;
const HTTP_PUMP_INTERVAL_MS = 20;
const DOUBLE_TAP_WINDOW_MS = 280;
const DOUBLE_TAP_MAX_DIST_PX = 36;
const INITIAL_MOVE_DEADZONE_PX = 3.5;
const PALM_EDGE_INSET_PX = 14;
const PALM_MAX_RADIUS_PX = 34;
const SNAIL_SPEED_FACTOR = 0.35;
const TWO_FINGER_PINCH_THRESHOLD_PX = 14;
const TWO_FINGER_PAN_THRESHOLD_PX = 12;

export function isPalmContact(touch, rect) {
  if (!touch) {
    return false;
  }
  const rx = Number(touch.radiusX) || 0;
  const ry = Number(touch.radiusY) || 0;
  if (rx >= PALM_MAX_RADIUS_PX || ry >= PALM_MAX_RADIUS_PX) {
    return true;
  }
  if (rect && rect.width > 120 && rect.height > 120) {
    const x = touch.clientX - rect.left;
    const y = touch.clientY - rect.top;
    if (
      x < PALM_EDGE_INSET_PX ||
      x > rect.width - PALM_EDGE_INSET_PX ||
      y < PALM_EDGE_INSET_PX ||
      y > rect.height - PALM_EDGE_INSET_PX
    ) {
      return true;
    }
  }
  return false;
}

export function classifyTwoFingerGesture(panAccum, pinchAccum) {
  if (pinchAccum < TWO_FINGER_PINCH_THRESHOLD_PX && panAccum < TWO_FINGER_PAN_THRESHOLD_PX) {
    return null;
  }
  return pinchAccum > panAccum * 1.15 ? "zoom" : "scroll";
}

export function computeScrollDelta(panDx, panDy, scrollMode, speed) {
  const dir = scrollMode === "regular" ? -1 : 1;
  return {
    dx: ((-panDx * dir) / 14) * speed,
    dy: ((panDy * dir) / 14) * speed,
  };
}

export function isDoubleTapCandidate(lastTap, x, y, nowMs) {
  if (!lastTap || !lastTap.at) {
    return false;
  }
  const dt = nowMs - lastTap.at;
  if (dt < 0 || dt > DOUBLE_TAP_WINDOW_MS) {
    return false;
  }
  return Math.hypot(x - lastTap.x, y - lastTap.y) <= DOUBLE_TAP_MAX_DIST_PX;
}

export function createPointerController({
  sendWs,
  isWsOpen,
  postJson,
  postFastMouse,
  postFastLaser = null,
  setStatus,
  haptic,
  openModal,
  closeModal,
  onLaserOpen,
  onTouchEnsureWs,
  onViewportZoomChange = null,
  isTouchDevice = () => true,
}) {
  const pointerPanel = document.getElementById("pointer-panel");
  const pointerSurface = document.getElementById("pointer-surface");
  const laserModal = document.getElementById("laser-modal");
  const laserSurface = document.getElementById("laser-surface");
  const laserReticle = document.getElementById("laser-reticle");
  const kbdToggleBtn = document.getElementById("kbd-toggle-btn");
  const kbdDrawer = document.getElementById("kbd-drawer");
  const kbdInput = document.getElementById("kbd-input");
  const kbdBkspBtn = document.getElementById("kbd-bksp-btn");
  const kbdEnterBtn = document.getElementById("kbd-enter-btn");
  const kbdCloseBtn = document.getElementById("kbd-close-btn");
  const mouseButtonsRow = document.getElementById("mouse-buttons");
  const mouseBtnsToggleBtn = document.getElementById("mouse-btns-toggle-btn");
  const mouseLeftBtn = document.getElementById("mouse-left-btn");
  const mouseDragBtn = document.getElementById("mouse-drag-btn");
  const mouseMidBtn = document.getElementById("mouse-mid-btn");
  const mouseRightBtn = document.getElementById("mouse-right-btn");
  const pointerSpeedInput = document.getElementById("pointer-speed");
  const pointerSpeedVal = document.getElementById("pointer-speed-val");
  const scrollNaturalBtn = document.getElementById("scroll-natural-btn");
  const scrollRegularBtn = document.getElementById("scroll-regular-btn");
  const previewCard = document.getElementById("preview-card");
  const previewSurfaceBar = document.getElementById("preview-surface-bar");
  const previewZoomResetBtn = document.getElementById("preview-zoom-reset-btn");
  const settingsCombinedBtn = document.getElementById("settings-combined-btn");
  const settingsSnailBtn = document.getElementById("settings-snail-btn");
  const settingsPalmBtn = document.getElementById("settings-palm-btn");
  const pointerModeTrackpadBtn = document.getElementById("pointer-mode-trackpad-btn");
  const pointerModeDirectBtn = document.getElementById("pointer-mode-direct-btn");
  const kbdModsEl = document.getElementById("kbd-mods");
  const kbdShortcutsEl = document.getElementById("kbd-shortcuts");

  let pointerMode = false;
  let isHostClient = false;
  let scrollMode = "natural";
  let currentSpeed = 1.5;
  let mouseBtnsVisible = false;
  let combinedMode = true;
  let pointerInputMode = "trackpad";
  let snailMode = false;
  let palmRejection = true;
  let inspectScale = 1.0;
  let inspectTx = 0;
  let inspectTy = 0;
  const activeModifiers = new Set();
  let dragLocked = false;
  let tapDragging = false;
  let mouseDownSent = false;
  let visualLaserActive = false;
  let laserX = 0.5;
  let laserY = 0.5;
  let lastLaserSentAt = 0;
  let laserHttpInFlight = false;
  let queuedLaserHttpPayload = null;
  let pinchActive = false;
  let pinchBaseDist = 0;
  let lastPinchScale = 1.0;
  let pendingPinchScale = null;
  const canUseTouchPointer = () => Boolean(pointerMode && (isTouchDevice() || !isHostClient));

  let kbdQueue = Promise.resolve();
  function postKeyboard(endpoint, payload) {
    kbdQueue = kbdQueue
      .then(async () => {
        const wsMsg =
          endpoint === "type" ? { t: "kt", text: payload.text } : { t: "kk", keys: payload.keys };
        if (sendWs(wsMsg)) {
          setStatus("connected");
          return;
        }
        await postJson(`/api/keyboard/${endpoint}`, payload);
      })
      .catch(() => {});
  }

  const DESKTOP_SPECIAL_KEY_MAP = {
    Enter: "enter",
    Backspace: "backspace",
    Delete: "delete",
    Tab: "tab",
    Escape: "escape",
    ArrowLeft: "left",
    ArrowRight: "right",
    ArrowUp: "up",
    ArrowDown: "down",
    Home: "home",
    End: "end",
    PageUp: "page_up",
    PageDown: "page_down",
    Insert: "insert",
    " ": "space",
  };

  function mapDesktopKeyEvent(e) {
    if (!e || !e.key || e.isComposing) {
      return null;
    }
    const key = e.key;
    if (key === "Control" || key === "Shift" || key === "Alt" || key === "Meta") {
      return null;
    }
    const mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.altKey) mods.push("alt");
    if (e.metaKey) mods.push("super");
    if (e.shiftKey && mods.length > 0) mods.push("shift");

    if (mods.length === 0 && key.length === 1 && key !== " ") {
      return { kind: "type", text: key };
    }
    let canonical = DESKTOP_SPECIAL_KEY_MAP[key] || null;
    if (!canonical && /^F([1-9]|1[0-2])$/i.test(key)) {
      canonical = key.toLowerCase();
    }
    if (!canonical && key.length === 1) {
      canonical = key === " " ? "space" : key.toLowerCase();
    }
    if (!canonical) {
      return null;
    }
    if (e.shiftKey && mods.length === 0 && DESKTOP_SPECIAL_KEY_MAP[key]) {
      mods.push("shift");
    }
    return { kind: "key", keys: [...mods, canonical] };
  }

  function handleDesktopKeydown(e) {
    if (!pointerMode || isHostClient || isTouchDevice()) {
      return false;
    }
    if (!kbdDrawer.hidden) {
      return false;
    }
    const mapped = mapDesktopKeyEvent(e);
    if (!mapped) {
      return false;
    }
    e.preventDefault();
    if (mapped.kind === "type") {
      postKeyboard("type", { text: mapped.text });
    } else {
      postKeyboard("key", { keys: mapped.keys });
    }
    return true;
  }

  function syncSettingsUi() {
    setMouseButtonsVisible(mouseBtnsVisible, { persist: false });
    setCombinedMode(combinedMode, { persist: false });
    setPointerInputMode(pointerInputMode, { persist: false });
    setSnailMode(snailMode, { persist: false });
    setPalmRejection(palmRejection, { persist: false });
  }

  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      syncSettingsUi();
    });
  }

  function setScrollMode(mode, { persist = true } = {}) {
    scrollMode = mode === "regular" ? "regular" : "natural";
    scrollNaturalBtn.classList.toggle("active", scrollMode === "natural");
    scrollRegularBtn.classList.toggle("active", scrollMode === "regular");
    scrollNaturalBtn.setAttribute("aria-pressed", String(scrollMode === "natural"));
    scrollRegularBtn.setAttribute("aria-pressed", String(scrollMode === "regular"));
    if (persist) {
      safeStorageSet(typeof localStorage !== "undefined" ? localStorage : null, SCROLL_PREF_KEY, scrollMode);
    }
  }

  function setPointerSpeed(rawSpeed, { persist = true } = {}) {
    const num = Number.parseFloat(rawSpeed);
    currentSpeed = Number.isFinite(num) ? Math.min(3.0, Math.max(0.5, num)) : 1.5;
    pointerSpeedInput.value = String(currentSpeed);
    const pct = Math.max(0, Math.min(100, ((currentSpeed - 0.5) / 2.5) * 100));
    if (pointerSpeedInput.style && typeof pointerSpeedInput.style.setProperty === "function") {
      pointerSpeedInput.style.setProperty("--speed-pct", `${pct.toFixed(1)}%`);
    }
    pointerSpeedVal.textContent = `${pointerSpeedInput.value}x`;
    if (persist) {
      safeStorageSet(typeof localStorage !== "undefined" ? localStorage : null, SPEED_PREF_KEY, currentSpeed);
    }
  }

  function setMouseButtonsVisible(visible, { persist = true } = {}) {
    mouseBtnsVisible = Boolean(visible);
    if (mouseButtonsRow) {
      mouseButtonsRow.hidden = !mouseBtnsVisible;
    }
    if (typeof document !== "undefined" && document.body) {
      document.body.classList.toggle("is-mouse-btns-hidden", !mouseBtnsVisible);
    }
    if (mouseBtnsToggleBtn) {
      mouseBtnsToggleBtn.classList.toggle("primary", mouseBtnsVisible);
      mouseBtnsToggleBtn.classList.toggle("active", mouseBtnsVisible);
      mouseBtnsToggleBtn.setAttribute("aria-pressed", String(mouseBtnsVisible));
      mouseBtnsToggleBtn.textContent = mouseBtnsVisible ? t("visible", "Visible") : t("hidden", "Hidden");
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        MOUSE_BTNS_PREF_KEY,
        mouseBtnsVisible ? "1" : "0"
      );
    }
  }

  function setPointerInputMode(mode, { persist = true } = {}) {
    pointerInputMode = mode === "direct" ? "direct" : "trackpad";
    if (pointerModeTrackpadBtn) {
      const act = pointerInputMode === "trackpad";
      pointerModeTrackpadBtn.classList.toggle("active", act);
      pointerModeTrackpadBtn.setAttribute("aria-pressed", String(act));
    }
    if (pointerModeDirectBtn) {
      const act = pointerInputMode === "direct";
      pointerModeDirectBtn.classList.toggle("active", act);
      pointerModeDirectBtn.setAttribute("aria-pressed", String(act));
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        POINTER_MODE_PREF_KEY,
        pointerInputMode
      );
    }
  }

  const previewMinimap = createZoomMinimap({
    containerEl: previewCard,
    getSourceNodes: () =>
      previewCard
        ? [previewCard.querySelector("#preview-canvas"), previewCard.querySelector("#preview-img")].filter(Boolean)
        : [],
    originMode: "center",
    onPanTo: (tx, ty) => {
      inspectTx = tx;
      inspectTy = ty;
      applyInspectTransform();
    },
  });

  function clientPointToPreviewNorm(clientX, clientY) {
    if (!previewCard || typeof previewCard.getBoundingClientRect !== "function") {
      return null;
    }
    const cardRect = previewCard.getBoundingClientRect();
    if (!cardRect || cardRect.width <= 0 || cardRect.height <= 0) {
      return null;
    }
    // Inverse center-origin CSS transform: translate3d(inspectTx, inspectTy, 0) scale(inspectScale)
    const cx = cardRect.left + cardRect.width / 2;
    const cy = cardRect.top + cardRect.height / 2;
    const unscaledX = (clientX - cx - inspectTx) / Math.max(1, inspectScale) + cardRect.width / 2;
    const unscaledY = (clientY - cy - inspectTy) / Math.max(1, inspectScale) + cardRect.height / 2;

    // Account for object-fit: contain letterboxing on #preview-canvas or #preview-img
    const media = [
      previewCard.querySelector("#preview-canvas"),
      previewCard.querySelector("#preview-img"),
    ].find((n) => n && !n.hidden && ((n.naturalWidth || n.width || 0) > 0));
    const mw = media ? media.naturalWidth || media.width || cardRect.width : cardRect.width;
    const mh = media ? media.naturalHeight || media.height || cardRect.height : cardRect.height;
    let drawW = cardRect.width;
    let drawH = cardRect.height;
    let offX = 0;
    let offY = 0;
    if (mw > 0 && mh > 0) {
      const cardRatio = cardRect.width / cardRect.height;
      const mediaRatio = mw / mh;
      if (mediaRatio > cardRatio) {
        drawW = cardRect.width;
        drawH = cardRect.width / mediaRatio;
        offY = (cardRect.height - drawH) / 2;
      } else {
        drawH = cardRect.height;
        drawW = cardRect.height * mediaRatio;
        offX = (cardRect.width - drawW) / 2;
      }
    }
    const nx = Math.min(1, Math.max(0, (unscaledX - offX) / Math.max(1, drawW)));
    const ny = Math.min(1, Math.max(0, (unscaledY - offY) / Math.max(1, drawH)));
    return { x: Number(nx.toFixed(5)), y: Number(ny.toFixed(5)) };
  }

  function effectiveSpeed() {
    return snailMode ? currentSpeed * SNAIL_SPEED_FACTOR : currentSpeed;
  }

  function getPreviewMediaDimensions() {
    if (!previewCard) {
      return { mediaW: 0, mediaH: 0 };
    }
    const media = [
      previewCard.querySelector("#preview-canvas"),
      previewCard.querySelector("#preview-img"),
    ].find((n) => n && !n.hidden && (n.naturalWidth || n.width || 0) > 0);
    return {
      mediaW: media ? media.naturalWidth || media.width || 0 : 0,
      mediaH: media ? media.naturalHeight || media.height || 0 : 0,
    };
  }

  function applyInspectTransform() {
    if (!previewCard) {
      return;
    }
    const zoomed = inspectScale > 1.01;
    const targets = [
      previewCard.querySelector("#preview-img"),
      previewCard.querySelector("#preview-canvas"),
    ].filter(Boolean);
    const cardRect =
      typeof previewCard.getBoundingClientRect === "function"
        ? previewCard.getBoundingClientRect()
        : { width: 360, height: 220 };
    const { mediaW, mediaH } = getPreviewMediaDimensions();
    if (!zoomed) {
      inspectScale = 1.0;
      inspectTx = 0;
      inspectTy = 0;
    } else {
      const { maxX, maxY } = computeImagePanBounds({
        scale: inspectScale,
        containerW: cardRect.width || 360,
        containerH: cardRect.height || 220,
        mediaW,
        mediaH,
      });
      inspectTx = Math.max(-maxX, Math.min(maxX, inspectTx));
      inspectTy = Math.max(-maxY, Math.min(maxY, inspectTy));
    }
    const tx = zoomed
      ? `translate3d(${Math.round(inspectTx)}px, ${Math.round(inspectTy)}px, 0) scale(${inspectScale.toFixed(3)})`
      : "";
    targets.forEach((node) => {
      node.style.transform = tx;
    });
    if (previewCard.classList) {
      previewCard.classList.toggle("is-inspect-mode", zoomed);
    }
    if (previewZoomResetBtn) {
      previewZoomResetBtn.hidden = !zoomed;
      previewZoomResetBtn.textContent = `${Math.round(inspectScale * 100)}% · Reset`;
    }
    previewMinimap.update({
      scale: inspectScale,
      tx: inspectTx,
      ty: inspectTy,
      containerW: cardRect.width || 360,
      containerH: cardRect.height || 220,
      mediaW,
      mediaH,
    });
    if (typeof onViewportZoomChange === "function") {
      onViewportZoomChange(inspectScale);
    }
    syncPreviewSurfaceBar();
  }

  function resetPreviewZoom() {
    inspectScale = 1.0;
    inspectTx = 0;
    inspectTy = 0;
    applyInspectTransform();
  }

  function setCombinedMode(enabled, { persist = true } = {}) {
    combinedMode = Boolean(enabled);
    if (typeof document !== "undefined" && document.body) {
      document.body.classList.toggle("is-combined-remote", Boolean(pointerMode && combinedMode));
    }
    if (settingsCombinedBtn) {
      settingsCombinedBtn.classList.toggle("primary", combinedMode);
      settingsCombinedBtn.setAttribute("aria-pressed", String(combinedMode));
      settingsCombinedBtn.textContent = combinedMode ? t("on", "On") : t("off", "Off");
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        COMBINED_PREF_KEY,
        combinedMode ? "1" : "0"
      );
    }
  }

  function setSnailMode(enabled, { persist = true } = {}) {
    snailMode = Boolean(enabled);
    if (settingsSnailBtn) {
      settingsSnailBtn.classList.toggle("primary", snailMode);
      settingsSnailBtn.setAttribute("aria-pressed", String(snailMode));
      settingsSnailBtn.textContent = snailMode ? `${t("on", "On")} (0.35x)` : t("off", "Off");
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        SNAIL_PREF_KEY,
        snailMode ? "1" : "0"
      );
    }
  }

  function setPalmRejection(enabled, { persist = true } = {}) {
    palmRejection = Boolean(enabled);
    if (settingsPalmBtn) {
      settingsPalmBtn.classList.toggle("primary", palmRejection);
      settingsPalmBtn.setAttribute("aria-pressed", String(palmRejection));
      settingsPalmBtn.textContent = palmRejection ? t("on", "On") : t("off", "Off");
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        PALM_PREF_KEY,
        palmRejection ? "1" : "0"
      );
    }
  }

  function syncDragVisuals() {
    const dragging = dragLocked || tapDragging;
    if (pointerSurface && pointerSurface.classList) {
      pointerSurface.classList.toggle("is-dragging", dragging);
    }
    if (mouseDragBtn && mouseDragBtn.classList) {
      mouseDragBtn.classList.toggle("active", dragLocked);
      mouseDragBtn.setAttribute("aria-pressed", String(dragLocked));
    }
  }

  async function postMouse(endpoint, payload) {
    if (endpoint === "click" && sendWs({ t: "c", button: payload.button || "left" })) {
      setStatus("connected");
      return;
    }
    if (endpoint === "down" && sendWs({ t: "md", button: payload.button || "left" })) {
      setStatus("connected");
      return;
    }
    if (endpoint === "up" && sendWs({ t: "mu", button: payload.button || "left" })) {
      setStatus("connected");
      return;
    }
    if (endpoint === "pinch") {
      const phase = payload.phase || "update";
      const scale = payload.scale !== undefined ? payload.scale : 1.0;
      if (sendWs({ t: "zp", phase, scale })) {
        setStatus("connected");
        return;
      }
      if (postFastMouse) {
        await postFastMouse("pinch", { phase, scale, fast: true });
        return;
      }
    }
    if (endpoint === "move_abs") {
      if (sendWs({ t: "ma", x: payload.x, y: payload.y })) {
        return;
      }
      if (postFastMouse) {
        await postFastMouse("move_abs", { x: payload.x, y: payload.y, fast: true });
        return;
      }
    }
    if (endpoint === "tap_click") {
      if (sendWs({ t: "tc", x: payload.x, y: payload.y, button: payload.button || "left" })) {
        setStatus("connected");
        return;
      }
    }
    if (endpoint === "move") {
      if (sendWs({ t: "m", dx: payload.dx || 0, dy: payload.dy || 0 })) {
        return;
      }
      if (postFastMouse) {
        await postFastMouse("move", { ...payload, q: true, fast: true });
        return;
      }
    }
    if (endpoint === "scroll") {
      const dx = payload.dx || 0;
      const dy = payload.dy || 0;
      if (sendWs({ t: "s", dx, dy })) {
        return;
      }
      if (postFastMouse) {
        await postFastMouse("scroll", { ...payload, dx, dy, q: true, fast: true });
        return;
      }
    }
    await postJson(`/api/mouse/${endpoint}`, payload);
  }

  function pumpVisualLaserHttp(payload) {
    if (laserHttpInFlight) {
      queuedLaserHttpPayload = payload;
      return;
    }
    laserHttpInFlight = true;
    const req = postFastLaser ? postFastLaser(payload) : postJson("/api/annotate", payload);
    Promise.resolve(req)
      .catch(() => {})
      .finally(() => {
        laserHttpInFlight = false;
        if (queuedLaserHttpPayload) {
          const next = queuedLaserHttpPayload;
          queuedLaserHttpPayload = null;
          pumpVisualLaserHttp(next);
        }
      });
  }

  const laserColorsEl = document.getElementById("laser-colors");
  const laserSizesEl = document.getElementById("laser-sizes");
  const getSafeLocalStorage = () => {
    try {
      return typeof localStorage !== "undefined" ? localStorage : null;
    } catch (_) {
      return null;
    }
  };

  let laserColor = safeStorageGet(getSafeLocalStorage(), "slider_laser_color") || "#ef4444";
  let laserSize = Number.parseFloat(safeStorageGet(getSafeLocalStorage(), "slider_laser_size") || "1.0");
  if (!Number.isFinite(laserSize) || laserSize < 0.5 || laserSize > 2.2) laserSize = 1.0;

  function syncLaserTuningUi() {
    if (laserColorsEl) {
      for (const sw of laserColorsEl.querySelectorAll("[data-laser-color]")) {
        const col = sw.getAttribute("data-laser-color");
        sw.style.backgroundColor = col;
        const active = col === laserColor;
        sw.classList.toggle("active", active);
        sw.setAttribute("aria-pressed", String(active));
      }
    }
    if (laserSizesEl) {
      for (const btn of laserSizesEl.querySelectorAll("[data-laser-size]")) {
        const sz = Number.parseFloat(btn.getAttribute("data-laser-size") || "1");
        const active = Math.abs(sz - laserSize) < 0.05;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", String(active));
      }
    }
    if (laserReticle) {
      const px = Math.round(28 * laserSize);
      laserReticle.style.width = `${px}px`;
      laserReticle.style.height = `${px}px`;
      laserReticle.style.margin = `${-px / 2}px 0 0 ${-px / 2}px`;
      laserReticle.style.background = `radial-gradient(circle, #fff5f5 0%, ${laserColor} 38%, rgba(239,68,68,0) 78%)`;
    }
  }
  syncLaserTuningUi();
  if (laserColorsEl) {
    laserColorsEl.addEventListener("click", (e) => {
      const sw = e.target && e.target.closest ? e.target.closest("[data-laser-color]") : null;
      if (!sw) return;
      laserColor = sw.getAttribute("data-laser-color") || "#ef4444";
      safeStorageSet(getSafeLocalStorage(), "slider_laser_color", laserColor);
      syncLaserTuningUi();
    });
  }
  if (laserSizesEl) {
    laserSizesEl.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-laser-size]") : null;
      if (!btn) return;
      const val = Number.parseFloat(btn.getAttribute("data-laser-size") || "1.0");
      if (Number.isFinite(val)) {
        laserSize = val;
        safeStorageSet(getSafeLocalStorage(), "slider_laser_size", String(val));
        syncLaserTuningUi();
      }
    });
  }

  function sendVisualLaser(active, { force = false } = {}) {
    const nextActive = Boolean(active);
    visualLaserActive = nextActive;
    if (laserReticle) {
      laserReticle.hidden = !nextActive;
      if (nextActive) {
        laserReticle.style.left = `${(laserX * 100).toFixed(2)}%`;
        laserReticle.style.top = `${(laserY * 100).toFixed(2)}%`;
      }
    }
    const now = performance.now();
    if (!force && nextActive && now - lastLaserSentAt < 16) {
      return;
    }
    lastLaserSentAt = now;
    const msg = {
      t: "lz",
      active: nextActive,
      x: Number(laserX.toFixed(5)),
      y: Number(laserY.toFixed(5)),
      color: laserColor,
      size: laserSize,
    };
    if (isWsOpen() && sendWs(msg)) {
      return;
    }
    pumpVisualLaserHttp({
      op: "laser",
      active: msg.active,
      x: msg.x,
      y: msg.y,
      color: msg.color,
      size: msg.size,
      fast: true,
    });
  }

  function stopVisualLaser() {
    if (visualLaserActive) {
      sendVisualLaser(false, { force: true });
    }
  }

  function ensureButtonHeld() {
    if (!mouseDownSent) {
      mouseDownSent = true;
      postMouse("down", { button: "left" });
    }
  }

  function endPinchIfActive() {
    if (!pinchActive) {
      return;
    }
    pinchActive = false;
    pendingPinchScale = null;
    postMouse("pinch", { phase: "end", scale: lastPinchScale });
    lastPinchScale = 1.0;
  }

  function releaseDragState({ releaseLock = true } = {}) {
    endPinchIfActive();
    stopVisualLaser();
    if (releaseLock) {
      dragLocked = false;
    }
    tapDragging = false;
    if (mouseDownSent && !dragLocked) {
      mouseDownSent = false;
      postMouse("up", { button: "left" });
    }
    syncDragVisuals();
  }

  function toggleDragLock() {
    haptic();
    if (dragLocked) {
      releaseDragState({ releaseLock: true });
      return;
    }
    dragLocked = true;
    ensureButtonHeld();
    syncDragVisuals();
  }

  function setupPointerAndKeyboard() {
    let activeFingers = 0;
    let maxFingers = 0;
    let primaryTouchId = null;
    let startTime = 0;
    let movedTotal = 0;
    let lastX = 0;
    let lastY = 0;
    let accumDx = 0;
    let accumDy = 0;
    let scrollAccumX = 0;
    let scrollAccumY = 0;
    let twoFingerActive = false;
    let suppressMoveAfterTwoFinger = false;
    let lastCentroidX = 0;
    let lastCentroidY = 0;
    let lastPinchDist = 0;
    let twoFingerPanAccum = 0;
    let twoFingerPinchAccum = 0;
    let twoFingerMode = null;
    let tapDragArmed = false;
    let lastSingleTap = { at: 0, x: 0, y: 0 };
    let flushTimer = null;
    let lastFlushAt = 0;
    let httpMoveInFlight = 0;
    let httpScrollInFlight = 0;
    let httpPinchInFlight = 0;
    let httpPumpTimer = null;

    function resetTwoFingerState() {
      endPinchIfActive();
      twoFingerActive = false;
      twoFingerPanAccum = 0;
      twoFingerPinchAccum = 0;
      twoFingerMode = null;
      lastPinchDist = 0;
      pinchBaseDist = 0;
    }

    function initTwoFingerState(touches) {
      const t0 = touches[0];
      const t1 = touches[1];
      lastCentroidX = (t0.clientX + t1.clientX) / 2;
      lastCentroidY = (t0.clientY + t1.clientY) / 2;
      lastPinchDist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
      pinchBaseDist = Math.max(20, lastPinchDist);
      twoFingerPanAccum = 0;
      twoFingerPinchAccum = 0;
      twoFingerMode = null;
      twoFingerActive = true;
    }

    function resetTouchState() {
      activeFingers = 0;
      maxFingers = 0;
      primaryTouchId = null;
      movedTotal = 0;
      accumDx = 0;
      accumDy = 0;
      scrollAccumX = 0;
      scrollAccumY = 0;
      tapDragArmed = false;
      suppressMoveAfterTwoFinger = false;
      resetTwoFingerState();
      releaseDragState({ releaseLock: true });
      clearTimeout(flushTimer);
      flushTimer = null;
      clearTimeout(httpPumpTimer);
      httpPumpTimer = null;
    }

    function scheduleHttpPump() {
      if (httpPumpTimer !== null) {
        return;
      }
      httpPumpTimer = setTimeout(() => {
        httpPumpTimer = null;
        pumpHttpMouse();
      }, HTTP_PUMP_INTERVAL_MS);
    }

    function pumpHttpMouse() {
      if (isWsOpen()) {
        return;
      }
      const moveDx = Math.round(accumDx);
      const moveDy = Math.round(accumDy);
      if (moveDx !== 0 || moveDy !== 0) {
        if (httpMoveInFlight < MAX_HTTP_IN_FLIGHT) {
          accumDx -= moveDx;
          accumDy -= moveDy;
          httpMoveInFlight += 1;
          postMouse("move", { dx: moveDx, dy: moveDy, q: true }).finally(() => {
            httpMoveInFlight = Math.max(0, httpMoveInFlight - 1);
            if (!isWsOpen() && (Math.round(accumDx) !== 0 || Math.round(accumDy) !== 0)) {
              pumpHttpMouse();
            }
          });
        } else {
          scheduleHttpPump();
        }
      }

      const scrollX = Math.trunc(scrollAccumX);
      const scrollY = Math.trunc(scrollAccumY);
      if (scrollX !== 0 || scrollY !== 0) {
        if (httpScrollInFlight < MAX_HTTP_IN_FLIGHT) {
          scrollAccumX -= scrollX;
          scrollAccumY -= scrollY;
          httpScrollInFlight += 1;
          postMouse("scroll", { dx: scrollX, dy: scrollY, q: true }).finally(() => {
            httpScrollInFlight = Math.max(0, httpScrollInFlight - 1);
            if (!isWsOpen() && (Math.trunc(scrollAccumX) !== 0 || Math.trunc(scrollAccumY) !== 0)) {
              pumpHttpMouse();
            }
          });
        } else {
          scheduleHttpPump();
        }
      }

      if (pendingPinchScale !== null) {
        if (httpPinchInFlight < 1) {
          const nextScale = pendingPinchScale;
          pendingPinchScale = null;
          httpPinchInFlight += 1;
          postMouse("pinch", { phase: "update", scale: nextScale }).finally(() => {
            httpPinchInFlight = Math.max(0, httpPinchInFlight - 1);
            if (!isWsOpen() && pendingPinchScale !== null) {
              pumpHttpMouse();
            }
          });
        } else {
          scheduleHttpPump();
        }
      }
    }

    function flushDeltas() {
      clearTimeout(flushTimer);
      flushTimer = null;
      lastFlushAt = performance.now();
      if (isWsOpen()) {
        const moveDx = Math.round(accumDx);
        const moveDy = Math.round(accumDy);
        if (moveDx !== 0 || moveDy !== 0) {
          if (sendWs({ t: "m", dx: moveDx, dy: moveDy })) {
            accumDx -= moveDx;
            accumDy -= moveDy;
          } else {
            scheduleFlush();
          }
        }

        const scrollX = Math.trunc(scrollAccumX);
        const scrollY = Math.trunc(scrollAccumY);
        if (scrollX !== 0 || scrollY !== 0) {
          if (sendWs({ t: "s", dx: scrollX, dy: scrollY })) {
            scrollAccumX -= scrollX;
            scrollAccumY -= scrollY;
          } else {
            scheduleFlush();
          }
        }

        if (pendingPinchScale !== null) {
          const nextScale = pendingPinchScale;
          if (sendWs({ t: "zp", phase: "update", scale: nextScale })) {
            pendingPinchScale = null;
          } else {
            scheduleFlush();
          }
        }
        return;
      }
      pumpHttpMouse();
    }

    function scheduleFlush() {
      const elapsed = performance.now() - lastFlushAt;
      if (elapsed >= 12) {
        flushDeltas();
        return;
      }
      if (flushTimer === null) {
        flushTimer = setTimeout(flushDeltas, Math.max(4, 12 - elapsed));
      }
    }

    function handleTwoFingerMove(touches, { localViewportZoom = false } = {}) {
      if (!twoFingerActive) {
        initTwoFingerState(touches);
        return;
      }
      const t0 = touches[0];
      const t1 = touches[1];
      const cx = (t0.clientX + t1.clientX) / 2;
      const cy = (t0.clientY + t1.clientY) / 2;
      const dist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
      const panDx = cx - lastCentroidX;
      const panDy = cy - lastCentroidY;
      const pinchDelta = dist - lastPinchDist;
      lastCentroidX = cx;
      lastCentroidY = cy;
      lastPinchDist = dist;

      const panDist = Math.hypot(panDx, panDy);
      movedTotal += panDist + Math.abs(pinchDelta);

      if (twoFingerMode === null) {
        twoFingerPanAccum += panDist;
        twoFingerPinchAccum += Math.abs(pinchDelta);
        twoFingerMode = classifyTwoFingerGesture(twoFingerPanAccum, twoFingerPinchAccum);
        if (twoFingerMode === "zoom" && !localViewportZoom && !pinchActive) {
          pinchBaseDist = Math.max(20, dist - pinchDelta);
          pinchActive = true;
          lastPinchScale = 1.0;
          postMouse("pinch", { phase: "begin", scale: 1.0 });
        }
      }

      if (localViewportZoom) {
        if (twoFingerMode === "zoom") {
          const factor = dist / Math.max(20, dist - pinchDelta);
          inspectScale = Math.min(4.0, Math.max(1.0, inspectScale * factor));
          inspectTx += panDx;
          inspectTy += panDy;
          applyInspectTransform();
          return;
        }
        if (twoFingerMode === "scroll" && inspectScale > 1.01 && pointerInputMode !== "direct") {
          inspectTx += panDx;
          inspectTy += panDy;
          applyInspectTransform();
          return;
        }
      }

      if (twoFingerMode === "zoom" && pinchActive) {
        const scale = Number(
          Math.min(5.0, Math.max(0.2, dist / Math.max(20, pinchBaseDist))).toFixed(3)
        );
        lastPinchScale = scale;
        pendingPinchScale = scale;
      } else if (twoFingerMode === "scroll") {
        const delta = computeScrollDelta(panDx, panDy, scrollMode, effectiveSpeed());
        scrollAccumX += delta.dx;
        scrollAccumY += delta.dy;
      }
      scheduleFlush();
    }

    function attachDesktopMouseSurface(surfaceEl, { isPreviewOverlay = false } = {}) {
      if (!surfaceEl) {
        return;
      }
      let mouseActive = false;
      let mouseDownSent = false;
      let mouseMoved = 0;
      let prevMx = 0;
      let prevMy = 0;
      let mouseDragged = false;
      let lastDesktopHoverAt = 0;

      const isVmDirectDesktop = () =>
        Boolean(isPreviewOverlay && pointerMode && !isTouchDevice() && !isHostClient);

      surfaceEl.addEventListener("mousedown", (e) => {
        if (!canUseTouchPointer() || isTouchDevice()) {
          return;
        }
        if (isPreviewOverlay && (!pointerMode || (e.target && e.target.closest && e.target.closest("button")))) {
          return;
        }
        if (isVmDirectDesktop()) {
          const norm = clientPointToPreviewNorm(e.clientX, e.clientY);
          if (e.button === 2) {
            e.preventDefault();
            if (norm) postMouse("tap_click", { x: norm.x, y: norm.y, button: "right" });
            else postMouse("click", { button: "right" });
            return;
          }
          if (e.button === 1) {
            e.preventDefault();
            if (norm) postMouse("tap_click", { x: norm.x, y: norm.y, button: "middle" });
            else postMouse("click", { button: "middle" });
            return;
          }
          if (e.button !== 0) {
            return;
          }
          e.preventDefault();
          if (onTouchEnsureWs) {
            onTouchEnsureWs();
          }
          if (norm) {
            postMouse("move_abs", norm);
          }
          mouseActive = true;
          mouseDownSent = false;
          mouseMoved = 0;
          mouseDragged = false;
          prevMx = e.clientX;
          prevMy = e.clientY;
          return;
        }
        if (e.button === 2) {
          e.preventDefault();
          postMouse("click", { button: "right" });
          return;
        }
        if (e.button === 1) {
          e.preventDefault();
          postMouse("click", { button: "middle" });
          return;
        }
        if (e.button !== 0) {
          return;
        }
        e.preventDefault();
        if (onTouchEnsureWs) {
          onTouchEnsureWs();
        }
        mouseActive = true;
        mouseDownSent = false;
        mouseMoved = 0;
        mouseDragged = false;
        prevMx = e.clientX;
        prevMy = e.clientY;
      });

      surfaceEl.addEventListener("mousemove", (e) => {
        if (isVmDirectDesktop()) {
          const norm = clientPointToPreviewNorm(e.clientX, e.clientY);
          const now = performance.now();
          if (mouseActive) {
            const dx = e.clientX - prevMx;
            const dy = e.clientY - prevMy;
            prevMx = e.clientX;
            prevMy = e.clientY;
            mouseMoved += Math.hypot(dx, dy);
            if (!mouseDownSent && mouseMoved >= 4) {
              mouseDownSent = true;
              mouseDragged = true;
              postMouse("down", { button: "left" });
            }
            if (norm && now - lastDesktopHoverAt >= 18) {
              lastDesktopHoverAt = now;
              postMouse("move_abs", norm);
            }
            return;
          }
          // VM-style hover: direct cursor sync over preview without needing to hold click
          if (norm && now - lastDesktopHoverAt >= 24) {
            lastDesktopHoverAt = now;
            postMouse("move_abs", norm);
          }
          return;
        }
        if (!mouseActive) {
          return;
        }
        const dx = e.clientX - prevMx;
        const dy = e.clientY - prevMy;
        prevMx = e.clientX;
        prevMy = e.clientY;
        mouseMoved += Math.hypot(dx, dy);
        if (mouseMoved >= 4) {
          mouseDragged = true;
        }
        const spd = effectiveSpeed();
        accumDx += dx * spd;
        accumDy += dy * spd;
        scheduleFlush();
      });

      const endDesktopMouse = (e) => {
        if (!mouseActive) {
          return;
        }
        mouseActive = false;
        if (isVmDirectDesktop()) {
          if (mouseDownSent) {
            mouseDownSent = false;
            postMouse("up", { button: "left" });
          } else if (!mouseDragged && mouseMoved < 6) {
            const norm = e ? clientPointToPreviewNorm(e.clientX, e.clientY) : null;
            if (norm) postMouse("tap_click", { x: norm.x, y: norm.y, button: "left" });
            else postMouse("click", { button: "left" });
          }
          return;
        }
        flushDeltas();
        if (!mouseDragged && mouseMoved < 6) {
          postMouse("click", { button: "left" });
        }
      };
      surfaceEl.addEventListener("mouseup", endDesktopMouse);
      surfaceEl.addEventListener("mouseleave", endDesktopMouse);
      surfaceEl.addEventListener("contextmenu", (e) => {
        if (canUseTouchPointer() && !isTouchDevice() && (!isPreviewOverlay || pointerMode)) {
          e.preventDefault();
        }
      });
      surfaceEl.addEventListener(
        "wheel",
        (e) => {
          if (!canUseTouchPointer() || (isPreviewOverlay && !pointerMode)) {
            return;
          }
          e.preventDefault();
          if (isPreviewOverlay && (e.ctrlKey || e.metaKey)) {
            const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
            inspectScale = Math.min(4.0, Math.max(1.0, inspectScale * factor));
            applyInspectTransform();
            return;
          }
          if (isPreviewOverlay && inspectScale > 1.01) {
            inspectTx -= e.deltaX || 0;
            inspectTy -= e.deltaY || 0;
            applyInspectTransform();
            return;
          }
          const dir = scrollMode === "regular" ? -1 : 1;
          scrollAccumX += (-(e.deltaX || 0) * dir) / 30;
          scrollAccumY += ((e.deltaY || 0) * dir) / 30;
          scheduleFlush();
        },
        { passive: false }
      );
    }

    function attachTouchSurface(surfaceEl, { isPreviewOverlay = false } = {}) {
      if (!surfaceEl) {
        return;
      }
      let palmRejected = false;
      let deadzonePassed = false;
      let ignoredButtonTouch = false;
      let directSecondTap = false;
      let directHoldTimer = null;
      let directStartNorm = null;

      const clearDirectHoldTimer = () => {
        if (directHoldTimer !== null) {
          clearTimeout(directHoldTimer);
          directHoldTimer = null;
        }
      };

      surfaceEl.addEventListener(
        "touchstart",
        (e) => {
          if (isPreviewOverlay && !pointerMode) {
            return;
          }
          if (
            isPreviewOverlay &&
            e.target &&
            typeof e.target.closest === "function" &&
            (e.target.closest("button") || e.target.closest(".zoom-minimap"))
          ) {
            ignoredButtonTouch = true;
            return;
          }
          ignoredButtonTouch = false;
          e.preventDefault();
          if (onTouchEnsureWs) {
            onTouchEnsureWs();
          }
          const rect =
            palmRejection && typeof surfaceEl.getBoundingClientRect === "function"
              ? surfaceEl.getBoundingClientRect()
              : null;
          if (e.touches.length === 1 && palmRejection && isPalmContact(e.touches[0], rect)) {
            palmRejected = true;
            return;
          }
          palmRejected = false;
          deadzonePassed = false;
          clearDirectHoldTimer();
          directSecondTap = false;
          directStartNorm = null;
          activeFingers = e.touches.length;
          maxFingers = Math.max(maxFingers, activeFingers);
          if (activeFingers === 1) {
            const now = Date.now();
            const t0 = e.touches[0];
            startTime = now;
            movedTotal = 0;
            suppressMoveAfterTwoFinger = false;
            resetTwoFingerState();
            const useDirect = isPreviewOverlay && pointerInputMode === "direct";
            if (useDirect) {
              directStartNorm = clientPointToPreviewNorm(t0.clientX, t0.clientY);
              if (
                !dragLocked &&
                lastSingleTap.at &&
                now - lastSingleTap.at <= DIRECT_DOUBLE_TAP_MS &&
                Math.hypot(t0.clientX - lastSingleTap.x, t0.clientY - lastSingleTap.y) <=
                  DOUBLE_TAP_MAX_DIST_PX
              ) {
                directSecondTap = true;
                lastSingleTap = { at: 0, x: 0, y: 0 };
                directHoldTimer = setTimeout(() => {
                  directHoldTimer = null;
                  if (directSecondTap && !tapDragging && activeFingers === 1 && directStartNorm) {
                    directSecondTap = false;
                    tapDragging = true;
                    haptic();
                    postMouse("move_abs", directStartNorm);
                    ensureButtonHeld();
                    syncDragVisuals();
                  }
                }, DIRECT_HOLD_DRAG_MS);
              }
              tapDragArmed = false;
            } else if (!dragLocked && isDoubleTapCandidate(lastSingleTap, t0.clientX, t0.clientY, now)) {
              tapDragArmed = true;
              lastSingleTap = { at: 0, x: 0, y: 0 };
            } else {
              tapDragArmed = false;
            }
          } else if (activeFingers >= 2) {
            tapDragArmed = false;
            directSecondTap = false;
            clearDirectHoldTimer();
            suppressMoveAfterTwoFinger = true;
            if (tapDragging) {
              releaseDragState({ releaseLock: false });
            }
            initTwoFingerState(e.touches);
          }
          primaryTouchId = e.touches[0].identifier;
          lastX = e.touches[0].clientX;
          lastY = e.touches[0].clientY;
        },
        { passive: false }
      );

      surfaceEl.addEventListener(
        "touchmove",
        (e) => {
          if (isPreviewOverlay && !pointerMode) {
            return;
          }
          if (ignoredButtonTouch) {
            return;
          }
          if (palmRejected) {
            return;
          }
          e.preventDefault();
          if (e.touches.length === 0) {
            return;
          }
          if (e.touches.length >= 2) {
            clearDirectHoldTimer();
            handleTwoFingerMove(e.touches, { localViewportZoom: isPreviewOverlay });
            return;
          }
          if (twoFingerActive) {
            resetTwoFingerState();
          }
          if (suppressMoveAfterTwoFinger) {
            return;
          }
          const t0 =
            Array.from(e.touches).find((item) => item.identifier === primaryTouchId) || e.touches[0];
          if (t0.identifier !== primaryTouchId) {
            primaryTouchId = t0.identifier;
            lastX = t0.clientX;
            lastY = t0.clientY;
            return;
          }
          const curX = t0.clientX;
          const curY = t0.clientY;
          const rawDx = curX - lastX;
          const rawDy = curY - lastY;
          lastX = curX;
          lastY = curY;
          movedTotal += Math.hypot(rawDx, rawDy);
          if (!deadzonePassed) {
            if (movedTotal < INITIAL_MOVE_DEADZONE_PX) {
              return;
            }
            deadzonePassed = true;
          }

          const useDirect = isPreviewOverlay && pointerInputMode === "direct";
          if (useDirect) {
            if (directSecondTap && !tapDragging && movedTotal >= DIRECT_MOVE_DRAG_PX) {
              clearDirectHoldTimer();
              directSecondTap = false;
              tapDragging = true;
              haptic();
              if (directStartNorm) {
                postMouse("move_abs", directStartNorm);
              }
              ensureButtonHeld();
              syncDragVisuals();
            }
            if (tapDragging || dragLocked) {
              const norm = clientPointToPreviewNorm(curX, curY);
              if (norm) {
                postMouse("move_abs", norm);
              }
              return;
            }
            if (inspectScale > 1.02) {
              inspectTx += rawDx;
              inspectTy += rawDy;
              applyInspectTransform();
              return;
            }
            return;
          }

          if (tapDragArmed && !tapDragging && movedTotal >= 5) {
            tapDragArmed = false;
            tapDragging = true;
            haptic();
            ensureButtonHeld();
            syncDragVisuals();
          }

          const spd = effectiveSpeed();
          accumDx += rawDx * spd;
          accumDy += rawDy * spd;
          scheduleFlush();
        },
        { passive: false }
      );

      surfaceEl.addEventListener(
        "touchend",
        (e) => {
          if (isPreviewOverlay && !pointerMode) {
            return;
          }
          if (ignoredButtonTouch) {
            if (e.touches.length === 0) {
              ignoredButtonTouch = false;
            }
            return;
          }
          if (palmRejected) {
            if (e.touches.length === 0) {
              palmRejected = false;
            }
            return;
          }
          e.preventDefault();
          clearDirectHoldTimer();
          flushDeltas();
          if (e.touches.length === 0) {
            const elapsed = Date.now() - startTime;
            const useDirect = isPreviewOverlay && pointerInputMode === "direct";
            if (tapDragging) {
              releaseDragState({ releaseLock: false });
              lastSingleTap = { at: 0, x: 0, y: 0 };
            } else if (useDirect && directSecondTap && elapsed < DIRECT_HOLD_DRAG_MS && movedTotal < DIRECT_MOVE_DRAG_PX) {
              // Quick double-tap in Direct Touch mode -> Right-click at tapped coordinate
              haptic();
              const norm = directStartNorm || clientPointToPreviewNorm(lastX, lastY);
              if (norm) {
                postMouse("tap_click", { x: norm.x, y: norm.y, button: "right" });
              } else {
                postMouse("click", { button: "right" });
              }
              lastSingleTap = { at: 0, x: 0, y: 0 };
            } else if (elapsed < 260 && movedTotal < 12) {
              haptic();
              const isRight = maxFingers >= 2;
              if (dragLocked && !isRight) {
                releaseDragState({ releaseLock: true });
              } else if (useDirect) {
                const norm = directStartNorm || clientPointToPreviewNorm(lastX, lastY);
                if (norm) {
                  postMouse("tap_click", { x: norm.x, y: norm.y, button: isRight ? "right" : "left" });
                } else {
                  postMouse("click", { button: isRight ? "right" : "left" });
                }
              } else {
                postMouse("click", { button: isRight ? "right" : "left" });
              }
              if (!isRight && !tapDragArmed && !directSecondTap) {
                lastSingleTap = { at: Date.now(), x: lastX, y: lastY };
              } else {
                lastSingleTap = { at: 0, x: 0, y: 0 };
              }
            } else {
              lastSingleTap = { at: 0, x: 0, y: 0 };
            }
            tapDragArmed = false;
            directSecondTap = false;
            directStartNorm = null;
            suppressMoveAfterTwoFinger = false;
            resetTwoFingerState();
            activeFingers = 0;
            maxFingers = 0;
            primaryTouchId = null;
          } else {
            if (e.touches.length < 2) {
              resetTwoFingerState();
            }
            primaryTouchId = e.touches[0].identifier;
            lastX = e.touches[0].clientX;
            lastY = e.touches[0].clientY;
          }
        },
        { passive: false }
      );

      surfaceEl.addEventListener("touchcancel", resetTouchState);
    }

    function attachLaserOnlySurface(surfaceEl) {
      if (!surfaceEl) {
        return;
      }
      let laserTouchId = null;
      let prevLx = 0;
      let prevLy = 0;
      let laserRect = { width: 320, height: 320 };

      surfaceEl.addEventListener(
        "touchstart",
        (e) => {
          e.preventDefault();
          if (onTouchEnsureWs) {
            onTouchEnsureWs();
          }
          if (e.touches.length === 0) {
            return;
          }
          if (typeof surfaceEl.getBoundingClientRect === "function") {
            laserRect = surfaceEl.getBoundingClientRect() || laserRect;
          }
          const t = e.touches[0];
          laserTouchId = t.identifier;
          prevLx = t.clientX;
          prevLy = t.clientY;
          sendVisualLaser(true, { force: true });
        },
        { passive: false }
      );

      surfaceEl.addEventListener(
        "touchmove",
        (e) => {
          e.preventDefault();
          if (e.touches.length === 0) {
            return;
          }
          const t =
            Array.from(e.touches).find((item) => item.identifier === laserTouchId) || e.touches[0];
          if (t.identifier !== laserTouchId) {
            laserTouchId = t.identifier;
            prevLx = t.clientX;
            prevLy = t.clientY;
            return;
          }
          const dx = t.clientX - prevLx;
          const dy = t.clientY - prevLy;
          prevLx = t.clientX;
          prevLy = t.clientY;
          const w = Math.max(140, laserRect.width || 320);
          const h = Math.max(140, laserRect.height || 320);
          const normScale = Math.min(w, h);
          const spd = effectiveSpeed();
          laserX = Math.min(1, Math.max(0, laserX + (dx / normScale) * spd));
          laserY = Math.min(1, Math.max(0, laserY + (dy / normScale) * spd));
          sendVisualLaser(true);
        },
        { passive: false }
      );

      const finishLaser = (e) => {
        if (e && typeof e.preventDefault === "function") {
          e.preventDefault();
        }
        if (!e || !e.touches || e.touches.length === 0) {
          laserTouchId = null;
          stopVisualLaser();
        }
      };
      surfaceEl.addEventListener("touchend", finishLaser, { passive: false });
      surfaceEl.addEventListener("touchcancel", finishLaser);

      // Also support stylus/pen and mouse dragging on tablets / touchscreen laptops
      let laserPointerId = null;
      surfaceEl.addEventListener("pointerdown", (e) => {
        if (e.pointerType === "touch" || (e.pointerType === "mouse" && e.button !== 0)) {
          return;
        }
        if (typeof e.preventDefault === "function") {
          e.preventDefault();
        }
        if (onTouchEnsureWs) {
          onTouchEnsureWs();
        }
        if (typeof surfaceEl.getBoundingClientRect === "function") {
          laserRect = surfaceEl.getBoundingClientRect() || laserRect;
        }
        laserPointerId = e.pointerId;
        prevLx = e.clientX;
        prevLy = e.clientY;
        if (typeof surfaceEl.setPointerCapture === "function") {
          try {
            surfaceEl.setPointerCapture(e.pointerId);
          } catch (_) {}
        }
        sendVisualLaser(true, { force: true });
      });
      surfaceEl.addEventListener("pointermove", (e) => {
        if (e.pointerType === "touch" || laserPointerId === null || e.pointerId !== laserPointerId) {
          return;
        }
        if (typeof e.preventDefault === "function") {
          e.preventDefault();
        }
        const dx = e.clientX - prevLx;
        const dy = e.clientY - prevLy;
        prevLx = e.clientX;
        prevLy = e.clientY;
        const w = Math.max(140, laserRect.width || 320);
        const h = Math.max(140, laserRect.height || 320);
        const normScale = Math.min(w, h);
        const spd = effectiveSpeed();
        laserX = Math.min(1, Math.max(0, laserX + (dx / normScale) * spd));
        laserY = Math.min(1, Math.max(0, laserY + (dy / normScale) * spd));
        sendVisualLaser(true);
      });
      const finishPointerLaser = (e) => {
        if (e && e.pointerType === "touch") {
          return;
        }
        if (laserPointerId !== null && (!e || e.pointerId === laserPointerId)) {
          laserPointerId = null;
          stopVisualLaser();
        }
      };
      surfaceEl.addEventListener("pointerup", finishPointerLaser);
      surfaceEl.addEventListener("pointercancel", finishPointerLaser);
    }

    attachTouchSurface(pointerSurface);
    attachTouchSurface(previewCard, { isPreviewOverlay: true });
    attachDesktopMouseSurface(pointerSurface);
    attachDesktopMouseSurface(previewCard, { isPreviewOverlay: true });
    attachLaserOnlySurface(laserSurface);
    if (previewZoomResetBtn) {
      previewZoomResetBtn.addEventListener("click", () => {
        haptic();
        resetPreviewZoom();
      });
    }
    if (settingsCombinedBtn) {
      settingsCombinedBtn.addEventListener("click", () => setCombinedMode(!combinedMode));
    }
    if (pointerModeTrackpadBtn) {
      pointerModeTrackpadBtn.addEventListener("click", () => setPointerInputMode("trackpad"));
    }
    if (pointerModeDirectBtn) {
      pointerModeDirectBtn.addEventListener("click", () => setPointerInputMode("direct"));
    }
    if (settingsSnailBtn) {
      settingsSnailBtn.addEventListener("click", () => setSnailMode(!snailMode));
    }
    if (settingsPalmBtn) {
      settingsPalmBtn.addEventListener("click", () => setPalmRejection(!palmRejection));
    }
    window.addEventListener("slider:localechange", () => {
      setMouseButtonsVisible(mouseBtnsVisible, { persist: false });
      setCombinedMode(combinedMode, { persist: false });
      setSnailMode(snailMode, { persist: false });
      setPalmRejection(palmRejection, { persist: false });
    });
    window.addEventListener("blur", resetTouchState);

    if (laserModal) {
      const laserSheet = laserModal.querySelector(".modal-sheet");
      let sheetStartX = null;
      let sheetStartY = null;
      let sheetPointerId = null;
      let allowLaserSwipeUp = false;

      let sheetTouchId = null;
      const resetLaserSheetDrag = () => {
        sheetStartX = null;
        sheetStartY = null;
        sheetPointerId = null;
        sheetTouchId = null;
        allowLaserSwipeUp = false;
        if (laserSheet) {
          laserSheet.style.transform = "";
          laserSheet.style.transition = "";
        }
      };

      const startLaserDrag = (clientX, clientY, target, isMouse) => {
        if (
          target instanceof HTMLElement &&
          (target.closest("#laser-surface") || target.closest("input, select, button"))
        ) {
          allowLaserSwipeUp = false;
          return false;
        }
        if (
          isMouse &&
          target instanceof HTMLElement &&
          !target.closest(".drawer-handle, .modal-header")
        ) {
          allowLaserSwipeUp = false;
          return false;
        }
        sheetStartX = clientX;
        sheetStartY = clientY;
        allowLaserSwipeUp = true;
        return true;
      };

      const moveLaserDrag = (clientX, clientY, e) => {
        if (!allowLaserSwipeUp || sheetStartX === null || sheetStartY === null) {
          return;
        }
        const dx = clientX - sheetStartX;
        const dy = clientY - sheetStartY;
        if (dy < -8 && -dy > Math.abs(dx) * 1.1) {
          if (e.cancelable) e.preventDefault();
          if (laserSheet) {
            laserSheet.style.transition = "none";
            laserSheet.style.transform = `translateY(${Math.max(dy * 0.55, -180)}px)`;
          }
        }
      };

      const endLaserDrag = (clientX, clientY) => {
        if (sheetStartX === null || sheetStartY === null) {
          return;
        }
        const dx = clientX - sheetStartX;
        const dy = clientY - sheetStartY;
        const shouldClose = allowLaserSwipeUp && dy < -45 && -dy > Math.abs(dx) * 1.15;
        if (shouldClose) {
          sheetStartX = null;
          sheetStartY = null;
          sheetPointerId = null;
          sheetTouchId = null;
          allowLaserSwipeUp = false;
          haptic();
          stopVisualLaser();
          closeModal(laserModal, { fromDrag: true });
        } else {
          resetLaserSheetDrag();
        }
      };

      laserModal.addEventListener(
        "touchstart",
        (e) => {
          if (!e.touches || e.touches.length !== 1 || sheetTouchId !== null) return;
          const touch = e.touches[0];
          if (startLaserDrag(touch.clientX, touch.clientY, e.target, false)) {
            sheetTouchId = touch.identifier;
          }
        },
        { passive: true }
      );
      laserModal.addEventListener(
        "touchmove",
        (e) => {
          if (sheetTouchId === null || !e.touches) return;
          const touch = Array.from(e.touches).find((t) => t.identifier === sheetTouchId);
          if (touch) moveLaserDrag(touch.clientX, touch.clientY, e);
        },
        { passive: false }
      );
      laserModal.addEventListener(
        "touchend",
        (e) => {
          if (sheetTouchId === null || !e.changedTouches) return;
          const touch = Array.from(e.changedTouches).find((t) => t.identifier === sheetTouchId);
          if (touch) endLaserDrag(touch.clientX, touch.clientY);
        },
        { passive: true }
      );
      laserModal.addEventListener("touchcancel", resetLaserSheetDrag, { passive: true });

      laserModal.addEventListener("pointerdown", (e) => {
        if (e.pointerType !== "mouse" || e.button !== 0 || sheetPointerId !== null) {
          return;
        }
        if (startLaserDrag(e.clientX, e.clientY, e.target, true)) {
          sheetPointerId = e.pointerId;
        }
      });

      laserModal.addEventListener("pointermove", (e) => {
        if (e.pointerType === "mouse" && e.pointerId === sheetPointerId) {
          moveLaserDrag(e.clientX, e.clientY, e);
        }
      });

      laserModal.addEventListener("pointerup", (e) => {
        if (e.pointerType === "mouse" && e.pointerId === sheetPointerId) {
          endLaserDrag(e.clientX, e.clientY);
        }
      });

      laserModal.addEventListener("pointercancel", (e) => {
        if (e.pointerType === "mouse" && e.pointerId === sheetPointerId) {
          resetLaserSheetDrag();
        }
      });
    }

    if (mouseBtnsToggleBtn) {
      mouseBtnsToggleBtn.addEventListener("click", () => {
        haptic();
        setMouseButtonsVisible(!mouseBtnsVisible, { persist: true });
      });
    }
    mouseLeftBtn.addEventListener("click", () => {
      haptic();
      if (dragLocked) {
        releaseDragState({ releaseLock: true });
        return;
      }
      postMouse("click", { button: "left" });
    });
    if (mouseDragBtn) {
      mouseDragBtn.addEventListener("click", toggleDragLock);
    }
    mouseMidBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "middle" });
    });
    mouseRightBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "right" });
    });
    let speedAdjustTimer = null;
    pointerSpeedInput.addEventListener("input", () => {
      setPointerSpeed(pointerSpeedInput.value, { persist: true });
      const bar = pointerSpeedInput.closest ? pointerSpeedInput.closest(".speed-bar") : null;
      if (bar && bar.classList) {
        bar.classList.add("is-adjusting");
        clearTimeout(speedAdjustTimer);
        speedAdjustTimer = setTimeout(() => bar.classList.remove("is-adjusting"), 220);
      }
    });
    scrollNaturalBtn.addEventListener("click", () => setScrollMode("natural"));
    scrollRegularBtn.addEventListener("click", () => setScrollMode("regular"));

    let lastKbdVal = "";
    let isComposing = false;
    let lastEmptyBkspAt = 0;

    function syncModifierUi() {
      if (!kbdModsEl) {
        return;
      }
      kbdModsEl.querySelectorAll("[data-kbd-mod]").forEach((btn) => {
        const mod = btn.getAttribute("data-kbd-mod");
        const active = Boolean(mod && activeModifiers.has(mod));
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }

    function clearModifiers() {
      if (activeModifiers.size > 0) {
        activeModifiers.clear();
        syncModifierUi();
      }
    }

    function sendKeyCombo(keys) {
      haptic();
      const merged = [...activeModifiers, ...keys.filter((k) => !activeModifiers.has(k))];
      postKeyboard("key", { keys: merged });
      clearModifiers();
    }

    function flushKbdDiff() {
      const nextVal = kbdInput.value;
      if (nextVal === lastKbdVal) {
        return;
      }
      const prevChars = Array.from(lastKbdVal);
      const nextChars = Array.from(nextVal);
      let p = 0;
      const minLen = Math.min(prevChars.length, nextChars.length);
      while (p < minLen && prevChars[p] === nextChars[p]) {
        p += 1;
      }
      const deleted = prevChars.length - p;
      const added = nextChars.slice(p).join("");
      if (activeModifiers.size > 0 && added) {
        const keyChar = Array.from(added)[0];
        const keyName = keyChar === " " ? "space" : keyChar.toLowerCase();
        sendKeyCombo([keyName]);
        kbdInput.value = prevChars.slice(0, p).join("");
        lastKbdVal = kbdInput.value;
        return;
      }
      lastKbdVal = nextVal;
      for (let i = 0; i < deleted; i += 1) {
        postKeyboard("key", { keys: ["backspace"] });
      }
      if (added) {
        postKeyboard("type", { text: added });
      }
      if (nextChars.length > 48 && !isComposing) {
        kbdInput.value = "";
        lastKbdVal = "";
      }
    }

    function setKeyboardOpen(open) {
      kbdDrawer.style.transform = "";
      kbdDrawer.style.opacity = "";
      kbdDrawer.style.transition = "";
      kbdDrawer.hidden = !open;
      if (pointerPanel && pointerPanel.classList) {
        pointerPanel.classList.toggle("has-kbd-open", open);
      }
      kbdToggleBtn.classList.toggle("active", open);
      kbdToggleBtn.setAttribute("aria-pressed", String(open));
      if (open) {
        kbdInput.focus();
      } else {
        clearModifiers();
        kbdInput.blur();
      }
    }

    // Swipe-down-to-close on the keyboard drawer (hybrid touch + desktop mouse handle)
    if (kbdDrawer) {
      let kbdDragStartX = null;
      let kbdDragStartY = null;
      let kbdDragStartAt = 0;
      let kbdDragPointerId = null;
      let kbdDragTouchId = null;
      let kbdDragging = false;
      const resetKbdDrag = () => {
        kbdDragStartX = null;
        kbdDragStartY = null;
        kbdDragPointerId = null;
        kbdDragTouchId = null;
        kbdDragging = false;
        kbdDrawer.style.transition = "transform 160ms ease, opacity 160ms ease";
        kbdDrawer.style.transform = "";
        kbdDrawer.style.opacity = "";
      };
      const startKbdDrag = (clientX, clientY, target, isMouse) => {
        if (isMouse) {
          if (!(target instanceof HTMLElement) || !target.closest("#kbd-drag-handle")) {
            return false;
          }
        } else if (
          target instanceof HTMLElement &&
          target.closest("#kbd-input, .kbd-shortcuts") &&
          !target.closest("#kbd-drag-handle")
        ) {
          return false;
        }
        kbdDragStartX = clientX;
        kbdDragStartY = clientY;
        kbdDragStartAt = Date.now();
        kbdDragging = false;
        return true;
      };
      const moveKbdDrag = (clientX, clientY, e) => {
        if (kbdDragStartX === null || kbdDragStartY === null) return;
        const dx = clientX - kbdDragStartX;
        const dy = clientY - kbdDragStartY;
        if (!kbdDragging) {
          if (dy > 10 && dy > Math.abs(dx) * 1.15) {
            kbdDragging = true;
          } else if (Math.abs(dx) > 14 || dy < -10) {
            kbdDragStartX = null;
            kbdDragStartY = null;
            kbdDragPointerId = null;
            kbdDragTouchId = null;
            return;
          }
        }
        if (kbdDragging) {
          if (e.cancelable) e.preventDefault();
          const offset = Math.max(0, Math.min(220, dy));
          kbdDrawer.style.transition = "none";
          kbdDrawer.style.transform = `translateY(${offset}px)`;
          kbdDrawer.style.opacity = String(Math.max(0.25, 1 - offset / 180));
        }
      };
      const endKbdDrag = (clientY) => {
        if (!kbdDragging || kbdDragStartY === null) {
          kbdDragStartX = null;
          kbdDragStartY = null;
          kbdDragPointerId = null;
          kbdDragTouchId = null;
          kbdDragging = false;
          return;
        }
        const dy = clientY - kbdDragStartY;
        const dt = Math.max(1, Date.now() - kbdDragStartAt);
        const velocity = dy / dt;
        kbdDragStartX = null;
        kbdDragStartY = null;
        kbdDragPointerId = null;
        kbdDragTouchId = null;
        kbdDragging = false;
        if (dy > 48 || (dy > 24 && velocity > 0.35)) {
          haptic();
          kbdDrawer.style.transition = "transform 150ms ease, opacity 150ms ease";
          kbdDrawer.style.transform = "translateY(140px)";
          kbdDrawer.style.opacity = "0";
          setTimeout(() => setKeyboardOpen(false), 140);
        } else {
          resetKbdDrag();
        }
      };

      kbdDrawer.addEventListener(
        "touchstart",
        (e) => {
          if (!e.touches || e.touches.length !== 1 || kbdDragTouchId !== null) return;
          const touch = e.touches[0];
          if (startKbdDrag(touch.clientX, touch.clientY, e.target, false)) {
            kbdDragTouchId = touch.identifier;
          }
        },
        { passive: true }
      );
      kbdDrawer.addEventListener(
        "touchmove",
        (e) => {
          if (kbdDragTouchId === null || !e.touches) return;
          const touch = Array.from(e.touches).find((t) => t.identifier === kbdDragTouchId);
          if (touch) moveKbdDrag(touch.clientX, touch.clientY, e);
        },
        { passive: false }
      );
      kbdDrawer.addEventListener(
        "touchend",
        (e) => {
          if (kbdDragTouchId === null || !e.changedTouches) return;
          const touch = Array.from(e.changedTouches).find((t) => t.identifier === kbdDragTouchId);
          if (touch) endKbdDrag(touch.clientY);
        },
        { passive: true }
      );
      kbdDrawer.addEventListener("touchcancel", resetKbdDrag, { passive: true });

      kbdDrawer.addEventListener("pointerdown", (e) => {
        if (e.pointerType !== "mouse" || e.button !== 0 || kbdDragPointerId !== null) return;
        if (startKbdDrag(e.clientX, e.clientY, e.target, true)) {
          kbdDragPointerId = e.pointerId;
          if (typeof kbdDrawer.setPointerCapture === "function") {
            try {
              kbdDrawer.setPointerCapture(e.pointerId);
            } catch (_) {}
          }
        }
      });
      kbdDrawer.addEventListener("pointermove", (e) => {
        if (e.pointerType === "mouse" && e.pointerId === kbdDragPointerId) {
          moveKbdDrag(e.clientX, e.clientY, e);
        }
      });
      kbdDrawer.addEventListener("pointerup", (e) => {
        if (e.pointerType !== "mouse" || e.pointerId !== kbdDragPointerId) return;
        if (typeof kbdDrawer.releasePointerCapture === "function") {
          try {
            kbdDrawer.releasePointerCapture(e.pointerId);
          } catch (_) {}
        }
        endKbdDrag(e.clientY);
      });
      kbdDrawer.addEventListener("pointercancel", (e) => {
        if (e.pointerType === "mouse" && e.pointerId === kbdDragPointerId) {
          resetKbdDrag();
        }
      });
    }

    kbdToggleBtn.addEventListener("click", () => {
      setKeyboardOpen(kbdDrawer.hidden);
    });
    kbdCloseBtn.addEventListener("click", () => setKeyboardOpen(false));
    kbdBkspBtn.addEventListener("click", () => {
      if (kbdInput.value.length > 0) {
        kbdInput.value = Array.from(kbdInput.value).slice(0, -1).join("");
        flushKbdDiff();
      } else {
        sendKeyCombo(["backspace"]);
      }
      kbdInput.focus();
    });
    kbdEnterBtn.addEventListener("click", () => {
      flushKbdDiff();
      sendKeyCombo(["enter"]);
      kbdInput.value = "";
      lastKbdVal = "";
      kbdInput.focus();
    });

    kbdInput.addEventListener("compositionstart", () => {
      isComposing = true;
    });
    kbdInput.addEventListener("compositionend", () => {
      isComposing = false;
      flushKbdDiff();
    });
    kbdInput.addEventListener("input", () => {
      if (!isComposing) {
        flushKbdDiff();
      }
    });
    kbdInput.addEventListener("beforeinput", (e) => {
      if (e.inputType === "deleteContentBackward" && kbdInput.value === "") {
        const now = Date.now();
        if (now - lastEmptyBkspAt > 40) {
          lastEmptyBkspAt = now;
          sendKeyCombo(["backspace"]);
        }
      }
    });
    kbdInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        flushKbdDiff();
        sendKeyCombo(["enter"]);
        kbdInput.value = "";
        lastKbdVal = "";
      } else if (e.key === "Backspace" && kbdInput.value === "") {
        e.preventDefault();
        const now = Date.now();
        if (now - lastEmptyBkspAt > 40) {
          lastEmptyBkspAt = now;
          sendKeyCombo(["backspace"]);
        }
      } else if (e.key === "Tab") {
        e.preventDefault();
        sendKeyCombo(["tab"]);
      } else if (e.key === "Escape") {
        e.preventDefault();
        setKeyboardOpen(false);
      }
    });

    if (kbdModsEl) {
      kbdModsEl.addEventListener("click", (e) => {
        const btn = e.target && e.target.closest ? e.target.closest("[data-kbd-mod]") : null;
        if (!btn) {
          return;
        }
        const mod = btn.getAttribute("data-kbd-mod");
        if (!mod) {
          return;
        }
        haptic();
        if (activeModifiers.has(mod)) {
          activeModifiers.delete(mod);
        } else {
          activeModifiers.add(mod);
        }
        syncModifierUi();
        if (kbdInput) {
          kbdInput.focus();
        }
      });
    }

    if (kbdShortcutsEl) {
      kbdShortcutsEl.addEventListener("click", (e) => {
        const chip = e.target && e.target.closest ? e.target.closest("[data-kbd-keys]") : null;
        if (!chip) {
          return;
        }
        const raw = chip.getAttribute("data-kbd-keys") || "";
        const keys = raw.split(",").filter(Boolean);
        if (keys.length > 0) {
          sendKeyCombo(keys);
        }
      });
    } else {
      kbdDrawer.querySelectorAll("[data-kbd-keys]").forEach((chip) => {
        chip.addEventListener("click", () => {
          const raw = chip.getAttribute("data-kbd-keys") || "";
          const keys = raw.split(",").filter(Boolean);
          if (keys.length > 0) {
            sendKeyCombo(keys);
          }
        });
      });
    }
  }

  function renderKeyboardShortcuts(shortcuts) {
    if (!kbdShortcutsEl || !Array.isArray(shortcuts) || shortcuts.length === 0) {
      return;
    }
    const frag = document.createDocumentFragment();
    for (const item of shortcuts) {
      if (!item || !item.label || !Array.isArray(item.keys) || item.keys.length === 0) {
        continue;
      }
      frag.appendChild(
        el("button", {
          type: "button",
          className: "kbd-chip",
          text: String(item.label),
          dataset: { kbdKeys: item.keys.join(",") },
        })
      );
    }
    if (frag.childNodes.length > 0) {
      kbdShortcutsEl.replaceChildren(frag);
    }
  }

  setupPointerAndKeyboard();

  return {
    applyConfig(config) {
      pointerMode = Boolean(config.pointer_mode);
      isHostClient = Boolean(config.is_host_client);
      const canShowTouchpad = canUseTouchPointer();
      const store = typeof localStorage !== "undefined" ? localStorage : null;
      const savedScroll = safeStorageGet(store, SCROLL_PREF_KEY);
      const savedSpeed = safeStorageGet(store, SPEED_PREF_KEY);
      const savedBtns = safeStorageGet(store, MOUSE_BTNS_PREF_KEY);
      const savedCombined = safeStorageGet(store, COMBINED_PREF_KEY);
      const savedPointerMode = safeStorageGet(store, POINTER_MODE_PREF_KEY);
      const savedSnail = safeStorageGet(store, SNAIL_PREF_KEY);
      const savedPalm = safeStorageGet(store, PALM_PREF_KEY);
      const defaultDirect =
        isTouchDevice() && typeof window !== "undefined" && (window.innerWidth || 0) >= 700;
      setScrollMode(savedScroll || config.scroll_mode || "natural", { persist: false });
      setPointerSpeed(savedSpeed || "1.5", { persist: false });
      setMouseButtonsVisible(savedBtns === "1", { persist: false });
      setCombinedMode(savedCombined !== "0", { persist: false });
      setPointerInputMode(savedPointerMode || (defaultDirect ? "direct" : "trackpad"), {
        persist: false,
      });
      setSnailMode(savedSnail === "1", { persist: false });
      setPalmRejection(savedPalm !== "0", { persist: false });
      if (Array.isArray(config.keyboard_shortcuts)) {
        renderKeyboardShortcuts(config.keyboard_shortcuts);
      }
      if (!canShowTouchpad) {
        resetPreviewZoom();
      } else {
        applyInspectTransform();
      }

      kbdToggleBtn.hidden = !canShowTouchpad;
      if (!canShowTouchpad) {
        kbdDrawer.hidden = true;
        kbdToggleBtn.classList.remove("active");
        kbdToggleBtn.setAttribute("aria-pressed", "false");
        releaseDragState({ releaseLock: true });
      }
      pointerPanel.hidden = !canShowTouchpad;
      if ((pointerMode || !config.presentation_hud) && laserModal && !laserModal.hidden) {
        closeModal(laserModal);
      }
    },
    openLaserModal(triggerEl) {
      if (pointerMode || !laserModal || !isTouchDevice()) {
        return;
      }
      laserX = 0.5;
      laserY = 0.5;
      openModal(laserModal, triggerEl);
      if (onLaserOpen) {
        onLaserOpen();
      }
    },
    releaseDrag() {
      releaseDragState({ releaseLock: true });
    },
    handleDesktopKeydown,
    syncSettingsUi,
    isPointerMode: () => Boolean(pointerMode),
    isMouseButtonsVisible: () => mouseBtnsVisible,
    isDragging: () => dragLocked || tapDragging,
    isEnabled: () => canUseTouchPointer() || isModalVisible(laserModal),
    isModalOpen: () => isModalVisible(laserModal),
    modalElement: laserModal,
    hideAll() {
      releaseDragState({ releaseLock: true });
      kbdDrawer.hidden = true;
      kbdToggleBtn.classList.remove("active");
      kbdToggleBtn.setAttribute("aria-pressed", "false");
      kbdToggleBtn.hidden = true;
      pointerPanel.hidden = true;
      if (laserModal && !laserModal.hidden) {
        closeModal(laserModal);
      }
    },
  };
}
