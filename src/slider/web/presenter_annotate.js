// Interactive slide annotation (Pen, Translucent Highlighter, Live Visual Laser) canvas controller

import { isModalVisible } from "./dom_utils.js";

const PALETTE_COLORS = ["#ef4444", "#facc15", "#38bdf8", "#4ade80", "#ffffff"];

const SIZE_LEVELS = [
  { id: "S", pen: 0.0035, highlighter: 0.02, laser: 0.7, dotCls: "size-dot-sm" },
  { id: "M", pen: 0.006, highlighter: 0.032, laser: 1.0, dotCls: "size-dot-md" },
  { id: "L", pen: 0.011, highlighter: 0.048, laser: 1.5, dotCls: "size-dot-lg" },
];

const TOOL_META = {
  pen: { icon: "✎", label: "Pen" },
  highlighter: { icon: "🖍", label: "Highlight" },
  laser: { icon: "◉", label: "Laser" },
};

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

export function transformViewportPoint(clientX, clientY, stageRect, viewport = null) {
  if (!stageRect || stageRect.width <= 0 || stageRect.height <= 0) {
    return null;
  }
  const scale = viewport && viewport.scale > 1 ? viewport.scale : 1;
  const panX = viewport ? Number(viewport.panX) || 0 : 0;
  const panY = viewport ? Number(viewport.panY) || 0 : 0;
  const localX = (clientX - stageRect.left - panX) / scale;
  const localY = (clientY - stageRect.top - panY) / scale;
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
}) {
  const modal = document.getElementById("annotate-modal");
  const overlayWarnEl = document.getElementById("annotate-overlay-warn");
  const stageEl = document.getElementById("annotate-stage");
  const viewportEl = document.getElementById("annotate-viewport");
  const canvas = document.getElementById("annotate-canvas");
  const bgImg = document.getElementById("annotate-bg-img");
  const slideLabelEl = document.getElementById("annotate-slide-label");
  const prevBtn = document.getElementById("annotate-prev-btn");
  const nextBtn = document.getElementById("annotate-next-btn");
  const sizeGroup = document.getElementById("annotate-sizes");
  const dragHandle = document.getElementById("annotate-drag-handle");
  const undoBtn = document.getElementById("annotate-undo-btn");
  const clearSlideBtn = document.getElementById("annotate-clear-slide-btn");
  const clearAllBtn = document.getElementById("annotate-clear-all-btn");
  const toolGroup = document.getElementById("annotate-tools");
  const colorGroup = document.getElementById("annotate-colors");
  const zoomBtn = document.getElementById("annotate-zoom-btn");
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
  let currentSlideKey = "0:1";
  let strokes = [];
  let laserState = { active: false, x: 0.5, y: 0.5, color: "#ef4444", size: 1.0 };
  let activePointerId = null;
  let activeStrokeId = null;
  let activeStrokeStartedAt = 0;
  let pendingPoints = [];
  let flushTimer = null;
  let lastLaserSentAt = 0;
  let strokeSeq = 0;
  let cachedStageRect = null;
  let drawRafId = null;
  let laserHttpInFlight = false;
  let queuedLaserHttpPayload = null;
  let lastBgSrc = "";
  let vpScale = 1.0;
  let vpPanX = 0;
  let vpPanY = 0;
  const activeTouches = new Map();
  let pinchState = null;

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

  function applyViewportTransform() {
    if (viewportEl && viewportEl.style) {
      viewportEl.style.transform =
        vpScale <= 1.001
          ? ""
          : `translate3d(${vpPanX.toFixed(1)}px, ${vpPanY.toFixed(1)}px, 0) scale(${vpScale.toFixed(4)})`;
    }
    if (zoomBtn) {
      const pct = Math.round(vpScale * 100);
      zoomBtn.textContent = `${pct}%`;
      zoomBtn.classList.toggle("is-zoomed", vpScale > 1.01);
    }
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
    vpScale = clamped.scale;
    vpPanX = clamped.panX;
    vpPanY = clamped.panY;
    applyViewportTransform();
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

  function drawSingleStroke(ctx, stroke, w, h, scale) {
    const pts = stroke.points || [];
    if (pts.length === 0) {
      return;
    }
    const isHl = stroke.tool === "highlighter";
    ctx.save();
    ctx.globalAlpha = isHl ? 0.36 : 0.95;
    ctx.strokeStyle = stroke.color || "#ef4444";
    ctx.fillStyle = stroke.color || "#ef4444";
    const lw = Math.max(2, (stroke.width || 0.005) * scale);
    ctx.lineWidth = lw;
    const x0 = pts[0][0] * w;
    const y0 = pts[0][1] * h;
    if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(x0, y0, lw / 2, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.beginPath();
      ctx.moveTo(x0, y0);
      for (let i = 1; i < pts.length; i += 1) {
        ctx.lineTo(pts[i][0] * w, pts[i][1] * h);
      }
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawCanvas() {
    drawRafId = null;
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

    if (laserState.active) {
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
  }

  function scheduleDraw() {
    if (typeof requestAnimationFrame !== "function") {
      drawCanvas();
      return;
    }
    if (drawRafId === null) {
      drawRafId = requestAnimationFrame(drawCanvas);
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

  function schedulePointFlush() {
    if (flushTimer !== null) {
      return;
    }
    flushTimer = setTimeout(flushPendingPoints, 18);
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
    if (toolIconEl) {
      toolIconEl.textContent = meta.icon;
    }
    if (toolLabelEl) {
      toolLabelEl.textContent = meta.label;
    }
    if (colorPreviewEl && colorPreviewEl.style) {
      colorPreviewEl.style.background = activeColor;
    }
    if (sizePreviewEl) {
      const level = SIZE_LEVELS[sizeIdx] || SIZE_LEVELS[1];
      sizePreviewEl.className = `size-dot ${level.dotCls}`;
    }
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
    if (tool !== "laser" && tool !== "pen" && tool !== "highlighter") {
      return;
    }
    if (activePointerId !== null) {
      finishPointer();
    }
    activeTool = tool;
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
      strokes = strokes.slice(0, -1);
      drawCanvas();
    }
    sendAnnotate({ op: "undo", slide_key: currentSlideKey });
  }

  function clearSlide() {
    haptic();
    strokes = [];
    drawCanvas();
    sendAnnotate({ op: "clear_slide", slide_key: currentSlideKey });
  }

  function clearAll() {
    haptic();
    strokes = [];
    laserState = { ...laserState, active: false };
    drawCanvas();
    sendAnnotate({ op: "clear_all" });
  }

  function applySnapshot(snap) {
    if (!snap) {
      return;
    }
    const prevKey = currentSlideKey;
    if (snap.active_slide_key) {
      currentSlideKey = snap.active_slide_key;
    } else if (snap.slide_key) {
      currentSlideKey = snap.slide_key;
    }
    const sameSlide = currentSlideKey === prevKey;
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
          points: Array.isArray(s.points) ? s.points.map((pt) => [pt[0], pt[1]]) : [],
        };
      });
      if (activeLocal && !nextStrokes.some((s) => s.id === activeLocal.id)) {
        nextStrokes.push(activeLocal);
      }
      strokes = nextStrokes;
    }
    if (snap.laser) {
      laserState = {
        active: Boolean(snap.laser.active),
        x: typeof snap.laser.x === "number" ? snap.laser.x : 0.5,
        y: typeof snap.laser.y === "number" ? snap.laser.y : 0.5,
        color: snap.laser.color || activeColor,
      };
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

  function syncFromPresenterState(state) {
    if (!state) {
      return;
    }
    if (overlayWarnEl && state.overlay_status) {
      const ov = state.overlay_status;
      const fallbackActive = Boolean(ov.enabled && (ov.failed || ov.available === false));
      overlayWarnEl.hidden = !fallbackActive;
      if (fallbackActive && ov.fallback_reason) {
        overlayWarnEl.textContent = `Host overlay unavailable (${ov.fallback_reason}) — browser-only ink active.`;
      }
    }
    if (state.annotation_slide_key && state.annotation_slide_key !== currentSlideKey) {
      currentSlideKey = state.annotation_slide_key;
      resetZoom();
      if (isOpen()) {
        fetchAnnotations();
      }
    }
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
    if (bgImg && isOpen()) {
      const deckId = state.deck_id || 0;
      const cur = state.current_slide || 1;
      let nextSrc = "";
      if (presFocused && state.preview_source === "deck" && state.thumbs_ready && deckId > 0) {
        nextSrc = `${basePath}/api/slides/${cur}/thumb?d=${deckId}`;
      } else if (state.preview_available) {
        const ver = state.preview_version || 0;
        nextSrc = `${basePath}/api/preview?v=${ver}`;
      }
      if (nextSrc) {
        if (nextSrc !== lastBgSrc) {
          lastBgSrc = nextSrc;
          bgImg.src = nextSrc;
        }
        bgImg.hidden = false;
      } else {
        lastBgSrc = "";
        bgImg.hidden = true;
      }
    }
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
    finishPointer();
  }

  function handlePointerDown(e) {
    closePopovers();
    const pid = e.pointerId !== undefined ? e.pointerId : 1;
    const isTouch = e.pointerType === "touch";
    if (isTouch) {
      activeTouches.set(pid, { x: e.clientX, y: e.clientY });
      if (activeTouches.size >= 2) {
        e.preventDefault();
        abortIncipientStrokeForPinch();
        startPinchFromTouches();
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
    const pt = transformViewportPoint(e.clientX, e.clientY, refreshStageRect(), {
      scale: vpScale,
      panX: vpPanX,
      panY: vpPanY,
    });
    if (!pt) {
      return;
    }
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
    strokeSeq += 1;
    const sid = `s${Date.now().toString(36)}_${strokeSeq}`;
    activeStrokeId = sid;
    activeStrokeStartedAt = Date.now();
    const width = strokeWidthForTool(activeTool, sizeIdx);
    const stroke = { id: sid, tool: activeTool, color: activeColor, width, points: [pt] };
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
        points: [pt],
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
    const pt = transformViewportPoint(e.clientX, e.clientY, cachedStageRect || refreshStageRect(), {
      scale: vpScale,
      panX: vpPanX,
      panY: vpPanY,
    });
    if (!pt) {
      return;
    }
    if (activeTool === "laser") {
      sendLaser(true, pt[0], pt[1]);
      return;
    }
    const current = strokes.find((s) => s.id === activeStrokeId);
    if (!current) {
      return;
    }
    const last = current.points[current.points.length - 1];
    if (last && Math.hypot(pt[0] - last[0], pt[1] - last[1]) < 0.0025) {
      return;
    }
    current.points.push(pt);
    pendingPoints.push(pt);
    scheduleDraw();
    if (pendingPoints.length >= 12) {
      flushPendingPoints();
    } else {
      schedulePointFlush();
    }
  }

  function finishPointer(e) {
    if (e && e.pointerId !== undefined) {
      activeTouches.delete(e.pointerId);
      if (pinchState && activeTouches.size < 2) {
        pinchState = null;
      }
      if (activePointerId !== null && e.pointerId !== activePointerId) {
        return;
      }
    } else {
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
    flushPendingPoints();
    if (activeStrokeId) {
      const finishedId = activeStrokeId;
      activeStrokeId = null;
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
  if (modal) {
    const annotateSheet = modal.querySelector(".modal-sheet");
    const annotateHeader = modal.querySelector(".annotate-header");
    let dragStartX = null;
    let dragStartY = null;
    let allowSwipeDown = false;

    const resetAnnotateDrag = () => {
      dragStartX = null;
      dragStartY = null;
      allowSwipeDown = false;
      if (annotateSheet) {
        annotateSheet.style.transform = "";
        annotateSheet.style.transition = "";
      }
    };

    const bindSwipeCloseZone = (zoneEl) => {
      if (!zoneEl) {
        return;
      }
      zoneEl.addEventListener(
        "touchstart",
        (e) => {
          if (e.touches.length !== 1) {
            return;
          }
          const target = e.target;
          if (
            target instanceof HTMLElement &&
            typeof target.closest === "function" &&
            target.closest("button, input, select")
          ) {
            allowSwipeDown = false;
            return;
          }
          dragStartX = e.touches[0].clientX;
          dragStartY = e.touches[0].clientY;
          allowSwipeDown = true;
        },
        { passive: true }
      );
      zoneEl.addEventListener(
        "touchmove",
        (e) => {
          if (!allowSwipeDown || dragStartX === null || dragStartY === null || e.touches.length !== 1) {
            return;
          }
          const dx = e.touches[0].clientX - dragStartX;
          const dy = e.touches[0].clientY - dragStartY;
          if (dy > 8 && dy > Math.abs(dx) * 1.1) {
            e.preventDefault();
            if (annotateSheet) {
              annotateSheet.style.transition = "none";
              annotateSheet.style.transform = `translateY(${Math.min(dy * 0.65, 220)}px)`;
            }
          }
        },
        { passive: false }
      );
      zoneEl.addEventListener(
        "touchend",
        (e) => {
          if (dragStartX === null || dragStartY === null || e.changedTouches.length !== 1) {
            resetAnnotateDrag();
            return;
          }
          const dx = e.changedTouches[0].clientX - dragStartX;
          const dy = e.changedTouches[0].clientY - dragStartY;
          const shouldClose = allowSwipeDown && dy > 55 && dy > Math.abs(dx) * 1.15;
          if (shouldClose) {
            dragStartX = null;
            dragStartY = null;
            allowSwipeDown = false;
            haptic();
            closeModal(modal, { fromDrag: true });
          } else {
            resetAnnotateDrag();
          }
        },
        { passive: true }
      );
      zoneEl.addEventListener("touchcancel", resetAnnotateDrag);
    };

    bindSwipeCloseZone(dragHandle);
    bindSwipeCloseZone(annotateHeader);
  }
  if (bgImg && typeof bgImg.addEventListener === "function") {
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
      scheduleDraw();
    }
  });

  syncToolbarUi();
  applyViewportTransform();

  return {
    open(triggerEl, latestState) {
      if (!modal) {
        return;
      }
      lastBgSrc = "";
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
    },
    syncFromPresenterState,
    applySnapshot,
    setTool,
    setColor,
    setSize,
    undo,
    clearSlide,
    clearAll,
    resetZoom,
    getViewport: () => ({ scale: vpScale, panX: vpPanX, panY: vpPanY }),
    getState: () => ({
      tool: activeTool,
      color: activeColor,
      size: SIZE_LEVELS[sizeIdx].id,
      slideKey: currentSlideKey,
      strokeCount: strokes.length,
      zoom: vpScale,
    }),
    isOpen,
    modalElement: modal,
  };
}
