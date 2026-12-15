(() => {
  const basePath = window.location.pathname.replace(/\/+$/, "");
  const controlsEl = document.getElementById("controls");
  const titleEl = document.getElementById("remote-title");
  const statusDot = document.getElementById("status-dot");
  const swipeHintEl = document.getElementById("swipe-hint");
  const toastEl = document.getElementById("toast");

  const presenterBar = document.getElementById("presenter-bar");
  const windowIconEl = document.getElementById("window-icon");
  const windowTitleEl = document.getElementById("window-title");
  const windowAppEl = document.getElementById("window-app");
  const slideCounterEl = document.getElementById("slide-counter");
  const slidesOpenBtn = document.getElementById("slides-open-btn");

  const previewToggleBtn = document.getElementById("preview-toggle-btn");
  const previewCard = document.getElementById("preview-card");
  const previewImg = document.getElementById("preview-img");
  const previewEmpty = document.getElementById("preview-empty");

  const touchpadPanel = document.getElementById("touchpad-panel");
  const touchpadSurface = document.getElementById("touchpad-surface");
  const mouseLeftBtn = document.getElementById("mouse-left-btn");
  const mouseMidBtn = document.getElementById("mouse-mid-btn");
  const mouseRightBtn = document.getElementById("mouse-right-btn");
  const touchpadSpeedInput = document.getElementById("touchpad-speed");
  const touchpadSpeedVal = document.getElementById("touchpad-speed-val");

  const slidesModal = document.getElementById("slides-modal");
  const slidesGrid = document.getElementById("slides-grid");
  const jumpInput = document.getElementById("jump-input");
  const jumpGoBtn = document.getElementById("jump-go-btn");
  const totalInput = document.getElementById("total-input");
  const totalSaveBtn = document.getElementById("total-save-btn");
  const jumpModeSelect = document.getElementById("jump-mode-select");

  const debugBtn = document.getElementById("debug-btn");
  const debugModal = document.getElementById("debug-modal");
  const debugContent = document.getElementById("debug-content");
  const debugRefreshBtn = document.getElementById("debug-refresh-btn");

  let toastTimer = null;
  let statePollTimer = null;
  let swipeConfig = { left: null, right: null };
  let presentationHud = false;
  let touchpadMode = false;
  let previewEnabled = false;
  let previewVisible = true;
  let latestState = null;
  let touchStartX = null;
  let touchStartY = null;
  let lastSwipeAt = 0;

  const ICON_SPECS = {
    powerpoint: { color: "#d24726", label: "P" },
    impress: { color: "#e65100", label: "I" },
    onlyoffice: { color: "#ea580c", label: "O" },
    keynote: { color: "#0284c7", label: "K" },
    slides: { color: "#eab308", label: "S" },
    pdf: { color: "#dc2626", label: "PDF" },
    browser: { color: "#2563eb", label: "W" },
    terminal: { color: "#16a34a", label: ">_" },
    editor: { color: "#7c3aed", label: "{}" },
    window: { color: "#475569", label: "□" },
  };

  function setStatus(state) {
    statusDot.className = `status-dot ${state}`;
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

  function renderWindowIcon(iconKey) {
    const spec = ICON_SPECS[iconKey] || ICON_SPECS.window;
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");

    const rect = document.createElementNS(svgNS, "rect");
    rect.setAttribute("width", "24");
    rect.setAttribute("height", "24");
    rect.setAttribute("rx", "6");
    rect.setAttribute("fill", spec.color);
    svg.appendChild(rect);

    const text = document.createElementNS(svgNS, "text");
    text.setAttribute("x", "12");
    text.setAttribute("y", "16");
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("fill", "#ffffff");
    text.setAttribute("font-family", "sans-serif");
    text.setAttribute("font-weight", "700");
    text.setAttribute("font-size", spec.label.length > 2 ? "8.5" : "11");
    text.textContent = spec.label;
    svg.appendChild(text);

    windowIconEl.replaceChildren(svg);
  }

  function refreshPreview() {
    if (!presentationHud || !previewEnabled || !previewVisible) {
      return;
    }
    previewImg.src = `${basePath}/api/preview?t=${Date.now()}`;
  }

  previewImg.addEventListener("load", () => {
    previewImg.hidden = false;
    previewEmpty.hidden = true;
  });

  previewImg.addEventListener("error", () => {
    previewImg.hidden = true;
    previewEmpty.hidden = false;
  });

  function updatePreviewVisibility() {
    const show = presentationHud && previewEnabled && previewVisible;
    previewCard.hidden = !show;
    previewToggleBtn.classList.toggle("active", show);
    if (show) {
      refreshPreview();
    }
  }

  function renderPresenterState(state) {
    latestState = state;
    if (!presentationHud || !state) {
      return;
    }

    const win = state.window || {};
    renderWindowIcon(win.icon_key || "window");
    windowTitleEl.textContent = win.title || state.deck_name || "No active window";
    windowAppEl.textContent = win.app_id || (state.deck_name ? `Deck: ${state.deck_name}` : "Ready");

    const cur = state.current_slide || 1;
    const tot = state.total_slides;
    slideCounterEl.textContent = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;

    if (document.activeElement !== jumpInput) {
      jumpInput.value = String(cur);
    }
    if (document.activeElement !== totalInput) {
      totalInput.value = tot ? String(tot) : "";
    }
    if (state.jump_mode) {
      jumpModeSelect.value = state.jump_mode;
    }

    if (!slidesModal.hidden) {
      renderSlidesGrid(state);
    }
  }

  function renderSlidesGrid(state) {
    const slides = Array.isArray(state.slides) ? state.slides : [];
    const cur = state.current_slide || 1;
    slidesGrid.innerHTML = "";

    slides.forEach((slide) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = `slide-card${slide.number === cur ? " current" : ""}`;

      if (slide.has_thumbnail) {
        const img = document.createElement("img");
        img.className = "slide-thumb";
        img.loading = "lazy";
        img.alt = `Slide ${slide.number}`;
        img.src = `${basePath}/api/slides/${slide.number}/thumb`;
        card.appendChild(img);
      }

      const num = document.createElement("div");
      num.className = "slide-num";
      num.textContent = `#${slide.number}`;
      card.appendChild(num);

      const title = document.createElement("div");
      title.className = "slide-title";
      title.textContent = slide.title || `Slide ${slide.number}`;
      card.appendChild(title);

      card.addEventListener("click", async () => {
        await jumpToSlide(slide.number);
        slidesModal.hidden = true;
      });
      slidesGrid.appendChild(card);
    });
  }

  async function fetchState() {
    if (!presentationHud) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/state`);
      if (!resp.ok) {
        return;
      }
      const data = await resp.json();
      renderPresenterState(data);
    } catch (_) {}
  }

  async function jumpToSlide(targetSlide) {
    const n = Number.parseInt(String(targetSlide), 10);
    if (!Number.isFinite(n) || n < 1) {
      showToast("Enter a valid slide number (>= 1)");
      return;
    }
    haptic();
    try {
      const resp = await fetch(`${basePath}/api/jump`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slide: n, jump_mode: jumpModeSelect.value }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setStatus("error");
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      setStatus("connected");
      renderPresenterState(data);
      setTimeout(refreshPreview, 220);
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
  }

  async function updateSlideSettings(payload) {
    try {
      const resp = await fetch(`${basePath}/api/state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      renderPresenterState(data);
    } catch (_) {
      showToast("Failed to update slide settings");
    }
  }

  async function loadDebugInfo() {
    debugContent.textContent = "Loading...";
    try {
      const resp = await fetch(`${basePath}/api/debug`);
      const data = await resp.json();
      if (!resp.ok) {
        debugContent.textContent = data.error || `HTTP ${resp.status}`;
        return;
      }
      debugContent.textContent = JSON.stringify(data, null, 2);
    } catch (_) {
      debugContent.textContent = "Failed to fetch debug info.";
    }
  }

  async function postMouse(endpoint, payload) {
    try {
      const resp = await fetch(`${basePath}/api/mouse/${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        setStatus("error");
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      setStatus("connected");
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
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
        let msg = `HTTP ${resp.status}`;
        try {
          const data = await resp.json();
          if (data && data.error) msg = data.error;
        } catch (_) {}
        setStatus("error");
        showToast(msg);
        return;
      }
      setStatus("connected");
      if (presentationHud) {
        fetchState();
        setTimeout(refreshPreview, 220);
      }
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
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

    presentationHud = Boolean(config.presentation_hud);
    touchpadMode = Boolean(config.touchpad_mode);
    previewEnabled = Boolean(config.enable_preview);

    presenterBar.hidden = !presentationHud;
    previewToggleBtn.hidden = !(presentationHud && previewEnabled);
    debugBtn.hidden = !Boolean(config.show_debug_button);
    touchpadPanel.hidden = !touchpadMode;
    controlsEl.classList.toggle("compact-footer", touchpadMode);
    updatePreviewVisibility();

    controlsEl.innerHTML = "";
    controlsEl.dataset.profile = config.profile || "";
    const actions = Array.isArray(config.actions) ? config.actions : [];

    const large = actions.filter((a) => a.size === "large");
    const normal = actions.filter((a) => !a.size || a.size === "normal");
    const compact = actions.filter((a) => a.size === "compact");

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
      compact.forEach((a) => compactWrap.appendChild(makeButton(a)));
      controlsEl.appendChild(compactWrap);
    }
  }

  function setupTouchpad() {
    let activeFingers = 0;
    let maxFingers = 0;
    let startTime = 0;
    let movedTotal = 0;
    let lastX = 0;
    let lastY = 0;
    let accumDx = 0;
    let accumDy = 0;
    let scrollAccum = 0;
    let rafScheduled = false;

    function flushDeltas() {
      rafScheduled = false;
      const dx = Math.round(accumDx);
      const dy = Math.round(accumDy);
      accumDx -= dx;
      accumDy -= dy;
      if (dx !== 0 || dy !== 0) {
        postMouse("move", { dx, dy });
      }
      const scrollSteps = Math.trunc(scrollAccum);
      if (scrollSteps !== 0) {
        scrollAccum -= scrollSteps;
        postMouse("scroll", { dy: scrollSteps });
      }
    }

    function scheduleFlush() {
      if (!rafScheduled) {
        rafScheduled = true;
        requestAnimationFrame(flushDeltas);
      }
    }

    touchpadSurface.addEventListener(
      "touchstart",
      (e) => {
        e.preventDefault();
        activeFingers = e.touches.length;
        maxFingers = Math.max(maxFingers, activeFingers);
        if (activeFingers === 1) {
          startTime = Date.now();
          movedTotal = 0;
        }
        lastX = e.touches[0].clientX;
        lastY = e.touches[0].clientY;
      },
      { passive: false }
    );

    touchpadSurface.addEventListener(
      "touchmove",
      (e) => {
        e.preventDefault();
        if (e.touches.length === 0) {
          return;
        }
        const curX = e.touches[0].clientX;
        const curY = e.touches[0].clientY;
        const rawDx = curX - lastX;
        const rawDy = curY - lastY;
        lastX = curX;
        lastY = curY;
        movedTotal += Math.hypot(rawDx, rawDy);

        const speed = Number.parseFloat(touchpadSpeedInput.value) || 1.5;
        if (e.touches.length >= 2) {
          scrollAccum += (-rawDy / 14) * speed;
        } else {
          accumDx += rawDx * speed;
          accumDy += rawDy * speed;
        }
        scheduleFlush();
      },
      { passive: false }
    );

    touchpadSurface.addEventListener(
      "touchend",
      (e) => {
        e.preventDefault();
        if (e.touches.length === 0) {
          const elapsed = Date.now() - startTime;
          if (elapsed < 260 && movedTotal < 12) {
            haptic();
            postMouse("click", { button: maxFingers >= 2 ? "right" : "left" });
          }
          activeFingers = 0;
          maxFingers = 0;
        } else {
          lastX = e.touches[0].clientX;
          lastY = e.touches[0].clientY;
        }
      },
      { passive: false }
    );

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
    touchpadSpeedInput.addEventListener("input", () => {
      touchpadSpeedVal.textContent = `${touchpadSpeedInput.value}x`;
    });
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

  function startStatePolling() {
    clearInterval(statePollTimer);
    if (presentationHud) {
      fetchState();
      refreshPreview();
      statePollTimer = setInterval(() => {
        if (document.visibilityState === "visible") {
          fetchState();
          refreshPreview();
        }
      }, 2000);
    }
  }

  async function init() {
    setupTouchpad();
    try {
      const resp = await fetch(`${basePath}/api/config`);
      if (!resp.ok) {
        throw new Error(`Config load failed (${resp.status})`);
      }
      const config = await resp.json();
      renderControls(config);
      setStatus("connected");
      startStatePolling();
    } catch (err) {
      setStatus("error");
      showToast(err.message || "Failed to connect");
    }

    requestWakeLock();
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });

  slidesOpenBtn.addEventListener("click", () => {
    if (latestState) {
      renderSlidesGrid(latestState);
    }
    slidesModal.hidden = false;
    fetchState();
  });

  jumpGoBtn.addEventListener("click", () => jumpToSlide(jumpInput.value));
  jumpInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      jumpToSlide(jumpInput.value);
    }
  });

  totalSaveBtn.addEventListener("click", () => {
    const tot = Number.parseInt(totalInput.value, 10);
    if (Number.isFinite(tot) && tot >= 1) {
      updateSlideSettings({ total_slides: tot });
    }
  });

  jumpModeSelect.addEventListener("change", () => {
    updateSlideSettings({ jump_mode: jumpModeSelect.value });
  });

  debugBtn.addEventListener("click", () => {
    debugModal.hidden = false;
    loadDebugInfo();
  });
  debugRefreshBtn.addEventListener("click", loadDebugInfo);

  document.querySelectorAll("[data-close]").forEach((el) => {
    el.addEventListener("click", () => {
      const targetId = el.getAttribute("data-close");
      const target = targetId ? document.getElementById(targetId) : null;
      if (target) {
        target.hidden = true;
      }
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      requestWakeLock();
      refreshHealth();
      fetchState();
      refreshPreview();
    }
  });

  document.addEventListener(
    "touchstart",
    (e) => {
      if (touchpadMode || !slidesModal.hidden || !debugModal.hidden) {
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
    "touchend",
    (e) => {
      if (touchpadMode || touchStartX === null || touchStartY === null || e.changedTouches.length !== 1) {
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
      }
    },
    { passive: true }
  );

  document.addEventListener("keydown", (e) => {
    if (!slidesModal.hidden || !debugModal.hidden) {
      if (e.key === "Escape") {
        slidesModal.hidden = true;
        debugModal.hidden = true;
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

  init();
})();
