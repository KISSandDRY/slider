// Cross-browser manual Fullscreen API toggle (never auto-enters without explicit user tap)

export function isFullscreenSupported(doc = document) {
  if (!doc || !doc.documentElement) {
    return false;
  }
  const root = doc.documentElement;
  const hasRequest =
    typeof root.requestFullscreen === "function" ||
    typeof root.webkitRequestFullscreen === "function";
  if (!hasRequest) {
    return false;
  }
  if (doc.fullscreenEnabled === false || doc.webkitFullscreenEnabled === false) {
    return false;
  }
  return true;
}

function isFullscreenActive(doc = document) {
  return Boolean(doc && (doc.fullscreenElement || doc.webkitFullscreenElement));
}

export function createFullscreenController({
  doc = document,
  buttonEl = null,
  haptic = null,
} = {}) {
  const btn =
    buttonEl ||
    (doc && typeof doc.getElementById === "function" ? doc.getElementById("fullscreen-btn") : null);
  const supported = isFullscreenSupported(doc);

  function syncButton() {
    if (!btn) {
      return;
    }
    btn.hidden = !supported;
    if (!supported) {
      return;
    }
    const active = isFullscreenActive(doc);
    btn.classList.toggle("is-fullscreen", active);
    btn.setAttribute("aria-pressed", String(active));
    const label = active ? "Exit fullscreen" : "Enter fullscreen";
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }

  async function enter() {
    if (!supported || isFullscreenActive(doc)) {
      return false;
    }
    const root = doc.documentElement;
    try {
      if (typeof root.requestFullscreen === "function") {
        try {
          await root.requestFullscreen({ navigationUI: "hide" });
        } catch (err) {
          if (err && err.name === "TypeError") {
            await root.requestFullscreen();
          } else {
            throw err;
          }
        }
        return true;
      }
      if (typeof root.webkitRequestFullscreen === "function") {
        await root.webkitRequestFullscreen();
        return true;
      }
    } catch (_) {}
    return false;
  }

  async function exit() {
    if (!isFullscreenActive(doc)) {
      syncButton();
      return false;
    }
    try {
      if (typeof doc.exitFullscreen === "function") {
        await doc.exitFullscreen();
        return true;
      }
      if (typeof doc.webkitExitFullscreen === "function") {
        await doc.webkitExitFullscreen();
        return true;
      }
    } catch (_) {}
    return false;
  }

  async function toggle() {
    if (!supported) {
      return false;
    }
    if (typeof haptic === "function") {
      haptic();
    }
    if (isFullscreenActive(doc)) {
      return exit();
    }
    return enter();
  }

  if (btn) {
    btn.addEventListener("click", () => {
      toggle();
    });
  }
  if (doc && typeof doc.addEventListener === "function") {
    doc.addEventListener("fullscreenchange", syncButton);
    doc.addEventListener("webkitfullscreenchange", syncButton);
  }
  syncButton();

  return {
    supported,
    isActive: () => isFullscreenActive(doc),
    enter,
    exit,
    toggle,
    syncButton,
  };
}
