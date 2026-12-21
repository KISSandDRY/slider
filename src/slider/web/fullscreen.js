// Cross-browser Fullscreen API helper (auto-enter on connect/first tap + explicit exit toggle)

import { safeStorageGet, safeStorageRemove, safeStorageSet } from "./dom_utils.js";

const DISMISS_STORAGE_KEY = "slider_fs_dismissed";
const WANTED_STORAGE_KEY = "slider_fs_wanted";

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
  storage = typeof sessionStorage !== "undefined" ? sessionStorage : null,
  buttonEl = null,
  autoEnter = true,
  haptic = null,
} = {}) {
  const btn =
    buttonEl ||
    (doc && typeof doc.getElementById === "function" ? doc.getElementById("fullscreen-btn") : null);
  const supported = isFullscreenSupported(doc);
  let allowAutoEnter = Boolean(autoEnter);
  let wasFullscreen = isFullscreenActive(doc);
  let autoArmed = false;
  let userDismissed = safeStorageGet(storage, DISMISS_STORAGE_KEY) === "1";

  function setDismissed(flag) {
    userDismissed = Boolean(flag);
    if (userDismissed) {
      safeStorageSet(storage, DISMISS_STORAGE_KEY, "1");
      safeStorageRemove(storage, WANTED_STORAGE_KEY);
    } else {
      safeStorageRemove(storage, DISMISS_STORAGE_KEY);
    }
  }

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
    setDismissed(true);
    disarmAutoListeners();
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

  function onFirstGesture(e) {
    if (!autoArmed || userDismissed || isFullscreenActive(doc)) {
      disarmAutoListeners();
      return;
    }
    if (
      btn &&
      e &&
      e.target &&
      (e.target === btn ||
        (typeof e.target.closest === "function" && e.target.closest("#fullscreen-btn")))
    ) {
      return;
    }
    // Keep listeners armed if this gesture was rejected by the browser (e.g. passive swipe).
    Promise.resolve(enter()).then((entered) => {
      if (entered || isFullscreenActive(doc) || userDismissed) {
        disarmAutoListeners();
      }
    });
  }

  function disarmAutoListeners() {
    if (!autoArmed || !doc || typeof doc.removeEventListener !== "function") {
      autoArmed = false;
      return;
    }
    autoArmed = false;
    doc.removeEventListener("pointerup", onFirstGesture, true);
    doc.removeEventListener("touchend", onFirstGesture, true);
    doc.removeEventListener("click", onFirstGesture, true);
  }

  function armAutoEnter({ forceWanted = false } = {}) {
    const rememberedWanted = safeStorageGet(storage, WANTED_STORAGE_KEY) === "1";
    const shouldAuto = allowAutoEnter || forceWanted || rememberedWanted;
    if (!supported || !shouldAuto || userDismissed || isFullscreenActive(doc)) {
      return;
    }
    if (!autoArmed && doc && typeof doc.addEventListener === "function") {
      autoArmed = true;
      doc.addEventListener("pointerup", onFirstGesture, { capture: true, passive: true });
      doc.addEventListener("touchend", onFirstGesture, { capture: true, passive: true });
      doc.addEventListener("click", onFirstGesture, { capture: true, passive: true });
    }
    enter();
  }

  function onFullscreenChange() {
    const active = isFullscreenActive(doc);
    if (active) {
      safeStorageSet(storage, WANTED_STORAGE_KEY, "1");
      safeStorageRemove(storage, DISMISS_STORAGE_KEY);
      userDismissed = false;
      disarmAutoListeners();
    } else if (wasFullscreen) {
      setDismissed(true);
      disarmAutoListeners();
    }
    wasFullscreen = active;
    syncButton();
  }

  if (supported && doc && typeof doc.addEventListener === "function") {
    doc.addEventListener("fullscreenchange", onFullscreenChange);
    doc.addEventListener("webkitfullscreenchange", onFullscreenChange);
  }

  if (btn && typeof btn.addEventListener === "function") {
    btn.addEventListener("click", () => {
      if (typeof haptic === "function") {
        haptic();
      }
      if (isFullscreenActive(doc)) {
        exit();
      } else {
        setDismissed(false);
        disarmAutoListeners();
        enter();
      }
    });
  }

  syncButton();

  return {
    isSupported: () => supported,
    isActive: () => isFullscreenActive(doc),
    setAutoEnter(flag) {
      allowAutoEnter = Boolean(flag);
    },
    enter,
    exit,
    armAutoEnter,
    syncButton,
    destroy() {
      disarmAutoListeners();
      if (doc && typeof doc.removeEventListener === "function") {
        doc.removeEventListener("fullscreenchange", onFullscreenChange);
        doc.removeEventListener("webkitfullscreenchange", onFullscreenChange);
      }
    },
  };
}
