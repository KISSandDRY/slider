// Interactive Zoom Minimap shared by Remote Preview and Presentation Slide Paint

import { el } from "./dom_utils.js";
import { t } from "./i18n.js";

export const MINIMAP_OVERSCROLL_FRAC = 0.3;

export function computeImagePanBounds({
  scale,
  containerW,
  containerH,
  mediaW = 0,
  mediaH = 0,
  overscrollFrac = null,
}) {
  const s = Math.max(1, Number(scale) || 1);
  const cw = Math.max(1, Number(containerW) || 1);
  const ch = Math.max(1, Number(containerH) || 1);
  let drawW = cw;
  let drawH = ch;
  const hasMedia = mediaW > 0 && mediaH > 0;
  if (hasMedia) {
    const cRatio = cw / ch;
    const mRatio = mediaW / mediaH;
    if (mRatio > cRatio) {
      drawW = cw;
      drawH = cw / mRatio;
    } else {
      drawH = ch;
      drawW = ch * mRatio;
    }
  }
  // When image dimensions are known (object-fit: contain), clamp to image bounds + 30% overscroll margin.
  const defaultOv = hasMedia ? MINIMAP_OVERSCROLL_FRAC : 0;
  const ov = Math.max(0, Math.min(0.6, overscrollFrac === null ? defaultOv : Number(overscrollFrac) || 0));
  const halfScaledW = (drawW * s) / 2;
  const halfScaledH = (drawH * s) / 2;
  const halfCardW = cw / 2;
  const halfCardH = ch / 2;
  const maxX = Math.max(0, halfScaledW - halfCardW) + drawW * ov;
  const maxY = Math.max(0, halfScaledH - halfCardH) + drawH * ov;
  return { drawW, drawH, maxX, maxY };
}

export function computeMinimapViewport({
  scale,
  tx,
  ty,
  containerW,
  containerH,
  mediaW = 0,
  mediaH = 0,
  originMode = "center",
}) {
  const s = Math.max(1, Number(scale) || 1);
  const w = Math.max(1, Number(containerW) || 1);
  const h = Math.max(1, Number(containerH) || 1);
  const { drawW, drawH } = computeImagePanBounds({
    scale: s,
    containerW: w,
    containerH: h,
    mediaW,
    mediaH,
  });
  const offX = (w - drawW) / 2;
  const offY = (h - drawH) / 2;

  if (originMode === "topleft") {
    const widthPct = Math.min(100, Math.max(8, 100 / s));
    const heightPct = Math.min(100, Math.max(8, 100 / s));
    const leftFrac = Math.min(1 - 1 / s, Math.max(0, -(Number(tx) || 0) / (w * s)));
    const topFrac = Math.min(1 - 1 / s, Math.max(0, -(Number(ty) || 0) / (h * s)));
    return {
      leftPct: Number((leftFrac * 100).toFixed(2)),
      topPct: Number((topFrac * 100).toFixed(2)),
      widthPct: Number(widthPct.toFixed(2)),
      heightPct: Number(heightPct.toFixed(2)),
    };
  }

  // Center origin: visible container span in unscaled image coordinates
  const visLeft = w / 2 - (w / 2 + (Number(tx) || 0)) / s;
  const visTop = h / 2 - (h / 2 + (Number(ty) || 0)) / s;
  const visW = w / s;
  const visH = h / s;
  const relW = Math.min(1, Math.max(0.08, visW / drawW));
  const relH = Math.min(1, Math.max(0.08, visH / drawH));
  const rawLeft = (visLeft - offX) / drawW;
  const rawTop = (visTop - offY) / drawH;
  const leftFrac = Math.min(1 - relW, Math.max(0, rawLeft));
  const topFrac = Math.min(1 - relH, Math.max(0, rawTop));
  return {
    leftPct: Number((leftFrac * 100).toFixed(2)),
    topPct: Number((topFrac * 100).toFixed(2)),
    widthPct: Number((relW * 100).toFixed(2)),
    heightPct: Number((relH * 100).toFixed(2)),
  };
}

export function minimapPointToPan({
  normX,
  normY,
  scale,
  containerW,
  containerH,
  mediaW = 0,
  mediaH = 0,
  originMode = "center",
  overscrollFrac = null,
}) {
  const s = Math.max(1, Number(scale) || 1);
  const w = Math.max(1, Number(containerW) || 1);
  const h = Math.max(1, Number(containerH) || 1);
  const nxRaw = Number(normX);
  const nyRaw = Number(normY);
  const nx = Math.min(1, Math.max(0, Number.isFinite(nxRaw) ? nxRaw : 0.5));
  const ny = Math.min(1, Math.max(0, Number.isFinite(nyRaw) ? nyRaw : 0.5));

  if (originMode === "topleft") {
    const rawX = w / 2 - nx * w * s;
    const rawY = h / 2 - ny * h * s;
    return {
      tx: Math.min(0, Math.max(w - w * s, rawX)),
      ty: Math.min(0, Math.max(h - h * s, rawY)),
    };
  }
  const { drawW, drawH, maxX, maxY } = computeImagePanBounds({
    scale: s,
    containerW: w,
    containerH: h,
    mediaW,
    mediaH,
    overscrollFrac,
  });
  // Center viewport on normalized image point (nx, ny) within the actual rendered image rect
  const rawTx = (0.5 - nx) * drawW * s;
  const rawTy = (0.5 - ny) * drawH * s;
  return {
    tx: Math.max(-maxX, Math.min(maxX, rawTx)),
    ty: Math.max(-maxY, Math.min(maxY, rawTy)),
  };
}

export function createZoomMinimap({
  containerEl,
  getSourceNodes,
  originMode = "center",
  onPanTo,
}) {
  if (!containerEl || typeof document === "undefined") {
    return { update() {}, hide() {}, element: null };
  }

  const canvas = el("canvas", { className: "zoom-minimap-canvas" });
  canvas.width = 160;
  canvas.height = 96;
  const rectEl = el("div", { className: "zoom-minimap-rect" });
  const rootEl = el(
    "div",
    {
      className: "zoom-minimap",
      hidden: true,
      role: "region",
      "aria-label": t("minimap_label", "Zoom minimap"),
    },
    canvas,
    rectEl
  );
  containerEl.appendChild(rootEl);

  let lastState = { scale: 1, tx: 0, ty: 0, containerW: 360, containerH: 220, mediaW: 0, mediaH: 0 };
  let lastDrawAt = 0;
  let hasDrawnOnce = false;
  let dragging = false;

  function resolveMediaSize() {
    const nodes = typeof getSourceNodes === "function" ? getSourceNodes() : [];
    for (const src of nodes) {
      if (!src || src.hidden) continue;
      const sw = src.naturalWidth || src.width || 0;
      const sh = src.naturalHeight || src.height || 0;
      if (sw > 0 && sh > 0) {
        return { mediaW: sw, mediaH: sh };
      }
    }
    return { mediaW: 0, mediaH: 0 };
  }

  function drawThumbnail(force = false) {
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (!force && hasDrawnOnce && now - lastDrawAt < 180) {
      return;
    }
    if (typeof canvas.getContext !== "function") {
      return;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return;
    }
    const nodes = typeof getSourceNodes === "function" ? getSourceNodes() : [];
    const readyNodes = [];
    for (const src of nodes) {
      if (!src || src.hidden) continue;
      if (src.complete === false) continue;
      const sw = src.naturalWidth || src.width || 0;
      const sh = src.naturalHeight || src.height || 0;
      if (sw > 0 && sh > 0) {
        readyNodes.push(src);
      }
    }
    if (readyNodes.length === 0) {
      return;
    }
    lastDrawAt = now;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    for (const src of readyNodes) {
      try {
        ctx.drawImage(src, 0, 0, canvas.width, canvas.height);
        hasDrawnOnce = true;
      } catch {
        // ignore cross-origin or mid-load image errors
      }
    }
  }

  function panFromClientPoint(clientX, clientY) {
    if (typeof rootEl.getBoundingClientRect !== "function" || typeof onPanTo !== "function") {
      return;
    }
    const r = rootEl.getBoundingClientRect();
    if (!r || r.width <= 0 || r.height <= 0) {
      return;
    }
    const normX = (clientX - r.left) / r.width;
    const normY = (clientY - r.top) / r.height;
    const next = minimapPointToPan({
      normX,
      normY,
      scale: lastState.scale,
      containerW: lastState.containerW,
      containerH: lastState.containerH,
      mediaW: lastState.mediaW,
      mediaH: lastState.mediaH,
      originMode,
    });
    onPanTo(next.tx, next.ty);
  }

  const stopEvt = (e) => {
    if (typeof e.stopPropagation === "function") {
      e.stopPropagation();
    }
    if (typeof e.preventDefault === "function") {
      e.preventDefault();
    }
  };

  rootEl.addEventListener("pointerdown", (e) => {
    stopEvt(e);
    dragging = true;
    if (typeof rootEl.setPointerCapture === "function" && e.pointerId !== undefined) {
      try {
        rootEl.setPointerCapture(e.pointerId);
      } catch {
        // ignore
      }
    }
    panFromClientPoint(e.clientX, e.clientY);
  });
  rootEl.addEventListener("pointermove", (e) => {
    if (!dragging) {
      return;
    }
    stopEvt(e);
    panFromClientPoint(e.clientX, e.clientY);
  });
  const endDrag = (e) => {
    if (!dragging) {
      return;
    }
    stopEvt(e);
    dragging = false;
  };
  rootEl.addEventListener("pointerup", endDrag);
  rootEl.addEventListener("pointercancel", endDrag);
  // Prevent touch events from leaking through to remote touchpad or paint canvas
  rootEl.addEventListener("touchstart", (e) => {
    stopEvt(e);
    if (e.touches && e.touches[0]) {
      dragging = true;
      panFromClientPoint(e.touches[0].clientX, e.touches[0].clientY);
    }
  }, { passive: false });
  rootEl.addEventListener("touchmove", (e) => {
    if (!dragging) {
      return;
    }
    stopEvt(e);
    if (e.touches && e.touches[0]) {
      panFromClientPoint(e.touches[0].clientX, e.touches[0].clientY);
    }
  }, { passive: false });
  rootEl.addEventListener("touchend", endDrag, { passive: false });

  return {
    element: rootEl,
    update({ scale, tx, ty, containerW, containerH, mediaW = 0, mediaH = 0, forceRedraw = false }) {
      const detected = mediaW > 0 && mediaH > 0 ? { mediaW, mediaH } : resolveMediaSize();
      lastState = {
        scale,
        tx,
        ty,
        containerW,
        containerH,
        mediaW: detected.mediaW,
        mediaH: detected.mediaH,
      };
      const visible = (Number(scale) || 1) > 1.04;
      const wasHidden = rootEl.hidden;
      rootEl.hidden = !visible;
      if (!visible) {
        return;
      }
      let resized = false;
      if (detected.mediaW > 0 && detected.mediaH > 0) {
        const aspect = Math.max(0.6, Math.min(2.4, detected.mediaW / detected.mediaH));
        const targetW = 160;
        const targetH = Math.max(66, Math.min(130, Math.round(targetW / aspect)));
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
          resized = true;
        }
        const boxH = Math.max(58, Math.min(110, Math.round(136 / aspect)));
        const nextBoxH = `${boxH}px`;
        if (rootEl.style.height !== nextBoxH) {
          rootEl.style.height = nextBoxH;
        }
      }
      const vp = computeMinimapViewport({
        scale,
        tx,
        ty,
        containerW,
        containerH,
        mediaW: detected.mediaW,
        mediaH: detected.mediaH,
        originMode,
      });
      rectEl.style.left = `${vp.leftPct}%`;
      rectEl.style.top = `${vp.topPct}%`;
      rectEl.style.width = `${vp.widthPct}%`;
      rectEl.style.height = `${vp.heightPct}%`;
      drawThumbnail(forceRedraw || resized || wasHidden);
    },
    hide() {
      rootEl.hidden = true;
    },
  };
}
