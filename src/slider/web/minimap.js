// Interactive Zoom Minimap shared by Remote Preview and Presentation Slide Paint

import { el } from "./dom_utils.js";
import { t } from "./i18n.js";

export function computeMinimapViewport({
  scale,
  tx,
  ty,
  containerW,
  containerH,
  originMode = "center",
}) {
  const s = Math.max(1, Number(scale) || 1);
  const w = Math.max(1, Number(containerW) || 1);
  const h = Math.max(1, Number(containerH) || 1);
  const widthPct = Math.min(100, Math.max(8, 100 / s));
  const heightPct = Math.min(100, Math.max(8, 100 / s));

  let leftFrac = 0;
  let topFrac = 0;
  if (originMode === "topleft") {
    leftFrac = Math.min(1 - 1 / s, Math.max(0, -(Number(tx) || 0) / (w * s)));
    topFrac = Math.min(1 - 1 / s, Math.max(0, -(Number(ty) || 0) / (h * s)));
  } else {
    // CSS transform-origin: center -> translate3d(tx, ty, 0) scale(s)
    // Top-left visible corner in unscaled coords is: x0 = w/2 - (w/2 + tx)/s
    const visX = w / 2 - (w / 2 + (Number(tx) || 0)) / s;
    const visY = h / 2 - (h / 2 + (Number(ty) || 0)) / s;
    leftFrac = Math.min(1 - 1 / s, Math.max(0, visX / w));
    topFrac = Math.min(1 - 1 / s, Math.max(0, visY / h));
  }
  return {
    leftPct: Number((leftFrac * 100).toFixed(2)),
    topPct: Number((topFrac * 100).toFixed(2)),
    widthPct: Number(widthPct.toFixed(2)),
    heightPct: Number(heightPct.toFixed(2)),
  };
}

export function minimapPointToPan({
  normX,
  normY,
  scale,
  containerW,
  containerH,
  originMode = "center",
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
  // Center origin: center of viewport shows (nx*w, ny*h) -> tx = (0.5 - nx) * w * s
  const maxX = Math.max(0, (w * (s - 1)) / 2);
  const maxY = Math.max(0, (h * (s - 1)) / 2);
  return {
    tx: Math.max(-maxX, Math.min(maxX, (0.5 - nx) * w * s)),
    ty: Math.max(-maxY, Math.min(maxY, (0.5 - ny) * h * s)),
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

  let lastState = { scale: 1, tx: 0, ty: 0, containerW: 360, containerH: 220 };
  let lastDrawAt = 0;
  let dragging = false;

  function drawThumbnail(force = false) {
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (!force && now - lastDrawAt < 180) {
      return;
    }
    lastDrawAt = now;
    if (typeof canvas.getContext !== "function") {
      return;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return;
    }
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const nodes = typeof getSourceNodes === "function" ? getSourceNodes() : [];
    for (const src of nodes) {
      if (!src || src.hidden) {
        continue;
      }
      const sw = src.naturalWidth || src.width || 0;
      const sh = src.naturalHeight || src.height || 0;
      if (sw > 0 && sh > 0) {
        try {
          ctx.drawImage(src, 0, 0, canvas.width, canvas.height);
        } catch {
          // ignore cross-origin or mid-load image errors
        }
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
    update({ scale, tx, ty, containerW, containerH, forceRedraw = false }) {
      lastState = { scale, tx, ty, containerW, containerH };
      const visible = (Number(scale) || 1) > 1.04;
      rootEl.hidden = !visible;
      if (!visible) {
        return;
      }
      const vp = computeMinimapViewport({ scale, tx, ty, containerW, containerH, originMode });
      rectEl.style.left = `${vp.leftPct}%`;
      rectEl.style.top = `${vp.topPct}%`;
      rectEl.style.width = `${vp.widthPct}%`;
      rectEl.style.height = `${vp.heightPct}%`;
      drawThumbnail(forceRedraw);
    },
    hide() {
      rootEl.hidden = true;
    },
  };
}
