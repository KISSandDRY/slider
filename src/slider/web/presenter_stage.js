// Live preview image/binary WS decoder, window app icon, and automatic tablet 3-pane stage

import { safeStorageGet, safeStorageSet } from "./dom_utils.js";
import { t } from "./i18n.js";

const DEBUG_HUD_PREF_KEY = "slider_preview_debug_hud";

export function computeClientPreviewTier(surfaceWidthCss = 0, zoomScale = 1.0, dprOverride = null) {
  const rawDpr =
    dprOverride !== null && dprOverride !== undefined
      ? Number(dprOverride)
      : typeof window !== "undefined" && typeof window.devicePixelRatio === "number"
        ? window.devicePixelRatio
        : 1;
  const dpr = Math.min(2, Math.max(1, Number.isFinite(rawDpr) ? rawDpr : 1));
  const zoom = Math.min(5, Math.max(1, Number.isFinite(Number(zoomScale)) ? Number(zoomScale) : 1));
  if (zoom > 1.35) {
    return "high";
  }
  let width = Number(surfaceWidthCss) || 0;
  if (width <= 0 && typeof window !== "undefined") {
    width = Math.max(Number(window.innerWidth) || 0, Number(window.innerHeight) || 0);
  }
  if (width <= 0) {
    return "med";
  }
  const effPx = width * dpr * zoom;
  if (effPx <= 760) {
    return "low";
  }
  if (effPx <= 1360) {
    return "med";
  }
  return "high";
}

const ICON_SPECS = {
  powerpoint: { color: "#c2391b", label: "P" },
  impress: { color: "#c2410c", label: "I" },
  onlyoffice: { color: "#c2410c", label: "O" },
  keynote: { color: "#0369a1", label: "K" },
  slides: { color: "#eab308", label: "S", text: "#111827" },
  pdf: { color: "#dc2626", label: "PDF" },
  browser: { color: "#1d4ed8", label: "W" },
  terminal: { color: "#15803d", label: ">_" },
  editor: { color: "#6d28d9", label: "{}" },
  window: { color: "#475569", label: "□" },
};

export function decodeBinaryPreviewPacket(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength <= 9) {
    return null;
  }
  const bytes = new Uint8Array(buffer);
  const view = new DataView(buffer);
  // PSF2: dirty-tile / keyframe high-performance remote preview packet
  if (bytes[0] === 0x50 && bytes[1] === 0x53 && bytes[2] === 0x46 && bytes[3] === 0x32) {
    if (buffer.byteLength < 14) {
      return null;
    }
    const flags = bytes[4];
    const version = view.getUint32(5, false);
    const width = view.getUint16(9, false);
    const height = view.getUint16(11, false);
    const count = bytes[13];
    if (width <= 0 || height <= 0) {
      return null;
    }
    let offset = 14;
    const rects = [];
    for (let i = 0; i < count; i += 1) {
      if (offset + 12 > buffer.byteLength) {
        return null;
      }
      const x = view.getUint16(offset, false);
      const y = view.getUint16(offset + 2, false);
      const w = view.getUint16(offset + 4, false);
      const h = view.getUint16(offset + 6, false);
      const plen = view.getUint32(offset + 8, false);
      offset += 12;
      if (offset + plen > buffer.byteLength) {
        return null;
      }
      rects.push({ x, y, w, h, payload: bytes.subarray(offset, offset + plen) });
      offset += plen;
    }
    return {
      format: "psf2",
      keyframe: Boolean(flags & 0x01),
      mime: "image/jpeg",
      version,
      width,
      height,
      rects,
    };
  }
  // PSF1: legacy single-frame binary preview packet
  if (bytes[0] !== 0x50 || bytes[1] !== 0x53 || bytes[2] !== 0x46 || bytes[3] !== 0x31) {
    return null;
  }
  const mimeCode = bytes[4];
  const mime = mimeCode === 1 ? "image/jpeg" : mimeCode === 2 ? "image/bmp" : "";
  if (!mime) {
    return null;
  }
  const version = view.getUint32(5, false);
  return { format: "psf1", mime, version, payload: bytes.subarray(9) };
}

export function createPresenterStageController({ basePath, getFlags, onRequestKeyframe }) {
  const windowIconEl = document.getElementById("window-icon");
  const previewToggleBtn = document.getElementById("preview-toggle-btn");
  const presenterStage = document.getElementById("presenter-stage");
  const previewCard = document.getElementById("preview-card");
  const previewEmpty = document.getElementById("preview-empty");
  const previewBlack = document.getElementById("preview-black");
  const previewSpinner = document.getElementById("preview-spinner");
  const previewRefreshBtn = document.getElementById("preview-refresh-btn");
  const previewDebugHudEl = document.getElementById("preview-debug-hud");
  const settingsDebugHudBtn = document.getElementById("settings-debug-hud-btn");
  const nextPreviewCard = document.getElementById("next-preview-card");
  const nextSlideBadge = document.getElementById("next-slide-badge");
  const nextPreviewImg = document.getElementById("next-preview-img");
  const nextPreviewEmpty = document.getElementById("next-preview-empty");
  const nextSlideTitle = document.getElementById("next-slide-title");
  const stageNotesCard = document.getElementById("stage-notes-card");

  let previewImg = null;
  let previewCanvas = null;
  let previewCanvasCtx = null;
  let hasCanvasKeyframe = false;
  let lastWsPreviewAt = 0;
  let lastKfRequestAt = 0;
  let previewVisible = true;
  let lastPreviewVersion = -1;
  let lastPreviewKey = "";
  let activeBlobUrl = null;
  let activePreviewAbort = null;
  let currentZoomScale = 1.0;
  let lastNextThumbKey = "";
  let lastIconKey = "";
  let previewLoadSeq = 0;
  let nextThumbLoadSeq = 0;
  let psf2DecodeQueue = Promise.resolve();
  let debugHudEnabled =
    safeStorageGet(typeof localStorage !== "undefined" ? localStorage : null, DEBUG_HUD_PREF_KEY, "0") === "1";
  const renderedFrameEvents = [];
  let debugRttMs = null;
  let debugJitterMs = null;
  let debugTransport = "WS";
  let debugLastFrameType = "";
  let debugHudTimer = null;

  function syncDebugHudButton() {
    if (!settingsDebugHudBtn) return;
    settingsDebugHudBtn.classList.toggle("primary", debugHudEnabled);
    settingsDebugHudBtn.setAttribute("aria-pressed", String(debugHudEnabled));
    settingsDebugHudBtn.textContent = debugHudEnabled ? t("on", "On") : t("off", "Off");
  }

  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      syncDebugHudButton();
    });
  }

  function renderDebugHud() {
    if (!previewDebugHudEl) return;
    const f = getFlags();
    const show = Boolean(debugHudEnabled && f.pointerMode && canShowPreview() && previewVisible);
    previewDebugHudEl.hidden = !show;
    if (!show) return;
    const now = Date.now();
    const windowMs = 2000;
    while (renderedFrameEvents.length > 0 && now - renderedFrameEvents[0].t > windowMs) {
      renderedFrameEvents.shift();
    }
    const fps = renderedFrameEvents.length / (windowMs / 1000);
    const totalBytes = renderedFrameEvents.reduce((acc, ev) => acc + ev.bytes, 0);
    const kbps = (totalBytes / 1024) / (windowMs / 1000);
    const parts = [`${fps.toFixed(1)} FPS`];
    if (debugRttMs !== null) {
      const jit = debugJitterMs !== null && debugJitterMs > 0 ? ` ±${Math.round(debugJitterMs)}ms` : "";
      parts.push(`RTT ${Math.round(debugRttMs)}ms${jit}`);
    } else {
      parts.push("RTT —");
    }
    if (kbps > 0) {
      parts.push(`${kbps.toFixed(0)} KB/s`);
    }
    if (debugLastFrameType) {
      parts.push(debugLastFrameType);
    }
    parts.push(debugTransport);
    previewDebugHudEl.textContent = parts.join(" · ");
  }

  function recordRenderedFrame(byteLength = 0, frameTag = "") {
    renderedFrameEvents.push({ t: Date.now(), bytes: Number(byteLength) || 0 });
    if (renderedFrameEvents.length > 120) {
      renderedFrameEvents.shift();
    }
    if (frameTag) {
      debugLastFrameType = frameTag;
    }
    renderDebugHud();
  }

  function ensureDebugHudTicker(active) {
    if (active && !debugHudTimer && typeof setInterval === "function") {
      debugHudTimer = setInterval(renderDebugHud, 500);
    } else if (!active && debugHudTimer) {
      clearInterval(debugHudTimer);
      debugHudTimer = null;
    }
  }

  syncDebugHudButton();
  if (settingsDebugHudBtn) {
    settingsDebugHudBtn.addEventListener("click", () => {
      debugHudEnabled = !debugHudEnabled;
      safeStorageSet(
        typeof localStorage !== "undefined" ? localStorage : null,
        DEBUG_HUD_PREF_KEY,
        debugHudEnabled ? "1" : "0"
      );
      syncDebugHudButton();
      renderDebugHud();
    });
  }

  const tabletStageMq =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(min-width: 768px) and (min-height: 520px)")
      : null;

  function canShowPreview() {
    const f = getFlags();
    if (!f.previewEnabled) {
      return false;
    }
    if (f.pointerMode) {
      return true;
    }
    if (!f.presentationHud || !f.isPresenting) {
      return false;
    }
    const st = f.latestState;
    if (st && (st.presentation_phase === "deck_open" || st.in_slideshow === false)) {
      return false;
    }
    return true;
  }

  function wantsTabletStage() {
    const f = getFlags();
    const st = f.latestState;
    const inShow = !st || (st.presentation_phase !== "deck_open" && st.in_slideshow !== false);
    return Boolean(
      tabletStageMq &&
        tabletStageMq.matches &&
        f.presentationHud &&
        !f.pointerMode &&
        f.isPresenting &&
        inShow
    );
  }

  function abortInFlightPreview() {
    if (activePreviewAbort) {
      try {
        activePreviewAbort.abort();
      } catch (_) {}
      activePreviewAbort = null;
    }
  }

  function revokeActiveBlob() {
    if (activeBlobUrl) {
      URL.revokeObjectURL(activeBlobUrl);
      activeBlobUrl = null;
    }
  }

  function getCurrentTier() {
    const w = previewCard && previewCard.clientWidth > 0 ? previewCard.clientWidth : 0;
    return computeClientPreviewTier(w, currentZoomScale);
  }

  function clearNextPreviewImg(message = "No next slide thumbnail") {
    lastNextThumbKey = "";
    if (nextPreviewImg) {
      nextPreviewImg.hidden = true;
      nextPreviewImg.removeAttribute("src");
    }
    if (nextPreviewEmpty) {
      nextPreviewEmpty.textContent = message;
      nextPreviewEmpty.hidden = false;
    }
  }

  function syncTabletStage(state) {
    if (!presenterStage || !nextPreviewCard || !stageNotesCard) {
      return;
    }
    const tabletActive = wantsTabletStage();
    presenterStage.classList.toggle("is-tablet-stage", tabletActive);
    presenterStage.classList.toggle("no-current-preview", tabletActive && previewCard.hidden);
    nextPreviewCard.hidden = !tabletActive;
    stageNotesCard.hidden = !tabletActive;
    presenterStage.hidden = previewCard.hidden && !tabletActive;

    if (!tabletActive) {
      clearNextPreviewImg();
      return;
    }

    const cur = (state && state.current_slide) || 1;
    const tot = state ? state.total_slides : null;
    const nextNum = cur + 1;
    if (tot && cur >= tot) {
      if (nextSlideBadge) {
        nextSlideBadge.textContent = "Final slide";
      }
      if (nextSlideTitle) {
        nextSlideTitle.textContent = "End of presentation";
      }
      clearNextPreviewImg("End of presentation");
      return;
    }

    if (nextSlideBadge) {
      nextSlideBadge.textContent = tot ? `Slide ${nextNum} / ${tot}` : `Slide ${nextNum}`;
    }
    const slides = state && Array.isArray(state.slides) ? state.slides : [];
    const nextMeta = slides.find((s) => s.number === nextNum);
    if (nextSlideTitle) {
      nextSlideTitle.textContent = nextMeta && nextMeta.title ? nextMeta.title : `Slide ${nextNum}`;
    }

    const hasThumb = Boolean(
      state &&
        state.deck_id &&
        state.thumbs_ready &&
        (!tot || nextNum <= tot) &&
        (!nextMeta || nextMeta.has_thumbnail !== false)
    );
    if (!hasThumb) {
      const waitMsg =
        state && state.thumbs_loading
          ? "Rendering slide thumbnails…"
          : "No next slide thumbnail";
      clearNextPreviewImg(waitMsg);
      return;
    }

    const nextKey = `${state.deck_id}:${nextNum}`;
    if (nextKey !== lastNextThumbKey && nextPreviewImg) {
      lastNextThumbKey = nextKey;
      const reqToken = ++nextThumbLoadSeq;
      const url = `${basePath}/api/slides/${nextNum}/thumb?d=${encodeURIComponent(state.deck_id)}`;
      const preloader = typeof Image === "function" ? new Image() : null;
      if (preloader) {
        preloader.decoding = "async";
        preloader.onload = () => {
          if (reqToken !== nextThumbLoadSeq || !nextPreviewImg) {
            return;
          }
          if (nextPreviewEmpty) {
            nextPreviewEmpty.hidden = true;
          }
          nextPreviewImg.hidden = false;
          nextPreviewImg.src = url;
        };
        preloader.onerror = () => {
          if (reqToken !== nextThumbLoadSeq || !nextPreviewImg) {
            return;
          }
          clearNextPreviewImg("Thumbnail unavailable");
        };
        preloader.src = url;
      } else {
        if (nextPreviewEmpty) {
          nextPreviewEmpty.hidden = true;
        }
        nextPreviewImg.hidden = false;
        nextPreviewImg.src = url;
      }
    }
  }

  function renderWindowIcon(iconKey) {
    const normalized = ICON_SPECS[iconKey] ? iconKey : "window";
    if (normalized === lastIconKey && windowIconEl.childElementCount > 0) {
      return;
    }
    lastIconKey = normalized;
    const spec = ICON_SPECS[normalized];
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
    text.setAttribute("fill", spec.text || "#ffffff");
    text.setAttribute("font-family", "sans-serif");
    text.setAttribute("font-weight", "700");
    text.setAttribute("font-size", spec.label.length > 2 ? "8.5" : "11");
    text.textContent = spec.label;
    svg.appendChild(text);

    windowIconEl.replaceChildren(svg);
  }

  function ensurePreviewCanvas() {
    if (previewCanvas) {
      return previewCanvas;
    }
    const canvas = document.createElement("canvas");
    canvas.id = "preview-canvas";
    canvas.className = "preview-canvas";
    canvas.hidden = true;
    previewCard.insertBefore(canvas, previewEmpty);
    previewCanvas = canvas;
    previewCanvasCtx = canvas.getContext ? canvas.getContext("2d", { alpha: false }) : null;
    return canvas;
  }

  function hidePreviewCanvas() {
    hasCanvasKeyframe = false;
    if (previewCanvas) {
      previewCanvas.hidden = true;
    }
  }

  function ensurePreviewImg() {
    if (previewImg) {
      return previewImg;
    }
    const img = document.createElement("img");
    img.id = "preview-img";
    img.className = "preview-img";
    img.alt = "Live slide preview";
    img.hidden = true;
    img.addEventListener("load", () => {
      hidePreviewCanvas();
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    });
    img.addEventListener("error", () => {
      img.hidden = true;
      previewEmpty.hidden = false;
      previewCard.classList.remove("is-loading", "is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    });
    previewCard.insertBefore(img, previewEmpty);
    previewImg = img;
    return img;
  }

  function requestKeyframeIfNeeded({ force = false } = {}) {
    if (typeof onRequestKeyframe !== "function") {
      return false;
    }
    const now = Date.now();
    if (!force && now - lastKfRequestAt < 450) {
      return false;
    }
    lastKfRequestAt = now;
    return Boolean(onRequestKeyframe());
  }

  function loadPreviewFrame(version, { force = false, deckSlide = null, deckId = 0 } = {}) {
    const f = getFlags();
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (f.isBlacked && !f.pointerMode && f.presentationHud) {
      return;
    }
    if (!force && deckSlide !== null) {
      const resolvedDeckId = deckId || 0;
      const key = `deck:${resolvedDeckId}:${deckSlide}`;
      if (key === lastPreviewKey) {
        return;
      }
      lastPreviewKey = key;
      abortInFlightPreview();
      const reqToken = ++previewLoadSeq;
      const img = ensurePreviewImg();
      const deckQuery = resolvedDeckId ? `?d=${encodeURIComponent(resolvedDeckId)}` : "";
      const thumbUrl = `${basePath}/api/slides/${deckSlide}/thumb${deckQuery}`;
      const alreadyLoaded = previewCard.classList.contains("is-loaded");
      if (alreadyLoaded && typeof Image === "function") {
        const preloader = new Image();
        preloader.decoding = "async";
        preloader.onload = () => {
          if (reqToken !== previewLoadSeq) {
            return;
          }
          revokeActiveBlob();
          hidePreviewCanvas();
          img.src = thumbUrl;
          img.hidden = false;
          previewEmpty.hidden = true;
          previewCard.classList.remove("is-loading");
          previewCard.classList.add("is-loaded");
          if (previewSpinner) {
            previewSpinner.hidden = true;
          }
        };
        preloader.onerror = () => {
          if (reqToken !== previewLoadSeq) {
            return;
          }
          img.hidden = true;
          previewEmpty.hidden = false;
          previewCard.classList.remove("is-loading", "is-loaded");
          if (previewSpinner) {
            previewSpinner.hidden = true;
          }
        };
        preloader.src = thumbUrl;
        return;
      }
      revokeActiveBlob();
      previewCard.classList.add("is-loading");
      if (previewSpinner) {
        previewSpinner.hidden = false;
      }
      img.src = thumbUrl;
      if (img.complete && img.naturalWidth > 0) {
        img.hidden = false;
        previewEmpty.hidden = true;
        previewCard.classList.remove("is-loading");
        previewCard.classList.add("is-loaded");
        if (previewSpinner) {
          previewSpinner.hidden = true;
        }
      }
      return;
    }
    if (f.pointerMode) {
      // Never let HTTP SSE preview fallback clobber the active WebSocket PSF2 canvas.
      if (!force && Date.now() - lastWsPreviewAt < 3500) {
        return;
      }
      if (force && requestKeyframeIfNeeded({ force: true })) {
        return;
      }
    }
    const tier = getCurrentTier();
    if (
      !force &&
      version !== undefined &&
      version <= lastPreviewVersion &&
      lastPreviewKey === `live:${lastPreviewVersion}:${tier}`
    ) {
      return;
    }
    if (version !== undefined) {
      lastPreviewVersion = version;
    }
    lastPreviewKey = force ? `force:${tier}:${Date.now()}` : `live:${lastPreviewVersion}:${tier}`;
    const qs = force
      ? `force=1&tier=${encodeURIComponent(tier)}&t=${Date.now()}`
      : `v=${lastPreviewVersion}&tier=${encodeURIComponent(tier)}`;
    const targetUrl = `${basePath}/api/preview?${qs}`;
    const img = ensurePreviewImg();
    const alreadyLoaded = previewCard.classList.contains("is-loaded");
    abortInFlightPreview();
    const reqToken = ++previewLoadSeq;

    // Single-GET fetch -> Blob -> ObjectURL with AbortController avoids the Cache-Control: no-store
    // double-fetch and cancels superseded slides immediately during fast Next/Prev stepping.
    if (
      typeof fetch === "function" &&
      typeof URL !== "undefined" &&
      typeof URL.createObjectURL === "function"
    ) {
      if (!alreadyLoaded && !f.pointerMode) {
        previewCard.classList.add("is-loading");
        if (previewSpinner) {
          previewSpinner.hidden = false;
        }
      }
      const controller = typeof AbortController === "function" ? new AbortController() : null;
      activePreviewAbort = controller;
      fetch(targetUrl, controller ? { signal: controller.signal } : undefined)
        .then((resp) => {
          if (!resp.ok || reqToken !== previewLoadSeq) {
            return null;
          }
          return resp.blob();
        })
        .then((blob) => {
          if (!blob || reqToken !== previewLoadSeq) {
            return;
          }
          const blobUrl = URL.createObjectURL(blob);
          const swapIn = () => {
            if (reqToken !== previewLoadSeq) {
              URL.revokeObjectURL(blobUrl);
              return;
            }
            const prevUrl = activeBlobUrl;
            activeBlobUrl = blobUrl;
            hidePreviewCanvas();
            img.src = blobUrl;
            img.hidden = false;
            previewEmpty.hidden = true;
            previewCard.classList.remove("is-loading");
            previewCard.classList.add("is-loaded");
            if (previewSpinner) {
              previewSpinner.hidden = true;
            }
            if (prevUrl && prevUrl !== blobUrl) {
              URL.revokeObjectURL(prevUrl);
            }
          };
          if (alreadyLoaded && typeof Image === "function") {
            const pre = new Image();
            pre.decoding = "async";
            pre.onload = swapIn;
            pre.onerror = () => URL.revokeObjectURL(blobUrl);
            pre.src = blobUrl;
          } else {
            swapIn();
          }
        })
        .catch(() => {});
      return;
    }

    if (!f.pointerMode) {
      previewCard.classList.add("is-loading");
      if (previewSpinner) {
        previewSpinner.hidden = false;
      }
    }
    revokeActiveBlob();
    img.src = targetUrl;
    if (img.complete && img.naturalWidth > 0) {
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    }
  }

  function syncPreviewForState(state, { force = false } = {}) {
    const f = getFlags();
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (!state) {
      loadPreviewFrame(undefined, { force: force || lastPreviewVersion < 0 });
      return;
    }
    if (
      !force &&
      !f.pointerMode &&
      state.preview_source === "deck" &&
      state.thumbs_ready &&
      state.current_slide
    ) {
      loadPreviewFrame(state.preview_version, {
        deckSlide: state.current_slide,
        deckId: state.deck_id || 0,
      });
    } else if (force || state.preview_version !== undefined) {
      loadPreviewFrame(state.preview_version, { force });
    }
  }

  function updatePreviewVisibility() {
    const f = getFlags();
    const allowed = canShowPreview();
    const show = allowed && previewVisible;
    if (previewToggleBtn) {
      previewToggleBtn.classList.toggle("primary", previewVisible);
      previewToggleBtn.classList.toggle("active", previewVisible);
      previewToggleBtn.setAttribute("aria-pressed", String(previewVisible));
      previewToggleBtn.textContent = previewVisible ? "On" : "Off";
    }
    previewCard.hidden = !show;
    const showBlack = Boolean(show && f.isBlacked && f.presentationHud && !f.pointerMode);
    previewCard.classList.toggle("is-blacked", showBlack);
    if (previewBlack) {
      previewBlack.hidden = !showBlack;
    }
    if (!show) {
      lastPreviewKey = "";
      revokeActiveBlob();
      hidePreviewCanvas();
      if (previewImg) {
        previewImg.hidden = true;
        previewImg.removeAttribute("src");
      }
      previewCard.classList.remove("is-loading", "is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
      ensureDebugHudTicker(false);
      renderDebugHud();
      syncTabletStage(f.latestState);
      return;
    }
    ensureDebugHudTicker(Boolean(f.pointerMode && debugHudEnabled));
    renderDebugHud();
    syncTabletStage(f.latestState);
    if (!showBlack) {
      syncPreviewForState(f.latestState, { force: !f.latestState && lastPreviewVersion < 0 });
    }
  }

  function renderPsf2Frame(decoded) {
    const canvas = ensurePreviewCanvas();
    const ctx = previewCanvasCtx;
    if (!ctx || typeof createImageBitmap !== "function") {
      if (decoded.keyframe && decoded.rects.length === 1) {
        handleLegacyPsf1Frame({
          mime: decoded.mime,
          version: decoded.version,
          payload: decoded.rects[0].payload,
        });
      }
      return;
    }
    const reqToken = ++previewLoadSeq;
    lastWsPreviewAt = Date.now();
    const rectDecodes = decoded.rects.map((r) =>
      createImageBitmap(new Blob([r.payload], { type: decoded.mime })).then((bmp) => ({
        x: r.x,
        y: r.y,
        w: r.w,
        h: r.h,
        bmp,
      }))
    );
    psf2DecodeQueue = psf2DecodeQueue
      .then(() => Promise.all(rectDecodes))
      .then((items) => {
        if (!previewVisible || (!decoded.keyframe && reqToken < previewLoadSeq - 4)) {
          items.forEach((it) => it.bmp && typeof it.bmp.close === "function" && it.bmp.close());
          return;
        }
        const sizeMismatch = canvas.width !== decoded.width || canvas.height !== decoded.height;
        if (!decoded.keyframe && (!hasCanvasKeyframe || sizeMismatch)) {
          // Never wipe the canvas or draw partial dirty tiles before a full keyframe at this size;
          // self-heal immediately by asking the server for a fresh keyframe.
          items.forEach((it) => it.bmp && typeof it.bmp.close === "function" && it.bmp.close());
          requestKeyframeIfNeeded();
          return;
        }
        if (sizeMismatch) {
          canvas.width = decoded.width;
          canvas.height = decoded.height;
        }
        if (decoded.keyframe) {
          hasCanvasKeyframe = true;
        }
        for (const it of items) {
          ctx.drawImage(it.bmp, it.x, it.y, it.w, it.h);
          if (typeof it.bmp.close === "function") {
            it.bmp.close();
          }
        }
        if (previewImg) {
          previewImg.hidden = true;
        }
        canvas.hidden = false;
        previewEmpty.hidden = true;
        previewCard.classList.remove("is-loading");
        previewCard.classList.add("is-loaded");
        if (previewSpinner) {
          previewSpinner.hidden = true;
        }
        const packetBytes = decoded.rects.reduce((sum, r) => sum + (r.payload ? r.payload.byteLength : 0), 14);
        recordRenderedFrame(packetBytes, decoded.keyframe ? "KF" : "Δ");
      })
      .catch(() => {});
  }

  function handleLegacyPsf1Frame(decoded) {
    const reqToken = ++previewLoadSeq;
    const blobUrl = URL.createObjectURL(new Blob([decoded.payload], { type: decoded.mime }));
    const img = ensurePreviewImg();
    const swapIn = () => {
      if (reqToken !== previewLoadSeq) {
        URL.revokeObjectURL(blobUrl);
        return;
      }
      const prevUrl = activeBlobUrl;
      activeBlobUrl = blobUrl;
      hidePreviewCanvas();
      img.src = blobUrl;
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
      if (prevUrl && prevUrl !== blobUrl) {
        URL.revokeObjectURL(prevUrl);
      }
      recordRenderedFrame(decoded.payload ? decoded.payload.byteLength : 0, "PSF1");
    };
    if (typeof Image === "function" && previewCard.classList.contains("is-loaded")) {
      const preloader = new Image();
      preloader.decoding = "async";
      preloader.onload = swapIn;
      preloader.onerror = () => URL.revokeObjectURL(blobUrl);
      preloader.src = blobUrl;
    } else {
      swapIn();
    }
  }

  function handleBinaryPreview(buffer) {
    const f = getFlags();
    if (!canShowPreview() || !previewVisible || (f.isBlacked && !f.pointerMode && f.presentationHud)) {
      return;
    }
    const decoded = decodeBinaryPreviewPacket(buffer);
    if (!decoded || decoded.version < lastPreviewVersion) {
      return;
    }
    lastPreviewVersion = decoded.version;
    lastPreviewKey = `live:${decoded.version}`;
    if (decoded.format === "psf2") {
      renderPsf2Frame(decoded);
      return;
    }
    handleLegacyPsf1Frame(decoded);
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });
  previewRefreshBtn.addEventListener("click", () => {
    loadPreviewFrame(undefined, { force: true });
  });

  if (nextPreviewImg) {
    nextPreviewImg.addEventListener("error", () => {
      nextPreviewImg.hidden = true;
      if (nextPreviewEmpty) {
        nextPreviewEmpty.textContent = "Thumbnail unavailable";
        nextPreviewEmpty.hidden = false;
      }
    });
  }

  if (tabletStageMq) {
    const onTabletMqChange = () => {
      updatePreviewVisibility();
      syncTabletStage(getFlags().latestState);
    };
    if (typeof tabletStageMq.addEventListener === "function") {
      tabletStageMq.addEventListener("change", onTabletMqChange);
    } else if (typeof tabletStageMq.addListener === "function") {
      tabletStageMq.addListener(onTabletMqChange);
    }
  }

  return {
    canShowPreview,
    renderWindowIcon,
    loadPreviewFrame,
    syncPreviewForState,
    updatePreviewVisibility,
    syncTabletStage,
    handleBinaryPreview,
    updateDebugNetworkStats({ rttMs, jitterMs, transport } = {}) {
      if (typeof rttMs === "number" && Number.isFinite(rttMs)) {
        if (debugRttMs !== null) {
          const diff = Math.abs(rttMs - debugRttMs);
          debugJitterMs = debugJitterMs === null ? diff : debugJitterMs + (diff - debugJitterMs) / 8;
        }
        debugRttMs = rttMs;
      }
      if (typeof jitterMs === "number" && Number.isFinite(jitterMs)) {
        debugJitterMs = jitterMs;
      }
      if (transport) {
        debugTransport = String(transport).toUpperCase();
      }
      renderDebugHud();
    },
    resetForModeSwitch() {
      abortInFlightPreview();
      lastPreviewKey = "";
      lastPreviewVersion = -1;
      currentZoomScale = 1.0;
      renderedFrameEvents.length = 0;
      debugLastFrameType = "";
      revokeActiveBlob();
      renderDebugHud();
    },
    setInspectZoomScale(scale) {
      const next = Math.min(5, Math.max(1, Number(scale) || 1));
      const prevTier = getCurrentTier();
      currentZoomScale = next;
      const nextTier = getCurrentTier();
      if (nextTier !== prevTier && !getFlags().pointerMode) {
        lastPreviewKey = "";
        syncPreviewForState(getFlags().latestState);
      }
    },
    getCurrentTier,
    resetPreviewVersion() {
      abortInFlightPreview();
      lastPreviewVersion = -1;
      lastPreviewKey = "";
    },
    hideAll() {
      abortInFlightPreview();
      ensureDebugHudTicker(false);
      if (previewDebugHudEl) {
        previewDebugHudEl.hidden = true;
      }
      hidePreviewCanvas();
      if (presenterStage) {
        presenterStage.hidden = true;
        presenterStage.classList.remove("is-tablet-stage", "no-current-preview");
      }
      previewCard.hidden = true;
      if (nextPreviewCard) {
        nextPreviewCard.hidden = true;
      }
      if (stageNotesCard) {
        stageNotesCard.hidden = true;
      }
      clearNextPreviewImg();
      revokeActiveBlob();
    },
  };
}
