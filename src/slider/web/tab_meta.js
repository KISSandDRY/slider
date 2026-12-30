// Dynamic browser tab title and live status/notification SVG favicon controller

export function computeBrowserTabTitle({
  baseTitle = "Slider",
  autoTitleMode = "auto",
  isAdminRoute = false,
  deckName = "",
  slideTitle = "",
  currentSlide = 0,
  totalSlides = 0,
  isPresenting = false,
  connectionStatus = "connected",
  qaCount = 0,
  handoffPending = false,
} = {}) {
  const mode = String(autoTitleMode || "off").trim().toLowerCase();
  const cleanBase = String(baseTitle || "Slider").trim() || "Slider";
  const cleanDeck = String(deckName || "").trim();
  const cleanSlideTitle = String(slideTitle || "").trim();
  const slideBadge =
    currentSlide > 0 ? (totalSlides > 0 ? `Slide ${currentSlide}/${totalSlides}` : `Slide ${currentSlide}`) : "";

  let core = isAdminRoute ? "Admin Console" : cleanBase;
  if (!isAdminRoute && mode !== "off" && mode !== "custom") {
    if (mode === "deck") {
      if (cleanDeck) {
        core = `${cleanDeck} — Slider`;
      }
    } else if (mode === "slide") {
      if (cleanSlideTitle) {
        core = `${cleanSlideTitle} — Slider`;
      } else if (isPresenting && slideBadge) {
        core = `${slideBadge} — Slider`;
      } else if (cleanDeck) {
        core = `${cleanDeck} — Slider`;
      }
    } else if (mode === "auto") {
      if (cleanSlideTitle && cleanDeck) {
        core = `${cleanSlideTitle} · ${cleanDeck}`;
      } else if (cleanSlideTitle) {
        core = `${cleanSlideTitle} — Slider`;
      } else if (cleanDeck && isPresenting && slideBadge) {
        core = `${slideBadge} · ${cleanDeck}`;
      } else if (cleanDeck) {
        core = `${cleanDeck} — Slider`;
      }
    }
  }

  const prefixes = [];
  if (connectionStatus === "error") {
    prefixes.push("[Offline]");
  } else if (connectionStatus === "standby") {
    prefixes.push("[Standby]");
  }
  const qaNum = Math.max(0, Number(qaCount) || 0);
  if (qaNum > 0) {
    prefixes.push(`(${qaNum})`);
  } else if (handoffPending) {
    prefixes.push("[Stage]");
  }
  return prefixes.length > 0 ? `${prefixes.join(" ")} ${core}` : core;
}

export function buildTabFaviconSvg({
  connectionStatus = "connected",
  qaCount = 0,
  handoffPending = false,
} = {}) {
  const isOffline = connectionStatus === "error";
  const isStandby = connectionStatus === "standby";
  const isConnecting = connectionStatus === "connecting";
  const statusColor = isOffline ? "#ef4444" : isStandby || isConnecting ? "#f59e0b" : "#22c55e";
  const qaNum = Math.max(0, Number(qaCount) || 0);

  let activityBadge = "";
  if (qaNum > 0) {
    const label = qaNum > 9 ? "9+" : String(qaNum);
    activityBadge =
      `<circle cx="48" cy="16" r="14" fill="#f59e0b" stroke="#0f1115" stroke-width="3"/>` +
      `<text x="48" y="21" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" font-weight="800" fill="#0f1115">${label}</text>`;
  } else if (handoffPending) {
    activityBadge = `<circle cx="48" cy="16" r="10" fill="#38bdf8" stroke="#0f1115" stroke-width="3"/>`;
  }

  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">` +
    `<defs><clipPath id="r"><rect x="2" y="2" width="60" height="60" rx="14"/></clipPath></defs>` +
    `<g clip-path="url(#r)">` +
    `<rect x="0" y="0" width="32" height="64" fill="#1d4ed8"/>` +
    `<rect x="32" y="0" width="32" height="64" fill="#15803d"/>` +
    `</g>` +
    `<path d="M22 23 L13 32 L22 41" fill="none" stroke="#ffffff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>` +
    `<path d="M42 23 L51 32 L42 41" fill="none" stroke="#ffffff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>` +
    `<circle cx="49" cy="49" r="10.5" fill="${statusColor}" stroke="#0f1115" stroke-width="3"/>` +
    `${activityBadge}` +
    `</svg>`
  );
}

export function createTabMetaController() {
  const state = {
    baseTitle: "Slider",
    autoTitleMode: "auto",
    isAdminRoute: false,
    deckName: "",
    slideTitle: "",
    currentSlide: 0,
    totalSlides: 0,
    isPresenting: false,
    connectionStatus: "connecting",
    qaCount: 0,
    handoffPending: false,
  };
  let lastTitle = "";
  let lastFavSig = "";

  function ensureIconLink() {
    if (typeof document === "undefined" || !document.head) {
      return null;
    }
    let link = document.querySelector('link[rel="icon"]');
    if (!link) {
      link = document.createElement("link");
      link.setAttribute("rel", "icon");
      link.setAttribute("type", "image/svg+xml");
      document.head.appendChild(link);
    }
    return link;
  }

  function apply() {
    if (typeof document === "undefined") {
      return;
    }
    const nextTitle = computeBrowserTabTitle(state);
    if (nextTitle !== lastTitle) {
      lastTitle = nextTitle;
      document.title = nextTitle;
    }
    const favSig = `${state.connectionStatus}|${Math.min(10, state.qaCount)}|${state.handoffPending ? 1 : 0}`;
    if (favSig !== lastFavSig) {
      lastFavSig = favSig;
      const link = ensureIconLink();
      if (link) {
        const svg = buildTabFaviconSvg(state);
        link.setAttribute("href", `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`);
      }
    }
  }

  return {
    update(patch = {}) {
      if (patch && typeof patch === "object") {
        Object.assign(state, patch);
      }
      apply();
    },
    getState() {
      return { ...state };
    },
  };
}
