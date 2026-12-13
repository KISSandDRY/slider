(() => {
  const basePath = window.location.pathname.replace(/\/+$/, "");
  const controlsEl = document.getElementById("controls");
  const titleEl = document.getElementById("remote-title");
  const statusDot = document.getElementById("status-dot");
  const swipeHintEl = document.getElementById("swipe-hint");
  const toastEl = document.getElementById("toast");

  let toastTimer = null;
  let swipeConfig = { left: null, right: null };
  let touchStartX = null;
  let touchStartY = null;
  let lastSwipeAt = 0;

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

  async function init() {
    try {
      const resp = await fetch(`${basePath}/api/config`);
      if (!resp.ok) {
        throw new Error(`Config load failed (${resp.status})`);
      }
      const config = await resp.json();
      renderControls(config);
      setStatus("connected");
    } catch (err) {
      setStatus("error");
      showToast(err.message || "Failed to connect");
    }

    requestWakeLock();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      requestWakeLock();
      refreshHealth();
    }
  });

  document.addEventListener(
    "touchstart",
    (e) => {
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
      if (touchStartX === null || touchStartY === null || e.changedTouches.length !== 1) {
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
