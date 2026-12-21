// Pointer touchpad controller (remote mode: move/click/drag/2D-scroll/optical-pinch/keyboard)
// and dedicated visual-only Laser Pointer pad (presentation mode)

import { isModalVisible, safeStorageGet, safeStorageSet } from "./dom_utils.js";

const SCROLL_PREF_KEY = "slider_scroll_mode";
const SPEED_PREF_KEY = "slider_pointer_speed";
const MOUSE_BTNS_PREF_KEY = "slider_mouse_btns_visible";
const MAX_HTTP_IN_FLIGHT = 3;
const HTTP_PUMP_INTERVAL_MS = 20;
const DOUBLE_TAP_WINDOW_MS = 280;
const DOUBLE_TAP_MAX_DIST_PX = 36;
const TWO_FINGER_PINCH_THRESHOLD_PX = 14;
const TWO_FINGER_PAN_THRESHOLD_PX = 12;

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
  isTouchDevice = () => true,
}) {
  const pointerPanel = document.getElementById("pointer-panel");
  const pointerSurface = document.getElementById("pointer-surface");
  const laserModal = document.getElementById("laser-modal");
  const laserSurface = document.getElementById("laser-surface");
  const laserReticle = document.getElementById("laser-reticle");
  const laserSpeedInput = document.getElementById("laser-speed");
  const laserSpeedVal = document.getElementById("laser-speed-val");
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

  let pointerMode = false;
  let scrollMode = "natural";
  let currentSpeed = 1.5;
  let mouseBtnsVisible = true;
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
  const canUseTouchPointer = () => Boolean(pointerMode && isTouchDevice());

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
    pointerSpeedVal.textContent = `${pointerSpeedInput.value}x`;
    if (laserSpeedInput) {
      laserSpeedInput.value = String(currentSpeed);
    }
    if (laserSpeedVal) {
      laserSpeedVal.textContent = `${pointerSpeedInput.value}x`;
    }
    if (persist) {
      safeStorageSet(typeof localStorage !== "undefined" ? localStorage : null, SPEED_PREF_KEY, currentSpeed);
    }
  }

  function setMouseButtonsVisible(visible, { persist = true } = {}) {
    mouseBtnsVisible = Boolean(visible);
    if (mouseButtonsRow) {
      mouseButtonsRow.hidden = !mouseBtnsVisible;
    }
    if (mouseBtnsToggleBtn) {
      mouseBtnsToggleBtn.classList.toggle("active", mouseBtnsVisible);
      mouseBtnsToggleBtn.setAttribute("aria-pressed", String(mouseBtnsVisible));
      mouseBtnsToggleBtn.textContent = mouseBtnsVisible ? "Buttons" : "Show Btns";
    }
    if (persist) {
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        MOUSE_BTNS_PREF_KEY,
        mouseBtnsVisible ? "1" : "0"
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
      color: "#ef4444",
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

    function handleTwoFingerMove(touches) {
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
        if (twoFingerMode === "zoom" && !pinchActive) {
          pinchBaseDist = Math.max(20, dist - pinchDelta);
          pinchActive = true;
          lastPinchScale = 1.0;
          postMouse("pinch", { phase: "begin", scale: 1.0 });
        }
      }

      if (twoFingerMode === "zoom" && pinchActive) {
        const scale = Number(
          Math.min(5.0, Math.max(0.2, dist / Math.max(20, pinchBaseDist))).toFixed(3)
        );
        lastPinchScale = scale;
        pendingPinchScale = scale;
      } else if (twoFingerMode === "scroll") {
        const delta = computeScrollDelta(panDx, panDy, scrollMode, currentSpeed);
        scrollAccumX += delta.dx;
        scrollAccumY += delta.dy;
      }
      scheduleFlush();
    }

    function attachTouchSurface(surfaceEl) {
      if (!surfaceEl) {
        return;
      }
      surfaceEl.addEventListener(
        "touchstart",
        (e) => {
          e.preventDefault();
          if (onTouchEnsureWs) {
            onTouchEnsureWs();
          }
          activeFingers = e.touches.length;
          maxFingers = Math.max(maxFingers, activeFingers);
          if (activeFingers === 1) {
            const now = Date.now();
            const t0 = e.touches[0];
            startTime = now;
            movedTotal = 0;
            suppressMoveAfterTwoFinger = false;
            resetTwoFingerState();
            if (!dragLocked && isDoubleTapCandidate(lastSingleTap, t0.clientX, t0.clientY, now)) {
              tapDragArmed = true;
              lastSingleTap = { at: 0, x: 0, y: 0 };
            } else {
              tapDragArmed = false;
            }
          } else if (activeFingers >= 2) {
            tapDragArmed = false;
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
          e.preventDefault();
          if (e.touches.length === 0) {
            return;
          }
          if (e.touches.length >= 2) {
            handleTwoFingerMove(e.touches);
            return;
          }
          if (twoFingerActive) {
            resetTwoFingerState();
          }
          if (suppressMoveAfterTwoFinger) {
            return;
          }
          const t =
            Array.from(e.touches).find((item) => item.identifier === primaryTouchId) || e.touches[0];
          if (t.identifier !== primaryTouchId) {
            primaryTouchId = t.identifier;
            lastX = t.clientX;
            lastY = t.clientY;
            return;
          }
          const curX = t.clientX;
          const curY = t.clientY;
          const rawDx = curX - lastX;
          const rawDy = curY - lastY;
          lastX = curX;
          lastY = curY;
          movedTotal += Math.hypot(rawDx, rawDy);

          if (tapDragArmed && !tapDragging && movedTotal >= 5) {
            tapDragArmed = false;
            tapDragging = true;
            haptic();
            ensureButtonHeld();
            syncDragVisuals();
          }

          accumDx += rawDx * currentSpeed;
          accumDy += rawDy * currentSpeed;
          scheduleFlush();
        },
        { passive: false }
      );

      surfaceEl.addEventListener(
        "touchend",
        (e) => {
          e.preventDefault();
          flushDeltas();
          if (e.touches.length === 0) {
            const elapsed = Date.now() - startTime;
            if (tapDragging) {
              releaseDragState({ releaseLock: false });
              lastSingleTap = { at: 0, x: 0, y: 0 };
            } else if (elapsed < 260 && movedTotal < 12) {
              haptic();
              const isRight = maxFingers >= 2;
              if (dragLocked && !isRight) {
                releaseDragState({ releaseLock: true });
              } else {
                postMouse("click", { button: isRight ? "right" : "left" });
              }
              if (!isRight && !tapDragArmed) {
                lastSingleTap = { at: Date.now(), x: lastX, y: lastY };
              } else {
                lastSingleTap = { at: 0, x: 0, y: 0 };
              }
            } else {
              lastSingleTap = { at: 0, x: 0, y: 0 };
            }
            tapDragArmed = false;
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
          const w = Math.max(120, laserRect.width || 320);
          const h = Math.max(120, laserRect.height || 320);
          laserX = Math.min(1, Math.max(0, laserX + (dx / w) * currentSpeed));
          laserY = Math.min(1, Math.max(0, laserY + (dy / h) * currentSpeed));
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
    }

    attachTouchSurface(pointerSurface);
    attachLaserOnlySurface(laserSurface);
    window.addEventListener("blur", resetTouchState);

    if (laserModal) {
      const laserSheet = laserModal.querySelector(".modal-sheet");
      let sheetStartX = null;
      let sheetStartY = null;
      let allowLaserSwipeUp = false;

      const resetLaserSheetDrag = () => {
        sheetStartX = null;
        sheetStartY = null;
        allowLaserSwipeUp = false;
        if (laserSheet) {
          laserSheet.style.transform = "";
          laserSheet.style.transition = "";
        }
      };

      laserModal.addEventListener(
        "touchstart",
        (e) => {
          if (e.touches.length !== 1) {
            return;
          }
          const target = e.target;
          if (
            target instanceof HTMLElement &&
            (target.closest("#laser-surface") || target.closest("input, select, button"))
          ) {
            allowLaserSwipeUp = false;
            return;
          }
          sheetStartX = e.touches[0].clientX;
          sheetStartY = e.touches[0].clientY;
          allowLaserSwipeUp = true;
        },
        { passive: true }
      );

      laserModal.addEventListener(
        "touchmove",
        (e) => {
          if (!allowLaserSwipeUp || sheetStartX === null || sheetStartY === null || e.touches.length !== 1) {
            return;
          }
          const dx = e.touches[0].clientX - sheetStartX;
          const dy = e.touches[0].clientY - sheetStartY;
          if (dy < -8 && -dy > Math.abs(dx) * 1.1) {
            e.preventDefault();
            if (laserSheet) {
              laserSheet.style.transition = "none";
              laserSheet.style.transform = `translateY(${Math.max(dy * 0.55, -180)}px)`;
            }
          }
        },
        { passive: false }
      );

      laserModal.addEventListener(
        "touchend",
        (e) => {
          if (sheetStartX === null || sheetStartY === null || e.changedTouches.length !== 1) {
            resetLaserSheetDrag();
            return;
          }
          const dx = e.changedTouches[0].clientX - sheetStartX;
          const dy = e.changedTouches[0].clientY - sheetStartY;
          const shouldClose = allowLaserSwipeUp && dy < -45 && -dy > Math.abs(dx) * 1.15;
          if (shouldClose) {
            sheetStartX = null;
            sheetStartY = null;
            allowLaserSwipeUp = false;
            haptic();
            stopVisualLaser();
            closeModal(laserModal, { fromDrag: true });
          } else {
            resetLaserSheetDrag();
          }
        },
        { passive: true }
      );

      laserModal.addEventListener("touchcancel", resetLaserSheetDrag);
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
    pointerSpeedInput.addEventListener("input", () => {
      setPointerSpeed(pointerSpeedInput.value, { persist: true });
    });
    if (laserSpeedInput) {
      laserSpeedInput.addEventListener("input", () => {
        setPointerSpeed(laserSpeedInput.value, { persist: true });
      });
    }
    scrollNaturalBtn.addEventListener("click", () => setScrollMode("natural"));
    scrollRegularBtn.addEventListener("click", () => setScrollMode("regular"));

    let lastKbdVal = "";
    let isComposing = false;
    let lastEmptyBkspAt = 0;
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

    function sendKeyCombo(keys) {
      haptic();
      postKeyboard("key", { keys });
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
      kbdDrawer.hidden = !open;
      kbdToggleBtn.classList.toggle("active", open);
      kbdToggleBtn.setAttribute("aria-pressed", String(open));
      if (open) {
        kbdInput.focus();
      } else {
        kbdInput.blur();
      }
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

  setupPointerAndKeyboard();

  return {
    applyConfig(config) {
      pointerMode = Boolean(config.pointer_mode);
      const canShowTouchpad = canUseTouchPointer();
      const store = typeof localStorage !== "undefined" ? localStorage : null;
      const savedScroll = safeStorageGet(store, SCROLL_PREF_KEY);
      const savedSpeed = safeStorageGet(store, SPEED_PREF_KEY);
      const savedBtns = safeStorageGet(store, MOUSE_BTNS_PREF_KEY);
      setScrollMode(savedScroll || config.scroll_mode || "natural", { persist: false });
      setPointerSpeed(savedSpeed || "1.5", { persist: false });
      setMouseButtonsVisible(savedBtns !== "0", { persist: false });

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
