// Interactive slide annotation (Pen, Translucent Highlighter, Live Visual Laser) canvas controller

import { el, isModalVisible, safeStorageGet, safeStorageSet } from "./dom_utils.js";
import { t } from "./i18n.js";
import { createZoomMinimap } from "./minimap.js";
import { computeClientPreviewTier } from "./presenter_stage.js";

const PALETTE_COLORS = ["#ef4444", "#facc15", "#38bdf8", "#4ade80", "#ffffff", "#0f172a"];
export const STYLUS_PRESSURE_PREF_KEY = "slider_stylus_pressure";

export function isLightThemeActive() {
  if (typeof document === "undefined" || !document.documentElement) {
    return false;
  }
  const attr = document.documentElement.getAttribute("data-theme") || "dark";
  if (attr === "light") {
    return true;
  }
  if (attr === "system" && typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return Boolean(window.matchMedia("(prefers-color-scheme: light)").matches);
  }
  return false;
}

export function extractStylusPressure(e) {
  if (!e || typeof e.pressure !== "number" || !Number.isFinite(e.pressure)) {
    return null;
  }
  const isPen = e.pointerType === "pen";
  // Mouse / finger touch typically reports constant 0.0 or 0.5; only modulate when real stylus/pressure is present
  if (!isPen && (e.pressure <= 0 || e.pressure === 0.5 || e.pressure >= 1.0)) {
    return null;
  }
  if (e.pressure <= 0) {
    return null;
  }
  // Map pressure [0.05..1.0] smoothly into stroke width multiplier [0.35..1.75]
  const clamped = Math.min(1.0, Math.max(0.05, e.pressure));
  return Number((0.35 + clamped * 1.4).toFixed(3));
}

const SIZE_LEVELS = [
  { id: "S", pen: 0.0035, highlighter: 0.02, eraser: 0.018, laser: 0.7, dotCls: "size-dot-sm" },
  { id: "M", pen: 0.006, highlighter: 0.032, eraser: 0.032, laser: 1.0, dotCls: "size-dot-md" },
  { id: "L", pen: 0.011, highlighter: 0.048, eraser: 0.055, laser: 1.5, dotCls: "size-dot-lg" },
];

const TOOL_META = {
  pen: {
    label: "Pen",
    paths: ["M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"],
  },
  highlighter: {
    label: "Highlight",
    paths: [
      "m9 11-6 6v3h9l3-3",
      "m22 12-4.6 4.6a2 2 0 0 1-2.8 0l-5.2-5.2a2 2 0 0 1 0-2.8L14 4",
    ],
  },
  eraser: {
    label: "Eraser",
    paths: [
      "m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21",
      "M22 21H7",
      "m5 11 9 9",
    ],
  },
  laser: {
    label: "Laser",
    paths: ["M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16Z", "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z"],
  },
};

function pointHitsEraserPolyline(px, py, eraserPts, rSq) {
  if (eraserPts.length === 1) {
    const dx = px - eraserPts[0][0];
    const dy = py - eraserPts[0][1];
    return dx * dx + dy * dy <= rSq;
  }
  for (let i = 0; i < eraserPts.length - 1; i += 1) {
    const ax = eraserPts[i][0];
    const ay = eraserPts[i][1];
    const bx = eraserPts[i + 1][0];
    const by = eraserPts[i + 1][1];
    const abx = bx - ax;
    const aby = by - ay;
    const abLenSq = abx * abx + aby * aby;
    let dx;
    let dy;
    if (abLenSq <= 1e-12) {
      dx = px - ax;
      dy = py - ay;
    } else {
      const t = Math.max(0, Math.min(1, ((px - ax) * abx + (py - ay) * aby) / abLenSq));
      dx = px - (ax + t * abx);
      dy = py - (ay + t * aby);
    }
    if (dx * dx + dy * dy <= rSq) {
      return true;
    }
  }
  return false;
}

export function eraseStrokesAt(strokeList, eraserPts, radius, { selfIp = "", allowAll = true } = {}) {
  if (!Array.isArray(strokeList) || strokeList.length === 0 || !Array.isArray(eraserPts) || eraserPts.length === 0) {
    return { strokes: strokeList || [], changed: false };
  }
  const rad = Math.min(0.08, Math.max(0.008, Number(radius) || 0.032));
  const next = [];
  let changed = false;
  let splitSeq = 0;
  for (let i = 0; i < strokeList.length; i += 1) {
    const s = strokeList[i];
    const pts = Array.isArray(s.points) ? s.points : [];
    const author = String(s.author || s.client_id || "");
    if (!allowAll && selfIp && author && author !== selfIp) {
      next.push(s);
      continue;
    }
    const effR = rad + (Number(s.width) || 0.005) * 0.5;
    const rSq = effR * effR;
    const runs = [];
    let cur = [];
    let anyHit = false;
    for (let j = 0; j < pts.length; j += 1) {
      const pt = pts[j];
      if (pointHitsEraserPolyline(pt[0], pt[1], eraserPts, rSq)) {
        anyHit = true;
        if (cur.length > 0) {
          runs.push(cur);
          cur = [];
        }
      } else {
        cur.push(pt);
      }
    }
    if (cur.length > 0) {
      runs.push(cur);
    }
    if (!anyHit) {
      next.push(s);
      continue;
    }
    changed = true;
    const surviving = runs.filter((r) => r.length >= 2 || pts.length === 1);
    for (let k = 0; k < surviving.length; k += 1) {
      splitSeq += 1;
      next.push({
        ...s,
        id: surviving.length === 1 ? s.id : `${s.id}_e${splitSeq}`,
        points: surviving[k],
      });
    }
  }
  return { strokes: next, changed };
}

function renderToolIconSvg(target, paths) {
  if (!target) return;
  if (typeof document === "undefined" || typeof document.createElementNS !== "function") {
    target.textContent = "";
    return;
  }
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "ui-svg-icon ui-svg-sm");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths || []) {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    svg.appendChild(p);
  }
  target.replaceChildren(svg);
}

function parseHexLuminance(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
  if (!m) return 0.3;
  const n = parseInt(m[1], 16);
  const r = ((n >> 16) & 255) / 255;
  const g = ((n >> 8) & 255) / 255;
  const b = (n & 255) / 255;
  return 0.299 * r + 0.587 * g + 0.114 * b;
}

function drawRoundedPill(ctx, x, y, w, h, r) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

export function drawFloatingAuthorTags(
  ctx,
  drawers,
  w,
  h,
  scale,
  excludeIp = "",
  excludeName = ""
) {
  if (!ctx || !Array.isArray(drawers) || drawers.length === 0) {
    return;
  }
  const selfIp = String(excludeIp || "").trim();
  const selfName = String(excludeName || "").trim().toLowerCase();
  const visible =
    selfIp || selfName
      ? drawers.filter((d) => {
          const dIp = String(d.client_id || d.ip || "").trim();
          const dName = String(d.client_name || d.name || "").trim().toLowerCase();
          if (selfIp && dIp && dIp === selfIp) {
            return false;
          }
          if (selfName && dName && dName === selfName) {
            return false;
          }
          return true;
        })
      : drawers;
  if (visible.length === 0) {
    return;
  }
  const fontPx = Math.max(11, Math.min(15, Math.round(scale * 0.024)));
  const padX = Math.round(fontPx * 0.65);
  const pillH = fontPx + 10;
  ctx.save();
  ctx.font = `700 ${fontPx}px system-ui, -apple-system, sans-serif`;
  ctx.textBaseline = "middle";
  for (const drawer of visible.slice(0, 6)) {
    const label = String(drawer.client_name || drawer.name || "").trim().slice(0, 20);
    if (!label) continue;
    const col = String(drawer.color || "#3b82f6");
    const textW =
      typeof ctx.measureText === "function" ? ctx.measureText(label).width : label.length * fontPx * 0.6;
    const pillW = Math.max(36, Math.ceil(textW + padX * 2));
    const tipX = Number(drawer.x ?? 0.5) * w;
    const tipY = Number(drawer.y ?? 0.5) * h;
    const px = Math.min(Math.max(8, tipX + 12), Math.max(8, w - pillW - 8));
    const py = Math.min(Math.max(8, tipY - pillH - 10), Math.max(8, h - pillH - 8));

    drawRoundedPill(ctx, px, py, pillW, pillH, pillH / 2);
    ctx.fillStyle = col;
    ctx.globalAlpha = 0.94;
    ctx.fill();
    ctx.lineWidth = 1.25;
    ctx.strokeStyle = "rgba(255,255,255,0.45)";
    ctx.stroke();

    ctx.globalAlpha = 1;
    ctx.fillStyle = parseHexLuminance(col) > 0.62 ? "#0f172a" : "#ffffff";
    ctx.fillText(label, px + padX, py + pillH / 2 + 0.5);
  }
  ctx.restore();
}

const MIN_ANNOTATE_SCALE = 1.0;
const MAX_ANNOTATE_SCALE = 4.0;

export function clampAnnotatePan(panX, panY, scale, stageW, stageH) {
  const s = Math.max(MIN_ANNOTATE_SCALE, Math.min(MAX_ANNOTATE_SCALE, Number(scale) || 1));
  if (s <= 1.001 || stageW <= 0 || stageH <= 0) {
    return { scale: 1, panX: 0, panY: 0 };
  }
  const minX = stageW - stageW * s;
  const minY = stageH - stageH * s;
  return {
    scale: s,
    panX: Math.min(0, Math.max(minX, Number(panX) || 0)),
    panY: Math.min(0, Math.max(minY, Number(panY) || 0)),
  };
}

export function transformViewportPoint(
  clientX,
  clientY,
  stageRect,
  viewport = null,
  { rejectOutside = false } = {}
) {
  if (!stageRect || stageRect.width <= 0 || stageRect.height <= 0) {
    return null;
  }
  const scale = viewport && viewport.scale > 1 ? viewport.scale : 1;
  const panX = viewport ? Number(viewport.panX) || 0 : 0;
  const panY = viewport ? Number(viewport.panY) || 0 : 0;
  const localX = (clientX - stageRect.left - panX) / scale;
  const localY = (clientY - stageRect.top - panY) / scale;
  if (
    rejectOutside &&
    (clientX < stageRect.left ||
      clientX > stageRect.left + stageRect.width ||
      clientY < stageRect.top ||
      clientY > stageRect.top + stageRect.height ||
      localX < 0 ||
      localX > stageRect.width ||
      localY < 0 ||
      localY > stageRect.height)
  ) {
    return null;
  }
  const x = Math.min(1, Math.max(0, localX / stageRect.width));
  const y = Math.min(1, Math.max(0, localY / stageRect.height));
  return [Number(x.toFixed(5)), Number(y.toFixed(5))];
}

export function normalizeCanvasPoint(clientX, clientY, rect) {
  return transformViewportPoint(clientX, clientY, rect, null);
}

export function strokeWidthForTool(tool, sizeIdx) {
  const idx = Math.max(0, Math.min(SIZE_LEVELS.length - 1, sizeIdx | 0));
  const level = SIZE_LEVELS[idx];
  return tool === "highlighter" ? level.highlighter : level.pen;
}

export function createAnnotateController({
  basePath,
  sendWs,
  isWsOpen,
  postJson,
  openModal,
  closeModal,
  haptic,
  onTriggerAction,
  onEnsureWs,
  isAdmin = () => false,
  getSelfIp = () => "",
  getSelfName = () => "",
  showToast = () => {},
}) {
  const modal = document.getElementById("annotate-modal");
  const overlayWarnEl = document.getElementById("annotate-overlay-warn");
  const stageEl = document.getElementById("annotate-stage");
  const viewportEl = document.getElementById("annotate-viewport");
  const canvas = document.getElementById("annotate-canvas");
  const stageInkCanvas = document.getElementById("stage-ink-overlay");
  const moderateBtn = document.getElementById("annotate-moderate-btn");
  const modBarEl = document.getElementById("annotate-mod-bar");
  const modDrawersEl = document.getElementById("annotate-mod-drawers");
  const modActionsEl = document.getElementById("annotate-mod-actions");
  const modSelectedEl = document.getElementById("annotate-mod-selected");
  const modDeleteBtn = document.getElementById("annotate-mod-del-stroke");
  const modClearClientBtn = document.getElementById("annotate-mod-clear-client");
  const modBlockBtn = document.getElementById("annotate-mod-block-client");
  const bgImg = document.getElementById("annotate-bg-img");
  const slideLabelEl = document.getElementById("annotate-slide-label");
  const prevBtn = document.getElementById("annotate-prev-btn");
  const nextBtn = document.getElementById("annotate-next-btn");
  const sizeGroup = document.getElementById("annotate-sizes");
  const sizeAnchorEl = document.getElementById("annotate-size-anchor");
  const settingsStylusPressureBtn = document.getElementById("settings-stylus-pressure-btn");
  const dragHandle = document.getElementById("annotate-drag-handle");
  const undoBtn = document.getElementById("annotate-undo-btn");
  const clearSlideBtn = document.getElementById("annotate-clear-slide-btn");
  const clearAllBtn = document.getElementById("annotate-clear-all-btn");
  const toolGroup = document.getElementById("annotate-tools");
  const colorGroup = document.getElementById("annotate-colors");
  const zoomBtn = document.getElementById("annotate-zoom-btn");
  const zoomLabelEl = document.getElementById("annotate-zoom-label");
  const toolIconEl = document.getElementById("annotate-tool-icon");
  const toolLabelEl = document.getElementById("annotate-tool-label");
  const colorPreviewEl = document.getElementById("annotate-color-preview");
  const sizePreviewEl = document.getElementById("annotate-size-preview");
  const popovers = [
    {
      toggle: document.getElementById("annotate-tool-toggle"),
      panel: document.getElementById("annotate-tool-popover"),
    },
    {
      toggle: document.getElementById("annotate-color-toggle"),
      panel: document.getElementById("annotate-color-popover"),
    },
    {
      toggle: document.getElementById("annotate-size-toggle"),
      panel: document.getElementById("annotate-size-popover"),
    },
    {
      toggle: document.getElementById("annotate-clear-toggle"),
      panel: document.getElementById("annotate-clear-popover"),
    },
  ].filter((p) => p.toggle && p.panel);

  let activeTool = "pen";
  let activeColor = PALETTE_COLORS[0];
  let sizeIdx = 1;
  let stylusPressureEnabled =
    safeStorageGet(
      typeof localStorage !== "undefined" ? localStorage : null,
      STYLUS_PRESSURE_PREF_KEY,
      "0"
    ) === "1";
  let currentSlideKey = "0:1";
  let strokes = [];
  let maxPointsPerStroke = 1000;
  let limitToastShownForStroke = "";
  let committedCanvas = null;
  let committedCtx = null;
  let committedDirty = true;
  let committedKey = "";
  let hlScratchCanvas = null;
  let hlScratchCtx = null;
  let laserState = { active: false, x: 0.5, y: 0.5, color: "#ef4444", size: 1.0 };
  let activePointerId = null;
  let activeStrokeId = null;
  let activeStrokeStartedAt = 0;
  let pendingPoints = [];
  let pendingErasePoints = [];
  let eraseFlushTimer = null;
  let eraserCursor = null;
  let flushTimer = null;
  let lastLaserSentAt = 0;
  let strokeSeq = 0;
  let cachedStageRect = null;
  let drawRafId = null;
  let laserHttpInFlight = false;
  let queuedLaserHttpPayload = null;
  let lastBgSrc = "";
  let lastBgTier = "";
  let bgLoadSeq = 0;
  let zoomUpgradeTimer = null;
  let latestPresenterState = null;
  let vpScale = 1.0;
  let vpPanX = 0;
  let vpPanY = 0;
  const activeTouches = new Map();
  let pinchState = null;
  let pinchCooldownUntil = 0;
  let hasSyncedSlideKey = false;
  let lastSyncedPresenterKey = "";
  let lastStageAr = 0;
  let moderationMode = false;
  let selectedStrokeId = null;
  let selectedAuthorIp = "";
  let selectedAuthorName = "";
  let blockedClientsMap = new Map();
  let activeDrawers = [];
  let activeDrawersClearTimer = null;
  let initialFetched = false;
  const checkAdmin = typeof isAdmin === "function" ? isAdmin : () => Boolean(isAdmin);

  const zoomMinimap = createZoomMinimap({
    containerEl: stageEl,
    getSourceNodes: () => [bgImg, canvas],
    originMode: "topleft",
    onPanTo: (tx, ty) => setViewport(vpScale, tx, ty),
  });

  function syncThemeInkSwatch() {
    if (!colorGroup) {
      return;
    }
    const swatches = colorGroup.querySelectorAll("[data-annotate-color]");
    const contrastSwatch = swatches[swatches.length - 1];
    if (!contrastSwatch) {
      return;
    }
    const light = isLightThemeActive();
    const targetColor = light ? "#0f172a" : "#ffffff";
    const oldColor = contrastSwatch.getAttribute("data-annotate-color");
    if (oldColor !== targetColor) {
      contrastSwatch.setAttribute("data-annotate-color", targetColor);
      contrastSwatch.setAttribute("aria-label", light ? "Black" : "White");
      contrastSwatch.style.backgroundColor = targetColor;
      if (activeColor === oldColor) {
        activeColor = targetColor;
      }
      syncToolbarUi();
    }
  }

  const isOpen = () => isModalVisible(modal);

  function closePopovers() {
    for (const p of popovers) {
      p.panel.hidden = true;
      if (p.panel.style) {
        p.panel.style.transform = "";
      }
      p.toggle.setAttribute("aria-expanded", "false");
    }
  }

  function clampPopoverToViewport(panel) {
    if (!panel || !panel.style || typeof panel.getBoundingClientRect !== "function") {
      return;
    }
    panel.style.transform = "";
    const vw = typeof window !== "undefined" ? window.innerWidth || 0 : 0;
    if (vw <= 0) {
      return;
    }
    const pad = 8;
    const rect = panel.getBoundingClientRect();
    let shiftX = 0;
    if (rect.left < pad) {
      shiftX = pad - rect.left;
    } else if (rect.right > vw - pad) {
      shiftX = vw - pad - rect.right;
    }
    if (shiftX !== 0) {
      const isRightAligned =
        panel.classList && panel.classList.contains("annotate-popover-right");
      panel.style.transform = isRightAligned
        ? `translateX(${Math.round(shiftX)}px)`
        : `translateX(calc(-50% + ${Math.round(shiftX)}px))`;
    }
  }

  function refreshStageRect() {
    const target = stageEl || canvas;
    cachedStageRect =
      target && typeof target.getBoundingClientRect === "function"
        ? target.getBoundingClientRect()
        : null;
    return cachedStageRect;
  }

  function syncStageAspectFromImg(imgEl) {
    if (!stageEl || !stageEl.style || !imgEl) {
      return;
    }
    const nw = Number(imgEl.naturalWidth) || 0;
    const nh = Number(imgEl.naturalHeight) || 0;
    if (nw <= 0 || nh <= 0) {
      return;
    }
    const ar = Math.max(0.4, Math.min(3.0, nw / nh));
    if (Math.abs(ar - lastStageAr) > 0.002) {
      lastStageAr = ar;
      stageEl.style.setProperty("--stage-ar", ar.toFixed(6));
      refreshStageRect();
      if (vpScale > 1.001) {
        setViewport(vpScale, vpPanX, vpPanY);
      } else {
        applyViewportTransform();
      }
      scheduleDraw();
    }
  }

  function applyViewportTransform() {
    if (viewportEl && viewportEl.style) {
      viewportEl.style.transform =
        vpScale <= 1.001
          ? ""
          : `translate3d(${vpPanX.toFixed(1)}px, ${vpPanY.toFixed(1)}px, 0) scale(${vpScale.toFixed(4)})`;
    }
    if (zoomBtn) {
      const pct = Math.round(vpScale * 100);
      if (zoomLabelEl) {
        zoomLabelEl.textContent = `${pct}%`;
      } else {
        zoomBtn.textContent = `${pct}%`;
      }
      zoomBtn.classList.toggle("is-zoomed", vpScale > 1.01);
    }
    const rect = cachedStageRect || refreshStageRect();
    zoomMinimap.update({
      scale: vpScale,
      tx: vpPanX,
      ty: vpPanY,
      containerW: rect ? rect.width : 1000,
      containerH: rect ? rect.height : 562,
    });
  }

  function resetZoom() {
    vpScale = 1.0;
    vpPanX = 0;
    vpPanY = 0;
    pinchState = null;
    applyViewportTransform();
  }

  function setViewport(nextScale, nextPanX, nextPanY) {
    const rect = cachedStageRect || refreshStageRect();
    const w = rect ? rect.width : 1000;
    const h = rect ? rect.height : 562;
    const clamped = clampAnnotatePan(nextPanX, nextPanY, nextScale, w, h);
    const prevTier = computeClientPreviewTier(w, vpScale);
    vpScale = clamped.scale;
    vpPanX = clamped.panX;
    vpPanY = clamped.panY;
    applyViewportTransform();
    const nextTier = computeClientPreviewTier(w, vpScale);
    if (nextTier !== prevTier && isOpen() && latestPresenterState) {
      clearTimeout(zoomUpgradeTimer);
      zoomUpgradeTimer = setTimeout(() => {
        zoomUpgradeTimer = null;
        if (isOpen() && latestPresenterState) {
          refreshBackgroundPreview(latestPresenterState);
        }
      }, 180);
    }
  }

  function resizeCanvas() {
    if (!canvas || typeof canvas.getBoundingClientRect !== "function") {
      return;
    }
    const rect = cachedStageRect || refreshStageRect();
    if (!rect) {
      return;
    }
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const targetW = Math.max(1, Math.round(rect.width * dpr));
    const targetH = Math.max(1, Math.round(rect.height * dpr));
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
  }

  function ensureHighlighterScratch(w, h) {
    if (typeof document === "undefined" || typeof document.createElement !== "function") {
      return null;
    }
    if (!hlScratchCanvas) {
      hlScratchCanvas = document.createElement("canvas");
      hlScratchCtx =
        typeof hlScratchCanvas.getContext === "function"
          ? hlScratchCanvas.getContext("2d")
          : null;
    }
    if (!hlScratchCtx) {
      return null;
    }
    if (hlScratchCanvas.width !== w || hlScratchCanvas.height !== h) {
      hlScratchCanvas.width = w;
      hlScratchCanvas.height = h;
    }
    return hlScratchCtx;
  }

  function strokePolylinePath(ctx, pts, w, h, lw, hasPressure) {
    const x0 = pts[0][0] * w;
    const y0 = pts[0][1] * h;
    if (pts.length === 1) {
      const p0 = hasPressure && typeof pts[0][2] === "number" ? pts[0][2] : 1;
      ctx.beginPath();
      ctx.arc(x0, y0, Math.max(1.5, (lw * p0) / 2), 0, Math.PI * 2);
      ctx.fill();
      return;
    }
    if (pts.length === 2) {
      const p0 = hasPressure && typeof pts[0][2] === "number" ? pts[0][2] : 1;
      const p1 = hasPressure && typeof pts[1][2] === "number" ? pts[1][2] : 1;
      ctx.lineWidth = hasPressure ? Math.max(1.5, lw * ((p0 + p1) / 2)) : lw;
      ctx.beginPath();
      ctx.moveTo(x0, y0);
      ctx.lineTo(pts[1][0] * w, pts[1][1] * h);
      ctx.stroke();
      return;
    }
    if (hasPressure) {
      // Smooth quadratic midpoint spline with per-segment pressure width modulation
      let prevMidX = x0;
      let prevMidY = y0;
      for (let i = 1; i < pts.length; i += 1) {
        const cx = pts[i][0] * w;
        const cy = pts[i][1] * h;
        const pPrev = typeof pts[i - 1][2] === "number" ? pts[i - 1][2] : 1;
        const pCur = typeof pts[i][2] === "number" ? pts[i][2] : 1;
        const nextMidX = i + 1 < pts.length ? (cx + pts[i + 1][0] * w) * 0.5 : cx;
        const nextMidY = i + 1 < pts.length ? (cy + pts[i + 1][1] * h) * 0.5 : cy;
        ctx.lineWidth = Math.max(1.5, lw * ((pPrev + pCur) * 0.5));
        ctx.beginPath();
        ctx.moveTo(prevMidX, prevMidY);
        if (i + 1 < pts.length && typeof ctx.quadraticCurveTo === "function") {
          ctx.quadraticCurveTo(cx, cy, nextMidX, nextMidY);
        } else {
          ctx.lineTo(nextMidX, nextMidY);
        }
        ctx.stroke();
        prevMidX = nextMidX;
        prevMidY = nextMidY;
      }
      return;
    }
    ctx.lineWidth = lw;
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    if (typeof ctx.quadraticCurveTo === "function") {
      for (let i = 1; i < pts.length - 1; i += 1) {
        const cx = pts[i][0] * w;
        const cy = pts[i][1] * h;
        const midX = (cx + pts[i + 1][0] * w) * 0.5;
        const midY = (cy + pts[i + 1][1] * h) * 0.5;
        ctx.quadraticCurveTo(cx, cy, midX, midY);
      }
      const last = pts[pts.length - 1];
      ctx.lineTo(last[0] * w, last[1] * h);
    } else {
      for (let i = 1; i < pts.length; i += 1) {
        ctx.lineTo(pts[i][0] * w, pts[i][1] * h);
      }
    }
    ctx.stroke();
  }

  function invalidateCommittedLayer() {
    committedDirty = true;
  }

  function ensureCommittedCanvas(w, h) {
    if (typeof document === "undefined") {
      return null;
    }
    if (!committedCanvas) {
      committedCanvas = document.createElement("canvas");
      committedCtx =
        typeof committedCanvas.getContext === "function" ? committedCanvas.getContext("2d") : null;
    }
    if (!committedCtx || typeof committedCtx.drawImage !== "function") {
      return null;
    }
    if (committedCanvas.width !== w || committedCanvas.height !== h) {
      committedCanvas.width = w;
      committedCanvas.height = h;
      committedDirty = true;
    }
    return committedCtx;
  }

  function drawOverflowTail(ctx, stroke, w, h, scale) {
    const over = stroke && stroke.overflowPoints;
    if (!Array.isArray(over) || over.length === 0) {
      return;
    }
    const pts = stroke.points || [];
    const anchor = pts.length > 0 ? pts[pts.length - 1] : null;
    const seq = anchor ? [anchor, ...over] : over;
    const lw = Math.max(2, (stroke.width || 0.005) * scale);
    ctx.save();
    ctx.globalAlpha = 0.1;
    ctx.strokeStyle = stroke.color || "#ef4444";
    ctx.fillStyle = stroke.color || "#ef4444";
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    strokePolylinePath(ctx, seq, w, h, lw, false);
    ctx.restore();
  }

  function drawSingleStroke(ctx, stroke, w, h, scale) {
    const pts = stroke.points || [];
    if (pts.length === 0) {
      return;
    }
    const isHl = stroke.tool === "highlighter";
    const lw = Math.max(2, (stroke.width || 0.005) * scale);
    const hasPressure = pts.some((pt) => pt.length >= 3 && typeof pt[2] === "number");
    const col = stroke.color || "#ef4444";

    if (isHl && typeof ctx.drawImage === "function") {
      // Composite highlighter via an opaque offscreen scratch layer drawn once at 0.34 alpha so
      // overlapping round caps / pressure segments never compound into opaque dots.
      const scratch = ensureHighlighterScratch(w, h);
      if (scratch) {
        scratch.clearRect(0, 0, w, h);
        scratch.save();
        scratch.globalAlpha = 1.0;
        scratch.lineCap = "round";
        scratch.lineJoin = "round";
        scratch.strokeStyle = col;
        scratch.fillStyle = col;
        strokePolylinePath(scratch, pts, w, h, lw, hasPressure);
        scratch.restore();
        ctx.save();
        ctx.globalAlpha = 0.34;
        ctx.drawImage(hlScratchCanvas, 0, 0);
        ctx.restore();
        drawOverflowTail(ctx, stroke, w, h, scale);
        return;
      }
    }

    ctx.save();
    ctx.globalAlpha = isHl ? 0.34 : 0.95;
    ctx.strokeStyle = col;
    ctx.fillStyle = col;
    strokePolylinePath(ctx, pts, w, h, lw, isHl ? false : hasPressure);
    ctx.restore();
    drawOverflowTail(ctx, stroke, w, h, scale);
  }

  function renderLaserDot(ctx, w, h, scale) {
    if (!laserState.active) {
      return;
    }
    const sizeMul = Math.max(0.5, Math.min(2.2, Number(laserState.size) || 1.0));
    const r = Math.max(9, scale * 0.028 * sizeMul);
    const col = laserState.color || "#ef4444";
    ctx.save();
    ctx.globalAlpha = 1;
    const lx = laserState.x * w;
    const ly = laserState.y * h;
    const grad = ctx.createRadialGradient(lx, ly, 1, lx, ly, r);
    grad.addColorStop(0, "rgba(255,245,245,0.98)");
    grad.addColorStop(0.3, col);
    grad.addColorStop(1, "rgba(239,68,68,0)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(lx, ly, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function renderStageInkOverlay() {
    if (!stageInkCanvas || typeof stageInkCanvas.getContext !== "function") {
      return;
    }
    const hostLiveHasBakedInk = Boolean(
      latestPresenterState &&
        latestPresenterState.overlay_status &&
        latestPresenterState.overlay_status.active &&
        !(latestPresenterState.preview_source === "deck" && latestPresenterState.thumbs_ready)
    );
    const hasContent =
      !hostLiveHasBakedInk &&
      (strokes.length > 0 || Boolean(laserState.active) || activeDrawers.length > 0);
    stageInkCanvas.hidden = !hasContent;
    if (!hasContent) {
      return;
    }
    const rect =
      typeof stageInkCanvas.getBoundingClientRect === "function"
        ? stageInkCanvas.getBoundingClientRect()
        : null;
    if (!rect || rect.width < 4 || rect.height < 4) {
      return;
    }
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (stageInkCanvas.width !== w || stageInkCanvas.height !== h) {
      stageInkCanvas.width = w;
      stageInkCanvas.height = h;
    }
    const ctx = stageInkCanvas.getContext("2d");
    if (!ctx) {
      return;
    }
    const scale = Math.min(w, h);
    ctx.clearRect(0, 0, w, h);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    for (let i = 0; i < strokes.length; i += 1) {
      if (strokes[i].tool === "highlighter") {
        drawSingleStroke(ctx, strokes[i], w, h, scale);
      }
    }
    for (let i = 0; i < strokes.length; i += 1) {
      if (strokes[i].tool !== "highlighter") {
        drawSingleStroke(ctx, strokes[i], w, h, scale);
      }
    }
    renderLaserDot(ctx, w, h, scale);
    if (activeTool === "eraser" && eraserCursor) {
      const rPx = Math.max(8, eraserRadiusForSize(sizeIdx) * scale);
      ctx.save();
      ctx.strokeStyle = isLightThemeActive() ? "rgba(15, 23, 42, 0.72)" : "rgba(248, 250, 252, 0.85)";
      ctx.fillStyle = "rgba(148, 163, 184, 0.16)";
      ctx.lineWidth = 1.6;
      if (typeof ctx.setLineDash === "function") {
        ctx.setLineDash([4, 3]);
      }
      ctx.beginPath();
      ctx.arc(eraserCursor[0] * w, eraserCursor[1] * h, rPx, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
    drawFloatingAuthorTags(ctx, activeDrawers, w, h, scale, getSelfIp(), getSelfName());
  }

  function drawStrokeSelectionHalo(ctx, stroke, w, h, scale) {
    const pts = stroke.points || [];
    if (pts.length === 0) {
      return;
    }
    const lw = Math.max(6, (stroke.width || 0.006) * scale + 8);
    ctx.save();
    ctx.globalAlpha = 0.72;
    ctx.strokeStyle = "#38bdf8";
    ctx.fillStyle = "#38bdf8";
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    strokePolylinePath(ctx, pts, w, h, lw, false);
    ctx.restore();
  }

  function drawCanvas() {
    drawRafId = null;
    const modalOpen = isOpen();
    if (!modalOpen) {
      renderStageInkOverlay();
      return;
    }
    if (!canvas || typeof canvas.getContext !== "function") {
      return;
    }
    resizeCanvas();
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return;
    }
    const w = canvas.width || 1;
    const h = canvas.height || 1;
    const scale = Math.min(w, h);
    ctx.clearRect(0, 0, w, h);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    const activeStroke = activeStrokeId ? strokes.find((s) => s.id === activeStrokeId) : null;
    const useCommittedCache =
      typeof ctx.drawImage === "function" && (strokes.length >= 3 || (activeStroke && strokes.length >= 2));
    const cacheCtx = useCommittedCache ? ensureCommittedCanvas(w, h) : null;
    if (cacheCtx) {
      const nextKey = `${currentSlideKey}|${activeStrokeId || ""}|${strokes.length}`;
      if (committedDirty || nextKey !== committedKey) {
        committedDirty = false;
        committedKey = nextKey;
        cacheCtx.clearRect(0, 0, w, h);
        cacheCtx.lineCap = "round";
        cacheCtx.lineJoin = "round";
        for (let i = 0; i < strokes.length; i += 1) {
          const s = strokes[i];
          if (s === activeStroke) continue;
          if (s.tool === "highlighter") {
            drawSingleStroke(cacheCtx, s, w, h, scale);
          }
        }
        for (let i = 0; i < strokes.length; i += 1) {
          const s = strokes[i];
          if (s === activeStroke) continue;
          if (s.tool !== "highlighter") {
            drawSingleStroke(cacheCtx, s, w, h, scale);
          }
        }
      }
      ctx.drawImage(committedCanvas, 0, 0);
      if (activeStroke) {
        drawSingleStroke(ctx, activeStroke, w, h, scale);
      }
    } else {
      for (let i = 0; i < strokes.length; i += 1) {
        if (strokes[i].tool === "highlighter") {
          drawSingleStroke(ctx, strokes[i], w, h, scale);
        }
      }
      for (let i = 0; i < strokes.length; i += 1) {
        if (strokes[i].tool !== "highlighter") {
          drawSingleStroke(ctx, strokes[i], w, h, scale);
        }
      }
    }
    if (moderationMode) {
      for (let i = 0; i < strokes.length; i += 1) {
        const s = strokes[i];
        const matchStroke = Boolean(selectedStrokeId && s.id === selectedStrokeId);
        const matchAuthor = Boolean(
          !selectedStrokeId && selectedAuthorIp && (s.author || "") === selectedAuthorIp
        );
        if (matchStroke || matchAuthor) {
          drawStrokeSelectionHalo(ctx, s, w, h, scale);
        }
      }
    }
    renderLaserDot(ctx, w, h, scale);
    if (activeTool === "eraser" && eraserCursor) {
      const rPx = Math.max(8, eraserRadiusForSize(sizeIdx) * scale);
      ctx.save();
      ctx.strokeStyle = isLightThemeActive() ? "rgba(15, 23, 42, 0.72)" : "rgba(248, 250, 252, 0.85)";
      ctx.fillStyle = "rgba(148, 163, 184, 0.16)";
      ctx.lineWidth = 1.6;
      if (typeof ctx.setLineDash === "function") {
        ctx.setLineDash([4, 3]);
      }
      ctx.beginPath();
      ctx.arc(eraserCursor[0] * w, eraserCursor[1] * h, rPx, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
    drawFloatingAuthorTags(ctx, activeDrawers, w, h, scale, getSelfIp(), getSelfName());
  }

  function scheduleDraw() {
    if (typeof requestAnimationFrame !== "function") {
      drawCanvas();
      return;
    }
    if (drawRafId === null) {
      drawRafId = -1;
      const id = requestAnimationFrame(drawCanvas);
      if (drawRafId === -1) {
        drawRafId = id;
      }
    }
  }

  function pumpLaserHttp(payload) {
    if (laserHttpInFlight) {
      queuedLaserHttpPayload = payload;
      return;
    }
    laserHttpInFlight = true;
    fetch(`${basePath}/api/annotate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .catch(() => {})
      .finally(() => {
        laserHttpInFlight = false;
        if (queuedLaserHttpPayload) {
          const next = queuedLaserHttpPayload;
          queuedLaserHttpPayload = null;
          pumpLaserHttp(next);
        }
      });
  }

  function sendAnnotate(payload, { fast = false } = {}) {
    const wsPayload = { t: "an", ...payload };
    if (isWsOpen && isWsOpen() && sendWs && sendWs(wsPayload)) {
      return;
    }
    postJson("/api/annotate", fast ? { ...payload, fast: true } : payload);
  }

  function sendLaser(active, x, y) {
    const laserSize = SIZE_LEVELS[sizeIdx] ? SIZE_LEVELS[sizeIdx].laser : 1.0;
    laserState = {
      active: Boolean(active),
      x: x !== undefined ? x : laserState.x,
      y: y !== undefined ? y : laserState.y,
      color: activeColor,
      size: laserSize,
    };
    scheduleDraw();
    const now = performance.now();
    if (active && now - lastLaserSentAt < 16) {
      return;
    }
    lastLaserSentAt = now;
    const msg = {
      t: "lz",
      active: laserState.active,
      x: laserState.x,
      y: laserState.y,
      color: activeColor,
      size: laserSize,
    };
    if (isWsOpen && isWsOpen() && sendWs && sendWs(msg)) {
      return;
    }
    pumpLaserHttp({
      op: "laser",
      active: laserState.active,
      x: laserState.x,
      y: laserState.y,
      color: activeColor,
      size: laserSize,
      fast: true,
    });
  }

  function flushPendingPoints() {
    clearTimeout(flushTimer);
    flushTimer = null;
    if (!activeStrokeId || pendingPoints.length === 0) {
      return;
    }
    const batch = pendingPoints;
    pendingPoints = [];
    sendAnnotate(
      { op: "append", id: activeStrokeId, slide_key: currentSlideKey, points: batch },
      { fast: true }
    );
  }

  function eraserRadiusForSize(idx) {
    const level = SIZE_LEVELS[idx] || SIZE_LEVELS[1];
    return level.eraser || 0.032;
  }

  function flushPendingErase() {
    if (eraseFlushTimer !== null) {
      clearTimeout(eraseFlushTimer);
      eraseFlushTimer = null;
    }
    if (pendingErasePoints.length === 0) {
      return;
    }
    const batch = pendingErasePoints;
    pendingErasePoints = [];
    sendAnnotate(
      {
        op: "erase",
        slide_key: currentSlideKey,
        radius: eraserRadiusForSize(sizeIdx),
        points: batch,
      },
      { fast: true }
    );
  }

  function scheduleEraseFlush() {
    if (eraseFlushTimer !== null) {
      return;
    }
    eraseFlushTimer = setTimeout(flushPendingErase, 24);
  }

  function schedulePointFlush() {
    if (flushTimer !== null) {
      return;
    }
    flushTimer = setTimeout(flushPendingPoints, 10);
  }

  function syncToolbarUi() {
    if (toolGroup) {
      toolGroup.querySelectorAll("[data-annotate-tool]").forEach((btn) => {
        const match = btn.getAttribute("data-annotate-tool") === activeTool;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-pressed", String(match));
      });
    }
    if (colorGroup) {
      colorGroup.querySelectorAll("[data-annotate-color]").forEach((btn) => {
        const match = btn.getAttribute("data-annotate-color") === activeColor;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-pressed", String(match));
      });
    }
    if (sizeGroup) {
      sizeGroup.querySelectorAll("[data-annotate-size]").forEach((btn) => {
        const match = Number.parseInt(btn.getAttribute("data-annotate-size") || "-1", 10) === sizeIdx;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-pressed", String(match));
      });
    }
    const meta = TOOL_META[activeTool] || TOOL_META.pen;
    const toolKeyMap = {
      laser: "laser",
      pen: "tool_pen",
      highlighter: "tool_highlight",
      eraser: "tool_eraser",
    };
    if (toolIconEl) {
      renderToolIconSvg(toolIconEl, meta.paths);
    }
    if (toolLabelEl) {
      toolLabelEl.textContent = t(toolKeyMap[activeTool] || "tool_pen", meta.label);
    }
    if (colorPreviewEl && colorPreviewEl.style) {
      colorPreviewEl.style.background = activeColor;
    }
    if (sizePreviewEl) {
      const level = SIZE_LEVELS[sizeIdx] || SIZE_LEVELS[1];
      sizePreviewEl.className = `size-dot ${level.dotCls}`;
    }
    if (sizeAnchorEl) {
      const hideManualSize = Boolean(
        stylusPressureEnabled && activeTool !== "laser" && activeTool !== "eraser"
      );
      sizeAnchorEl.hidden = hideManualSize;
      if (hideManualSize) {
        const sizePop = document.getElementById("annotate-size-popover");
        if (sizePop) {
          sizePop.hidden = true;
        }
      }
    }
    const colorToggleEl = document.getElementById("annotate-color-toggle");
    if (colorToggleEl && colorToggleEl.parentElement) {
      const hideColor = activeTool === "eraser";
      colorToggleEl.parentElement.hidden = hideColor;
      if (hideColor) {
        const colPop = document.getElementById("annotate-color-popover");
        if (colPop) colPop.hidden = true;
      }
    }
    if (settingsStylusPressureBtn) {
      settingsStylusPressureBtn.classList.toggle("primary", stylusPressureEnabled);
      settingsStylusPressureBtn.setAttribute("aria-pressed", String(stylusPressureEnabled));
      settingsStylusPressureBtn.textContent = stylusPressureEnabled
        ? t("on", "On")
        : t("off", "Off");
    }
    if (moderateBtn) {
      const canMod = Boolean(checkAdmin());
      moderateBtn.hidden = !canMod;
      if (!canMod && moderationMode) {
        moderationMode = false;
      }
      moderateBtn.classList.toggle("primary", moderationMode);
      moderateBtn.setAttribute("aria-pressed", String(moderationMode));
    }
    if (modBarEl) {
      modBarEl.hidden = !(moderationMode && checkAdmin());
    }
    if (canvas) {
      canvas.style.cursor = moderationMode ? "pointer" : "crosshair";
    }
    renderModerationBar();
  }

  function showActiveDrawer(_drawer) {
    // Floating Miro-style author pills render directly on the canvas next to active strokes.
  }

  function renderModerationBar() {
    if (!modBarEl || !modDrawersEl) {
      return;
    }
    const authors = new Map();
    for (const s of strokes) {
      const ip = String(s.author || "").trim();
      if (!ip) {
        continue;
      }
      const existing = authors.get(ip);
      if (existing) {
        existing.count += 1;
      } else {
        authors.set(ip, {
          ip,
          name: s.author_name || ip,
          count: 1,
          blocked: blockedClientsMap.has(ip),
        });
      }
    }
    for (const [ip, name] of blockedClientsMap.entries()) {
      const existing = authors.get(ip);
      if (existing) {
        existing.blocked = true;
      } else {
        authors.set(ip, { ip, name: name || ip, count: 0, blocked: true });
      }
    }
    if (selectedStrokeId && !strokes.some((s) => s.id === selectedStrokeId)) {
      selectedStrokeId = null;
    }
    if (selectedAuthorIp && !authors.has(selectedAuthorIp)) {
      selectedAuthorIp = "";
      selectedAuthorName = "";
    }
    const frag = document.createDocumentFragment();
    if (authors.size === 0) {
      frag.appendChild(
        el("span", {
          className: "annotate-mod-empty",
          text: t("mod_no_drawings", "Tap a stroke or select a drawer to moderate."),
        })
      );
    } else {
      for (const info of authors.values()) {
        const isSel = selectedAuthorIp === info.ip;
        const chip = el("button", {
          type: "button",
          className: `annotate-mod-chip${isSel ? " active" : ""}${info.blocked ? " is-blocked" : ""}`,
        });
        chip.appendChild(el("span", { className: "annotate-mod-chip-name", text: info.name }));
        if (info.count > 0) {
          chip.appendChild(el("span", { className: "annotate-mod-chip-count", text: String(info.count) }));
        }
        if (info.blocked) {
          chip.appendChild(el("span", { className: "annotate-mod-chip-blocked", text: "Blocked" }));
        }
        chip.addEventListener("click", () => {
          selectedStrokeId = null;
          selectedAuthorIp = isSel ? "" : info.ip;
          selectedAuthorName = isSel ? "" : info.name;
          renderModerationBar();
          scheduleDraw();
        });
        frag.appendChild(chip);
      }
    }
    modDrawersEl.replaceChildren(frag);
    const hasSelection = Boolean(selectedStrokeId || selectedAuthorIp);
    const selectedInfo = selectedAuthorIp ? authors.get(selectedAuthorIp) : null;
    const isSelectedBlocked = Boolean(selectedInfo && selectedInfo.blocked);
    if (modActionsEl) {
      modActionsEl.hidden = !hasSelection;
    }
    if (modSelectedEl) {
      const baseLabel = selectedAuthorName || selectedAuthorIp || "Stroke";
      modSelectedEl.textContent = isSelectedBlocked ? `${baseLabel} · Blocked` : baseLabel;
    }
    if (modDeleteBtn) {
      modDeleteBtn.hidden = !selectedStrokeId;
      modDeleteBtn.disabled = !selectedStrokeId;
    }
    if (modClearClientBtn) {
      const hasStrokes = Boolean(selectedInfo && selectedInfo.count > 0);
      modClearClientBtn.hidden = !hasStrokes;
      modClearClientBtn.disabled = !selectedAuthorIp || !hasStrokes;
    }
    if (modBlockBtn) {
      modBlockBtn.disabled = !selectedAuthorIp;
      modBlockBtn.textContent = isSelectedBlocked
        ? t("action_unblock_draw", "Allow Drawing")
        : t("action_block_draw", "Block Drawing");
      modBlockBtn.classList.toggle("primary", isSelectedBlocked);
      modBlockBtn.classList.toggle("danger-outline", !isSelectedBlocked);
    }
  }

  function hitTestStroke(pt) {
    if (!pt || strokes.length === 0) {
      return null;
    }
    const [px, py] = pt;
    let best = null;
    let bestDist = 0.04;
    for (let i = strokes.length - 1; i >= 0; i -= 1) {
      const s = strokes[i];
      const pts = s.points || [];
      const pad = Math.max(0.025, (s.width || 0.006) * 1.4);
      for (let j = 0; j < pts.length; j += 1) {
        const d = Math.hypot(px - pts[j][0], py - pts[j][1]);
        if (d < Math.min(bestDist, pad)) {
          bestDist = d;
          best = s;
        }
      }
    }
    return best;
  }

  async function postAdminModAction(path, body, okMsg) {
    try {
      const resp = await fetch(`${basePath}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast((data && data.error) || `HTTP ${resp.status}`);
        return null;
      }
      if (okMsg) {
        showToast(okMsg);
      }
      fetchAnnotations();
      return data;
    } catch (_) {
      showToast("Connection lost");
      return null;
    }
  }

  function setStylusPressureEnabled(enabled) {
    stylusPressureEnabled = Boolean(enabled);
    safeStorageSet(
      typeof localStorage !== "undefined" ? localStorage : null,
      STYLUS_PRESSURE_PREF_KEY,
      stylusPressureEnabled ? "1" : "0"
    );
    syncToolbarUi();
  }

  function setSize(idx) {
    const parsed = Number.parseInt(String(idx), 10);
    if (!Number.isFinite(parsed) || parsed < 0 || parsed >= SIZE_LEVELS.length) {
      return;
    }
    sizeIdx = parsed;
    syncToolbarUi();
  }

  function setTool(tool) {
    if (tool !== "laser" && tool !== "pen" && tool !== "highlighter" && tool !== "eraser") {
      return;
    }
    if (activePointerId !== null) {
      finishPointer();
    }
    activeTool = tool;
    if (tool !== "eraser") {
      eraserCursor = null;
    }
    if (tool === "highlighter" && activeColor === "#ef4444") {
      activeColor = "#facc15";
    }
    syncToolbarUi();
  }

  function setColor(color) {
    if (!PALETTE_COLORS.includes(color)) {
      return;
    }
    activeColor = color;
    syncToolbarUi();
  }

  function undo() {
    haptic();
    if (strokes.length > 0) {
      if (checkAdmin()) {
        strokes = strokes.slice(0, -1);
      } else {
        const selfIp = String(getSelfIp() || "").trim();
        let removeIdx = -1;
        for (let i = strokes.length - 1; i >= 0; i -= 1) {
          const auth = String(strokes[i].author || "").trim();
          if (!auth || (selfIp && auth === selfIp)) {
            removeIdx = i;
            break;
          }
        }
        if (removeIdx >= 0) {
          strokes = strokes.filter((_s, idx) => idx !== removeIdx);
        }
      }
      invalidateCommittedLayer();
      drawCanvas();
      renderStageInkOverlay();
    }
    sendAnnotate({ op: "undo", slide_key: currentSlideKey }, { fast: true });
  }

  function clearSlide() {
    haptic();
    if (checkAdmin()) {
      strokes = [];
    } else {
      const selfIp = String(getSelfIp() || "").trim();
      strokes = strokes.filter((s) => {
        const auth = String(s.author || "").trim();
        return Boolean(auth && selfIp && auth !== selfIp);
      });
    }
    invalidateCommittedLayer();
    drawCanvas();
    renderStageInkOverlay();
    sendAnnotate({ op: "clear_slide", slide_key: currentSlideKey }, { fast: true });
  }

  function clearAll() {
    haptic();
    strokes = [];
    laserState = { ...laserState, active: false };
    invalidateCommittedLayer();
    drawCanvas();
    renderStageInkOverlay();
    sendAnnotate({ op: "clear_all" }, { fast: true });
  }

  function applySnapshot(snap) {
    if (!snap) {
      return;
    }
    if (typeof snap.max_points_per_stroke === "number" && snap.max_points_per_stroke >= 50) {
      maxPointsPerStroke = snap.max_points_per_stroke;
    }
    const prevKey = currentSlideKey;
    if (snap.active_slide_key) {
      currentSlideKey = snap.active_slide_key;
    } else if (snap.slide_key) {
      currentSlideKey = snap.slide_key;
    }
    const sameSlide = currentSlideKey === prevKey;

    if (snap.delta === true) {
      if (sameSlide) {
        if (snap.op === "begin" && snap.stroke && snap.stroke.id) {
          const s = snap.stroke;
          if (!activeStrokeId || s.id !== activeStrokeId) {
            strokes = strokes.filter((item) => item.id !== s.id);
            strokes.push({
              id: s.id,
              tool: s.tool,
              color: s.color,
              width: s.width,
              author: s.client_id || s.author || "",
              author_name: s.client_name || s.author_name || "",
              points: Array.isArray(s.points)
                ? s.points.map((pt) => (pt.length >= 3 ? [pt[0], pt[1], pt[2]] : [pt[0], pt[1]]))
                : [],
            });
            invalidateCommittedLayer();
          }
        } else if (snap.op === "append" && snap.id && Array.isArray(snap.points)) {
          if (!activeStrokeId || snap.id !== activeStrokeId) {
            const target = strokes.find((item) => item.id === snap.id);
            if (target) {
              for (const pt of snap.points) {
                if (Array.isArray(pt) && pt.length >= 2) {
                  target.points.push(pt.length >= 3 ? [pt[0], pt[1], pt[2]] : [pt[0], pt[1]]);
                }
              }
              invalidateCommittedLayer();
            }
          }
        }
      }
      if (Array.isArray(snap.active_drawers)) {
        activeDrawers = snap.active_drawers;
        clearTimeout(activeDrawersClearTimer);
        if (activeDrawers.length > 0) {
          activeDrawersClearTimer = setTimeout(() => {
            activeDrawers = [];
            scheduleDraw();
          }, 2000);
        }
      }
      if (moderationMode) {
        renderModerationBar();
      }
      scheduleDraw();
      return;
    }

    const activeLocal =
      sameSlide && activeStrokeId ? strokes.find((s) => s.id === activeStrokeId) : null;

    if (Array.isArray(snap.strokes)) {
      const nextStrokes = snap.strokes.map((s) => {
        if (activeLocal && s.id === activeLocal.id) {
          const incomingPts = Array.isArray(s.points) ? s.points : [];
          if (activeLocal.points.length >= incomingPts.length) {
            return activeLocal;
          }
        }
        return {
          id: s.id,
          tool: s.tool,
          color: s.color,
          width: s.width,
          author: s.client_id || s.author || "",
          author_name: s.client_name || s.author_name || "",
          points: Array.isArray(s.points)
            ? s.points.map((pt) => (pt.length >= 3 ? [pt[0], pt[1], pt[2]] : [pt[0], pt[1]]))
            : [],
        };
      });
      if (activeLocal && !nextStrokes.some((s) => s.id === activeLocal.id)) {
        nextStrokes.push(activeLocal);
      }
      strokes = nextStrokes;
      invalidateCommittedLayer();
    }
    if (snap.laser) {
      laserState = {
        active: Boolean(snap.laser.active),
        x: typeof snap.laser.x === "number" ? snap.laser.x : 0.5,
        y: typeof snap.laser.y === "number" ? snap.laser.y : 0.5,
        color: snap.laser.color || activeColor,
        size: typeof snap.laser.size === "number" ? snap.laser.size : laserState.size || 1.0,
      };
    }
    if (Array.isArray(snap.active_drawers)) {
      activeDrawers = snap.active_drawers;
      clearTimeout(activeDrawersClearTimer);
      if (activeDrawers.length > 0) {
        activeDrawersClearTimer = setTimeout(() => {
          activeDrawers = [];
          scheduleDraw();
        }, 2000);
      }
    }
    if (Array.isArray(snap.paint_blocked_clients)) {
      blockedClientsMap = new Map();
      for (const item of snap.paint_blocked_clients) {
        if (item && item.ip) {
          blockedClientsMap.set(String(item.ip), String(item.name || item.ip));
        }
      }
    }
    if (snap.active_drawer) {
      showActiveDrawer(snap.active_drawer);
    }
    if (moderationMode) {
      renderModerationBar();
    }
    scheduleDraw();
  }

  async function fetchAnnotations() {
    try {
      const resp = await fetch(`${basePath}/api/annotations`);
      if (!resp.ok) {
        return;
      }
      const data = await resp.json();
      applySnapshot(data);
    } catch (_) {}
  }

  function refreshBackgroundPreview(state) {
    if (!state || !bgImg || !isOpen()) {
      return;
    }
    const presFocused = Boolean(state.is_presenting || state.presentation_phase === "slideshow");
    const deckId = state.deck_id || 0;
    const cur = state.current_slide || 1;
    const rect = cachedStageRect || refreshStageRect();
    const tier = computeClientPreviewTier(rect ? rect.width : 0, vpScale);
    let nextSrc = "";
    // Always prefer the clean deck slide thumbnail in Slide Paint (even when zoomed in) so
    // host-rendered overlay strokes in /api/preview are never duplicated over our vector canvas.
    if (presFocused && state.thumbs_ready && deckId > 0) {
      nextSrc = `${basePath}/api/slides/${cur}/thumb?d=${deckId}`;
    } else if (state.preview_available) {
      const ver = state.preview_version || 0;
      nextSrc = `${basePath}/api/preview?v=${ver}&tier=${encodeURIComponent(tier)}`;
    }
    if (nextSrc) {
      if (nextSrc !== lastBgSrc) {
        lastBgSrc = nextSrc;
        lastBgTier = tier;
        const seq = ++bgLoadSeq;
        if (typeof Image === "function" && bgImg.src) {
          const pre = new Image();
          pre.decoding = "async";
          pre.onload = () => {
            if (seq !== bgLoadSeq || !bgImg) {
              return;
            }
            bgImg.src = nextSrc;
            bgImg.hidden = false;
            syncStageAspectFromImg(pre);
          };
          pre.onerror = () => {
            if (seq !== bgLoadSeq || !bgImg) {
              return;
            }
            bgImg.src = nextSrc;
          };
          pre.src = nextSrc;
        } else {
          bgImg.src = nextSrc;
          bgImg.hidden = false;
          syncStageAspectFromImg(bgImg);
        }
      } else {
        bgImg.hidden = false;
        syncStageAspectFromImg(bgImg);
      }
    } else {
      bgLoadSeq += 1;
      lastBgSrc = "";
      lastBgTier = "";
      bgImg.hidden = true;
    }
  }

  function syncFromPresenterState(state) {
    if (!state) {
      return;
    }
    latestPresenterState = state;
    if (overlayWarnEl && state.overlay_status) {
      const ov = state.overlay_status;
      const fallbackActive = Boolean(ov.enabled && (ov.failed || ov.available === false));
      overlayWarnEl.hidden = !fallbackActive;
      if (fallbackActive && ov.fallback_reason) {
        overlayWarnEl.textContent = `Host overlay unavailable (${ov.fallback_reason}) — browser-only ink active.`;
      }
    }
    const incomingSlideKey =
      state.annotation_slide_key ||
      (state.current_slide !== undefined
        ? `${state.deck_id || 0}:${state.current_slide || 1}`
        : "");
    if (incomingSlideKey && incomingSlideKey !== lastSyncedPresenterKey) {
      const slideActuallyChanged =
        hasSyncedSlideKey &&
        Boolean(lastSyncedPresenterKey) &&
        incomingSlideKey !== lastSyncedPresenterKey;
      const shouldReset =
        slideActuallyChanged &&
        activePointerId === null &&
        !pinchState &&
        activeTouches.size === 0;
      lastSyncedPresenterKey = incomingSlideKey;
      const needFetch = incomingSlideKey !== currentSlideKey;
      currentSlideKey = incomingSlideKey;
      hasSyncedSlideKey = true;
      if (shouldReset) {
        resetZoom();
      }
      if (needFetch) {
        fetchAnnotations();
      }
    } else {
      if (incomingSlideKey) {
        hasSyncedSlideKey = true;
        lastSyncedPresenterKey = incomingSlideKey;
      }
      if (!initialFetched) {
        initialFetched = true;
        fetchAnnotations();
      }
    }
    syncToolbarUi();
    scheduleDraw();
    const presFocused = Boolean(state.is_presenting || state.presentation_phase === "slideshow");
    if (prevBtn) {
      prevBtn.hidden = !presFocused;
    }
    if (nextBtn) {
      nextBtn.hidden = !presFocused;
    }
    if (slideLabelEl) {
      if (!presFocused) {
        slideLabelEl.textContent = "Live Screen";
      } else {
        const cur = state.current_slide || 1;
        const tot = state.total_slides;
        slideLabelEl.textContent = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;
      }
    }
    refreshBackgroundPreview(state);
  }

  function startPinchFromTouches() {
    const pts = Array.from(activeTouches.values());
    if (pts.length < 2) {
      return;
    }
    const [a, b] = pts;
    const dist = Math.max(12, Math.hypot(b.x - a.x, b.y - a.y));
    const midX = (a.x + b.x) / 2;
    const midY = (a.y + b.y) / 2;
    const rect = refreshStageRect();
    pinchState = {
      startDist: dist,
      startMidX: midX,
      startMidY: midY,
      startScale: vpScale,
      startPanX: vpPanX,
      startPanY: vpPanY,
      rectLeft: rect ? rect.left : 0,
      rectTop: rect ? rect.top : 0,
    };
  }

  function abortIncipientStrokeForPinch() {
    if (activePointerId === null) {
      return;
    }
    const quick = Date.now() - activeStrokeStartedAt < 180;
    const cur = activeStrokeId ? strokes.find((s) => s.id === activeStrokeId) : null;
    if (activeTool === "laser") {
      activePointerId = null;
      sendLaser(false);
      return;
    }
    if (quick && cur && cur.points.length <= 5) {
      clearTimeout(flushTimer);
      flushTimer = null;
      pendingPoints = [];
      strokes = strokes.filter((s) => s.id !== activeStrokeId);
      activeStrokeId = null;
      activePointerId = null;
      scheduleDraw();
      sendAnnotate({ op: "undo", slide_key: currentSlideKey });
      return;
    }
    finishPointer(null, { keepTouches: true });
  }

  function handlePointerDown(e) {
    closePopovers();
    const pid = e.pointerId !== undefined ? e.pointerId : 1;
    const isTouch = e.pointerType === "touch";
    if (isTouch) {
      activeTouches.set(pid, { x: e.clientX, y: e.clientY });
      if (typeof canvas.setPointerCapture === "function" && e.pointerId !== undefined) {
        try {
          canvas.setPointerCapture(e.pointerId);
        } catch (_) {}
      }
      if (activeTouches.size >= 2) {
        e.preventDefault();
        abortIncipientStrokeForPinch();
        startPinchFromTouches();
        return;
      }
      if (Date.now() < pinchCooldownUntil) {
        e.preventDefault();
        return;
      }
    }
    if (activePointerId !== null || pinchState !== null) {
      return;
    }
    e.preventDefault();
    if (onEnsureWs) {
      onEnsureWs();
    }
    const pt = transformViewportPoint(
      e.clientX,
      e.clientY,
      refreshStageRect(),
      {
        scale: vpScale,
        panX: vpPanX,
        panY: vpPanY,
      },
      { rejectOutside: true }
    );
    if (!pt) {
      return;
    }
    if (moderationMode && checkAdmin()) {
      const hit = hitTestStroke(pt);
      if (hit) {
        selectedStrokeId = hit.id;
        selectedAuthorIp = hit.author || "";
        selectedAuthorName = hit.author_name || hit.author || "";
      } else {
        selectedStrokeId = null;
      }
      renderModerationBar();
      scheduleDraw();
      return;
    }
    const pressureMul = stylusPressureEnabled ? extractStylusPressure(e) : null;
    const ptWithPressure = pressureMul !== null ? [pt[0], pt[1], pressureMul] : pt;
    activePointerId = pid;
    if (typeof canvas.setPointerCapture === "function" && e.pointerId !== undefined) {
      try {
        canvas.setPointerCapture(e.pointerId);
      } catch (_) {}
    }
    if (activeTool === "laser") {
      sendLaser(true, pt[0], pt[1]);
      return;
    }
    if (activeTool === "eraser") {
      eraserCursor = pt;
      pendingErasePoints = [pt];
      const res = eraseStrokesAt(strokes, [pt], eraserRadiusForSize(sizeIdx), {
        selfIp: getSelfIp(),
        allowAll: Boolean(checkAdmin()),
      });
      if (res.changed) {
        strokes = res.strokes;
        invalidateCommittedLayer();
      }
      scheduleDraw();
      scheduleEraseFlush();
      return;
    }
    strokeSeq += 1;
    const sid = `s${Date.now().toString(36)}_${strokeSeq}`;
    activeStrokeId = sid;
    activeStrokeStartedAt = Date.now();
    const width = strokeWidthForTool(activeTool, sizeIdx);
    const stroke = { id: sid, tool: activeTool, color: activeColor, width, points: [ptWithPressure] };
    strokes.push(stroke);
    pendingPoints = [];
    scheduleDraw();
    sendAnnotate(
      {
        op: "begin",
        id: sid,
        slide_key: currentSlideKey,
        tool: activeTool,
        color: activeColor,
        width,
        points: [ptWithPressure],
      },
      { fast: true }
    );
  }

  function handlePointerMove(e) {
    const pid = e.pointerId !== undefined ? e.pointerId : 1;
    if (activeTouches.has(pid)) {
      activeTouches.set(pid, { x: e.clientX, y: e.clientY });
      if (pinchState && activeTouches.size >= 2) {
        e.preventDefault();
        const [a, b] = Array.from(activeTouches.values());
        const dist = Math.max(12, Math.hypot(b.x - a.x, b.y - a.y));
        const midX = (a.x + b.x) / 2;
        const midY = (a.y + b.y) / 2;
        const ratio = dist / pinchState.startDist;
        const nextScale = Math.max(
          MIN_ANNOTATE_SCALE,
          Math.min(MAX_ANNOTATE_SCALE, pinchState.startScale * ratio)
        );
        const anchorX = (pinchState.startMidX - pinchState.rectLeft - pinchState.startPanX) / pinchState.startScale;
        const anchorY = (pinchState.startMidY - pinchState.rectTop - pinchState.startPanY) / pinchState.startScale;
        const nextPanX = midX - pinchState.rectLeft - anchorX * nextScale;
        const nextPanY = midY - pinchState.rectTop - anchorY * nextScale;
        setViewport(nextScale, nextPanX, nextPanY);
        return;
      }
    }
    if (activePointerId === null || pid !== activePointerId) {
      return;
    }
    e.preventDefault();
    const stageRect = cachedStageRect || refreshStageRect();
    const vp = { scale: vpScale, panX: vpPanX, panY: vpPanY };
    if (activeTool === "laser") {
      const pt = transformViewportPoint(e.clientX, e.clientY, stageRect, vp);
      if (pt) {
        sendLaser(true, pt[0], pt[1]);
      }
      return;
    }
    if (activeTool === "eraser") {
      const rawEr =
        typeof e.getCoalescedEvents === "function" ? e.getCoalescedEvents() : null;
      const erSamples = rawEr && rawEr.length > 0 ? rawEr : [e];
      const batch = eraserCursor ? [eraserCursor] : [];
      for (let i = 0; i < erSamples.length; i += 1) {
        const pt = transformViewportPoint(erSamples[i].clientX, erSamples[i].clientY, stageRect, vp);
        if (!pt) continue;
        const prev = batch.length > 0 ? batch[batch.length - 1] : null;
        if (!prev || Math.hypot(pt[0] - prev[0], pt[1] - prev[1]) >= 0.002) {
          batch.push(pt);
          pendingErasePoints.push(pt);
        }
        eraserCursor = pt;
      }
      if (batch.length > 0) {
        const res = eraseStrokesAt(strokes, batch, eraserRadiusForSize(sizeIdx), {
          selfIp: getSelfIp(),
          allowAll: Boolean(checkAdmin()),
        });
        if (res.changed) {
          strokes = res.strokes;
          invalidateCommittedLayer();
        }
        scheduleDraw();
        if (pendingErasePoints.length >= 16) {
          flushPendingErase();
        } else {
          scheduleEraseFlush();
        }
      }
      return;
    }
    const current = strokes.find((s) => s.id === activeStrokeId);
    if (!current) {
      return;
    }
    const rawSamples =
      typeof e.getCoalescedEvents === "function" ? e.getCoalescedEvents() : null;
    const samples = rawSamples && rawSamples.length > 0 ? rawSamples : [e];
    let added = false;
    let addedCommitted = false;
    for (let i = 0; i < samples.length; i += 1) {
      const ev = samples[i];
      const pt = transformViewportPoint(ev.clientX, ev.clientY, stageRect, vp);
      if (!pt) {
        continue;
      }
      const atLimit = current.points.length >= maxPointsPerStroke;
      const tailArr = atLimit && current.overflowPoints ? current.overflowPoints : current.points;
      const last =
        tailArr.length > 0
          ? tailArr[tailArr.length - 1]
          : current.points[current.points.length - 1];
      if (last && Math.hypot(pt[0] - last[0], pt[1] - last[1]) < 0.0012) {
        continue;
      }
      if (atLimit) {
        if (!current.overflowPoints) {
          current.overflowPoints = [];
        }
        if (current.overflowPoints.length < 300) {
          current.overflowPoints.push(pt);
          added = true;
        }
        if (limitToastShownForStroke !== current.id) {
          limitToastShownForStroke = current.id;
          showToast("Max line length reached — lift pen to start a new line");
        }
        continue;
      }
      const pressureMul = stylusPressureEnabled ? extractStylusPressure(ev) : null;
      const ptWithPressure = pressureMul !== null ? [pt[0], pt[1], pressureMul] : pt;
      current.points.push(ptWithPressure);
      pendingPoints.push(ptWithPressure);
      added = true;
      addedCommitted = true;
    }
    if (!added) {
      return;
    }
    scheduleDraw();
    if (!addedCommitted) {
      return;
    }
    if (pendingPoints.length >= 16) {
      flushPendingPoints();
    } else {
      schedulePointFlush();
    }
  }

  function finishPointer(e, { keepTouches = false } = {}) {
    if (e && e.pointerId !== undefined) {
      activeTouches.delete(e.pointerId);
      if (pinchState && activeTouches.size < 2) {
        pinchState = null;
        pinchCooldownUntil = Date.now() + 180;
      }
      if (activePointerId !== null && e.pointerId !== activePointerId) {
        return;
      }
    } else if (!keepTouches) {
      activeTouches.clear();
      pinchState = null;
    }
    if (activePointerId === null) {
      return;
    }
    activePointerId = null;
    if (activeTool === "laser") {
      sendLaser(false);
      return;
    }
    if (activeTool === "eraser") {
      flushPendingErase();
      eraserCursor = null;
      scheduleDraw();
      return;
    }
    flushPendingPoints();
    if (activeStrokeId) {
      const finishedId = activeStrokeId;
      const finished = strokes.find((s) => s.id === finishedId);
      if (finished && finished.overflowPoints) {
        delete finished.overflowPoints;
      }
      activeStrokeId = null;
      invalidateCommittedLayer();
      scheduleDraw();
      sendAnnotate({ op: "end", id: finishedId, slide_key: currentSlideKey });
    }
  }

  function handleStageWheel(e) {
    if (!isOpen()) {
      return;
    }
    const rect = refreshStageRect();
    if (!rect) {
      return;
    }
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      const nextScale = Math.max(MIN_ANNOTATE_SCALE, Math.min(MAX_ANNOTATE_SCALE, vpScale * factor));
      const anchorX = (e.clientX - rect.left - vpPanX) / vpScale;
      const anchorY = (e.clientY - rect.top - vpPanY) / vpScale;
      setViewport(nextScale, e.clientX - rect.left - anchorX * nextScale, e.clientY - rect.top - anchorY * nextScale);
    } else if (vpScale > 1.01) {
      e.preventDefault();
      setViewport(vpScale, vpPanX - (e.deltaX || 0), vpPanY - (e.deltaY || 0));
    }
  }

  if (canvas) {
    canvas.addEventListener("pointerdown", handlePointerDown);
    canvas.addEventListener("pointermove", handlePointerMove);
    canvas.addEventListener("pointerup", finishPointer);
    canvas.addEventListener("pointercancel", finishPointer);
  }
  const stageWrapEl = stageEl && stageEl.parentElement;
  if (stageWrapEl && typeof stageWrapEl.addEventListener === "function") {
    const isPinchWrapTouch = (e) => {
      if (e.pointerType !== "touch") return false;
      if (e.target === canvas) return false;
      if (
        e.target &&
        typeof e.target.closest === "function" &&
        (e.target.closest("button") || e.target.closest(".zoom-minimap"))
      ) {
        return false;
      }
      return true;
    };
    stageWrapEl.addEventListener("pointerdown", (e) => {
      if (!isPinchWrapTouch(e)) return;
      const pid = e.pointerId !== undefined ? e.pointerId : 1;
      activeTouches.set(pid, { x: e.clientX, y: e.clientY });
      if (typeof stageWrapEl.setPointerCapture === "function" && e.pointerId !== undefined) {
        try {
          stageWrapEl.setPointerCapture(e.pointerId);
        } catch (_) {}
      }
      if (activeTouches.size >= 2) {
        e.preventDefault();
        abortIncipientStrokeForPinch();
        startPinchFromTouches();
      }
    });
    stageWrapEl.addEventListener("pointermove", (e) => {
      if (e.pointerType !== "touch" || e.target === canvas) return;
      handlePointerMove(e);
    });
    const finishWrapTouch = (e) => {
      if (e.pointerType !== "touch" || e.target === canvas) return;
      finishPointer(e);
    };
    stageWrapEl.addEventListener("pointerup", finishWrapTouch);
    stageWrapEl.addEventListener("pointercancel", finishWrapTouch);
  }
  if (stageEl && typeof stageEl.addEventListener === "function") {
    stageEl.addEventListener("wheel", handleStageWheel, { passive: false });
  }
  for (const pop of popovers) {
    pop.toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      haptic();
      const willOpen = pop.panel.hidden;
      closePopovers();
      pop.panel.hidden = !willOpen;
      pop.toggle.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) {
        clampPopoverToViewport(pop.panel);
      }
    });
  }
  if (zoomBtn) {
    zoomBtn.addEventListener("click", () => {
      haptic();
      closePopovers();
      resetZoom();
    });
  }
  if (toolGroup) {
    toolGroup.querySelectorAll("[data-annotate-tool]").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic();
        setTool(btn.getAttribute("data-annotate-tool"));
        closePopovers();
      });
    });
  }
  if (colorGroup) {
    colorGroup.querySelectorAll("[data-annotate-color]").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic();
        setColor(btn.getAttribute("data-annotate-color"));
        closePopovers();
      });
    });
  }
  if (sizeGroup) {
    sizeGroup.querySelectorAll("[data-annotate-size]").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic();
        setSize(btn.getAttribute("data-annotate-size"));
        closePopovers();
      });
    });
  }
  if (settingsStylusPressureBtn) {
    settingsStylusPressureBtn.addEventListener("click", () => {
      haptic();
      setStylusPressureEnabled(!stylusPressureEnabled);
    });
  }
  if (moderateBtn) {
    moderateBtn.addEventListener("click", () => {
      haptic();
      closePopovers();
      moderationMode = !moderationMode;
      selectedStrokeId = null;
      if (!moderationMode) {
        selectedAuthorIp = "";
        selectedAuthorName = "";
      } else {
        fetchAnnotations();
      }
      syncToolbarUi();
      scheduleDraw();
    });
  }
  if (modDeleteBtn) {
    modDeleteBtn.addEventListener("click", async () => {
      if (!selectedStrokeId) return;
      haptic();
      const targetId = selectedStrokeId;
      selectedStrokeId = null;
      await postAdminModAction(
        "/api/admin/annotations/delete-stroke",
        { stroke_id: targetId, slide_key: currentSlideKey },
        t("stroke_deleted", "Stroke removed")
      );
    });
  }
  if (modClearClientBtn) {
    modClearClientBtn.addEventListener("click", async () => {
      if (!selectedAuthorIp) return;
      haptic();
      const targetIp = selectedAuthorIp;
      const targetName = selectedAuthorName || targetIp;
      selectedStrokeId = null;
      await postAdminModAction(
        "/api/admin/annotations/clear-client",
        { ip: targetIp },
        `Cleared drawings from ${targetName}`
      );
    });
  }
  if (modBlockBtn) {
    modBlockBtn.addEventListener("click", async () => {
      if (!selectedAuthorIp) return;
      haptic();
      const targetIp = selectedAuthorIp;
      const targetName = selectedAuthorName || targetIp;
      const wantBlock = !blockedClientsMap.has(targetIp);
      const ok = await postAdminModAction(
        "/api/admin/clients/paint-block",
        { ip: targetIp, blocked: wantBlock },
        wantBlock ? `Blocked drawing for ${targetName}` : `Restored drawing for ${targetName}`
      );
      if (ok) {
        if (wantBlock) {
          blockedClientsMap.set(targetIp, targetName);
        } else {
          blockedClientsMap.delete(targetIp);
        }
        renderModerationBar();
      }
    });
  }
  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      syncToolbarUi();
    });
  }
  if (modal) {
    const annotateSheet = modal.querySelector(".modal-sheet");
    const annotateHeader = modal.querySelector(".annotate-header");
    let dragStartX = null;
    let dragStartY = null;
    let dragPointerId = null;
    let allowSwipeDown = false;

    const resetAnnotateDrag = () => {
      dragStartX = null;
      dragStartY = null;
      dragPointerId = null;
      allowSwipeDown = false;
      if (annotateSheet) {
        annotateSheet.style.transform = "";
        annotateSheet.style.transition = "";
      }
    };

    let dragTouchId = null;
    let lastTouchAt = 0;
    const bindSwipeCloseZone = (zoneEl) => {
      if (!zoneEl) {
        return;
      }
      const startAnnDrag = (clientX, clientY, target) => {
        if (
          target instanceof HTMLElement &&
          typeof target.closest === "function" &&
          target.closest("button, input, select")
        ) {
          allowSwipeDown = false;
          return false;
        }
        dragStartX = clientX;
        dragStartY = clientY;
        allowSwipeDown = true;
        return true;
      };
      const moveAnnDrag = (clientX, clientY, e) => {
        if (!allowSwipeDown || dragStartX === null || dragStartY === null) {
          return;
        }
        const dx = clientX - dragStartX;
        const dy = clientY - dragStartY;
        if (dy > 8 && dy > Math.abs(dx) * 1.1) {
          if (e.cancelable) e.preventDefault();
          if (annotateSheet) {
            annotateSheet.style.transition = "none";
            annotateSheet.style.transform = `translateY(${Math.min(dy * 0.65, 220)}px)`;
          }
        }
      };
      const endAnnDrag = (clientX, clientY) => {
        if (dragStartX === null || dragStartY === null) {
          return;
        }
        const dx = clientX - dragStartX;
        const dy = clientY - dragStartY;
        const shouldClose = allowSwipeDown && dy > 55 && dy > Math.abs(dx) * 1.15;
        if (shouldClose) {
          dragStartX = null;
          dragStartY = null;
          dragPointerId = null;
          dragTouchId = null;
          allowSwipeDown = false;
          haptic();
          closeModal(modal, { fromDrag: true });
        } else {
          dragTouchId = null;
          resetAnnotateDrag();
        }
      };

      zoneEl.addEventListener(
        "touchstart",
        (e) => {
          if (!e.touches || e.touches.length !== 1 || dragTouchId !== null) return;
          const touch = e.touches[0];
          if (startAnnDrag(touch.clientX, touch.clientY, e.target)) {
            lastTouchAt = Date.now();
            dragTouchId = touch.identifier;
          }
        },
        { passive: true }
      );
      zoneEl.addEventListener(
        "touchmove",
        (e) => {
          if (dragTouchId === null || !e.touches) return;
          const touch = Array.from(e.touches).find((t) => t.identifier === dragTouchId);
          if (touch) moveAnnDrag(touch.clientX, touch.clientY, e);
        },
        { passive: false }
      );
      zoneEl.addEventListener(
        "touchend",
        (e) => {
          if (dragTouchId === null || !e.changedTouches) return;
          const touch = Array.from(e.changedTouches).find((t) => t.identifier === dragTouchId);
          if (touch) {
            lastTouchAt = Date.now();
            endAnnDrag(touch.clientX, touch.clientY);
          }
        },
        { passive: true }
      );
      zoneEl.addEventListener(
        "touchcancel",
        () => {
          lastTouchAt = Date.now();
          dragTouchId = null;
          resetAnnotateDrag();
        },
        { passive: true }
      );

      zoneEl.addEventListener("pointerdown", (e) => {
        if (dragTouchId !== null || dragPointerId !== null) {
          return;
        }
        const isMouse = e.pointerType === "mouse";
        if (!isMouse && Date.now() - lastTouchAt < 400) {
          return;
        }
        if (isMouse && e.button !== 0) {
          return;
        }
        if (startAnnDrag(e.clientX, e.clientY, e.target)) {
          dragPointerId = e.pointerId;
          if (typeof zoneEl.setPointerCapture === "function") {
            try {
              zoneEl.setPointerCapture(e.pointerId);
            } catch (_) {}
          }
        }
      });
      zoneEl.addEventListener("pointermove", (e) => {
        if (dragPointerId !== null && e.pointerId === dragPointerId) {
          moveAnnDrag(e.clientX, e.clientY, e);
        }
      });
      zoneEl.addEventListener("pointerup", (e) => {
        if (dragPointerId === null || e.pointerId !== dragPointerId) {
          return;
        }
        if (typeof zoneEl.releasePointerCapture === "function") {
          try {
            zoneEl.releasePointerCapture(e.pointerId);
          } catch (_) {}
        }
        endAnnDrag(e.clientX, e.clientY);
      });
      zoneEl.addEventListener("pointercancel", (e) => {
        if (dragPointerId !== null && e.pointerId === dragPointerId) {
          resetAnnotateDrag();
        }
      });
    };

    bindSwipeCloseZone(dragHandle);
    bindSwipeCloseZone(annotateHeader);
  }
  if (bgImg && typeof bgImg.addEventListener === "function") {
    bgImg.addEventListener("load", () => {
      syncStageAspectFromImg(bgImg);
    });
    bgImg.addEventListener("error", () => {
      bgImg.hidden = true;
    });
  }
  if (undoBtn) {
    undoBtn.addEventListener("click", () => {
      closePopovers();
      undo();
    });
  }
  if (clearSlideBtn) {
    clearSlideBtn.addEventListener("click", () => {
      closePopovers();
      clearSlide();
    });
  }
  if (clearAllBtn) {
    clearAllBtn.addEventListener("click", () => {
      closePopovers();
      clearAll();
    });
  }
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      closePopovers();
      if (onTriggerAction) {
        onTriggerAction("prev", prevBtn);
      }
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      closePopovers();
      if (onTriggerAction) {
        onTriggerAction("next", nextBtn);
      }
    });
  }
  window.addEventListener("resize", () => {
    if (isOpen()) {
      refreshStageRect();
      setViewport(vpScale, vpPanX, vpPanY);
    }
    scheduleDraw();
  });

  syncThemeInkSwatch();
  syncToolbarUi();
  applyViewportTransform();

  return {
    open(triggerEl, latestState) {
      if (!modal) {
        return;
      }
      lastBgSrc = "";
      syncThemeInkSwatch();
      closePopovers();
      resetZoom();
      openModal(modal, triggerEl);
      if (onEnsureWs) {
        onEnsureWs();
      }
      syncFromPresenterState(latestState);
      fetchAnnotations();
      requestAnimationFrame(() => {
        refreshStageRect();
        drawCanvas();
      });
      setTimeout(() => {
        if (isOpen()) {
          refreshStageRect();
          drawCanvas();
        }
      }, 300);
    },
    close() {
      closePopovers();
      finishPointer();
      resetZoom();
      if (laserState.active) {
        sendLaser(false);
      }
      if (modal && !modal.hidden) {
        closeModal(modal);
      }
    },
    onModalClosed() {
      closePopovers();
      finishPointer();
      resetZoom();
      if (laserState.active) {
        sendLaser(false);
      }
      renderStageInkOverlay();
    },
    syncFromPresenterState,
    syncSettingsUi: syncToolbarUi,
    applySnapshot,
    setTool,
    setColor,
    setSize,
    setStylusPressureEnabled,
    getStylusPressureEnabled: () => stylusPressureEnabled,
    undo,
    clearSlide,
    clearAll,
    resetZoom,
    getViewport: () => ({ scale: vpScale, panX: vpPanX, panY: vpPanY }),
    getState: () => ({
      tool: activeTool,
      color: activeColor,
      size: SIZE_LEVELS[sizeIdx].id,
      stylusPressure: stylusPressureEnabled,
      slideKey: currentSlideKey,
      strokeCount: strokes.length,
      zoom: vpScale,
    }),
    isOpen,
    modalElement: modal,
  };
}
