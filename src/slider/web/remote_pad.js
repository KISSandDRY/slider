// Pointer touchpad controller, scroll settings persistence, and pop-out IME keyboard drawer

const SCROLL_PREF_KEY = "slider_scroll_mode";
const SPEED_PREF_KEY = "slider_pointer_speed";
const MAX_HTTP_IN_FLIGHT = 3;
const HTTP_PUMP_INTERVAL_MS = 20;

export function createPointerController({
  sendWs,
  isWsOpen,
  postJson,
  postFastMouse,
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
  const laserSpeedInput = document.getElementById("laser-speed");
  const laserSpeedVal = document.getElementById("laser-speed-val");
  const kbdToggleBtn = document.getElementById("kbd-toggle-btn");
  const kbdDrawer = document.getElementById("kbd-drawer");
  const kbdInput = document.getElementById("kbd-input");
  const kbdBkspBtn = document.getElementById("kbd-bksp-btn");
  const kbdEnterBtn = document.getElementById("kbd-enter-btn");
  const kbdCloseBtn = document.getElementById("kbd-close-btn");
  const mouseLeftBtn = document.getElementById("mouse-left-btn");
  const mouseMidBtn = document.getElementById("mouse-mid-btn");
  const mouseRightBtn = document.getElementById("mouse-right-btn");
  const pointerSpeedInput = document.getElementById("pointer-speed");
  const pointerSpeedVal = document.getElementById("pointer-speed-val");
  const scrollNaturalBtn = document.getElementById("scroll-natural-btn");
  const scrollRegularBtn = document.getElementById("scroll-regular-btn");

  let pointerMode = false;
  let scrollMode = "natural";
  let currentSpeed = 1.5;
  const canUseTouchPointer = () => Boolean(pointerMode && isTouchDevice());

  function setScrollMode(mode, { persist = true } = {}) {
    scrollMode = mode === "regular" ? "regular" : "natural";
    scrollNaturalBtn.classList.toggle("active", scrollMode === "natural");
    scrollRegularBtn.classList.toggle("active", scrollMode === "regular");
    scrollNaturalBtn.setAttribute("aria-pressed", String(scrollMode === "natural"));
    scrollRegularBtn.setAttribute("aria-pressed", String(scrollMode === "regular"));
    if (persist) {
      try {
        localStorage.setItem(SCROLL_PREF_KEY, scrollMode);
      } catch (_) {}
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
      try {
        localStorage.setItem(SPEED_PREF_KEY, String(currentSpeed));
      } catch (_) {}
    }
  }

  async function postMouse(endpoint, payload) {
    if (endpoint === "click" && sendWs({ t: "c", button: payload.button || "left" })) {
      setStatus("connected");
      return;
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
      if (sendWs({ t: "s", dy: payload.dy || 0 })) {
        return;
      }
      if (postFastMouse) {
        await postFastMouse("scroll", { ...payload, q: true, fast: true });
        return;
      }
    }
    await postJson(`/api/mouse/${endpoint}`, payload);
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
    let scrollAccum = 0;
    let flushTimer = null;
    let lastFlushAt = 0;
    let httpMoveInFlight = 0;
    let httpScrollInFlight = 0;
    let httpPumpTimer = null;

    function resetTouchState() {
      activeFingers = 0;
      maxFingers = 0;
      primaryTouchId = null;
      movedTotal = 0;
      accumDx = 0;
      accumDy = 0;
      scrollAccum = 0;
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

      const scrollSteps = Math.trunc(scrollAccum);
      if (scrollSteps !== 0) {
        if (httpScrollInFlight < MAX_HTTP_IN_FLIGHT) {
          scrollAccum -= scrollSteps;
          httpScrollInFlight += 1;
          postMouse("scroll", { dy: scrollSteps, q: true }).finally(() => {
            httpScrollInFlight = Math.max(0, httpScrollInFlight - 1);
            if (!isWsOpen() && Math.trunc(scrollAccum) !== 0) {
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

        const scrollSteps = Math.trunc(scrollAccum);
        if (scrollSteps !== 0) {
          if (sendWs({ t: "s", dy: scrollSteps })) {
            scrollAccum -= scrollSteps;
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
      if (elapsed >= 10) {
        flushDeltas();
        return;
      }
      if (flushTimer === null) {
        flushTimer = setTimeout(flushDeltas, Math.max(4, 10 - elapsed));
      }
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
            startTime = Date.now();
            movedTotal = 0;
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

          if (e.touches.length >= 2) {
            const dir = scrollMode === "natural" ? 1 : -1;
            scrollAccum += ((rawDy * dir) / 14) * currentSpeed;
          } else {
            accumDx += rawDx * currentSpeed;
            accumDy += rawDy * currentSpeed;
          }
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
            if (elapsed < 260 && movedTotal < 12) {
              haptic();
              postMouse("click", { button: maxFingers >= 2 ? "right" : "left" });
            }
            activeFingers = 0;
            maxFingers = 0;
            primaryTouchId = null;
          } else {
            primaryTouchId = e.touches[0].identifier;
            lastX = e.touches[0].clientX;
            lastY = e.touches[0].clientY;
          }
        },
        { passive: false }
      );

      surfaceEl.addEventListener("touchcancel", resetTouchState);
    }

    attachTouchSurface(pointerSurface);
    attachTouchSurface(laserSurface);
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
            (target.closest("#laser-surface") || target.closest("input, select"))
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
            closeModal(laserModal, { fromDrag: true });
          } else {
            resetLaserSheetDrag();
          }
        },
        { passive: true }
      );

      laserModal.addEventListener("touchcancel", resetLaserSheetDrag);
    }

    mouseLeftBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "left" });
    });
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
      let savedScroll = null;
      let savedSpeed = null;
      try {
        savedScroll = localStorage.getItem(SCROLL_PREF_KEY);
        savedSpeed = localStorage.getItem(SPEED_PREF_KEY);
      } catch (_) {}
      setScrollMode(savedScroll || config.scroll_mode || "natural", { persist: false });
      setPointerSpeed(savedSpeed || "1.5", { persist: false });

      kbdToggleBtn.hidden = !canShowTouchpad;
      if (!canShowTouchpad) {
        kbdDrawer.hidden = true;
        kbdToggleBtn.setAttribute("aria-pressed", "false");
      }
      pointerPanel.hidden = !canShowTouchpad;
      if (pointerMode && laserModal && !laserModal.hidden) {
        closeModal(laserModal);
      }
    },
    openLaserModal(triggerEl) {
      if (pointerMode || !laserModal || !isTouchDevice()) {
        return;
      }
      openModal(laserModal, triggerEl);
      if (onLaserOpen) {
        onLaserOpen();
      }
    },
    isEnabled: () =>
      canUseTouchPointer() ||
      Boolean(
        laserModal &&
          !laserModal.hidden &&
          !(
            laserModal.classList &&
            typeof laserModal.classList.contains === "function" &&
            laserModal.classList.contains("is-closing")
          )
      ),
    isModalOpen: () =>
      Boolean(
        laserModal &&
          !laserModal.hidden &&
          !(
            laserModal.classList &&
            typeof laserModal.classList.contains === "function" &&
            laserModal.classList.contains("is-closing")
          )
      ),
    modalElement: laserModal,
    hideAll() {
      kbdToggleBtn.hidden = true;
      pointerPanel.hidden = true;
      if (laserModal && !laserModal.hidden) {
        closeModal(laserModal);
      }
    },
  };
}
