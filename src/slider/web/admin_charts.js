// Live SVG System Health & Telemetry charts for the Admin Console (XSS-safe DOM/SVG)

import { t } from "./i18n.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const CHART_W = 560;
const CHART_H = 132;
const CHART_PAD_T = 8;
const CHART_PAD_B = 8;
const CHART_PLOT_H = CHART_H - CHART_PAD_T - CHART_PAD_B;
const VISIBLE_SLOTS = 30;
const PREFIX_PAD = 8;
const STEP_X = CHART_W / (VISIBLE_SLOTS - 1);
let chartGradSeq = 0;

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  return node;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function prefersReducedMotion() {
  try {
    return Boolean(
      typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  } catch (_) {
    return false;
  }
}

function canRunSmoothRaf() {
  return (
    !prefersReducedMotion() &&
    typeof requestAnimationFrame === "function" &&
    typeof cancelAnimationFrame === "function" &&
    typeof performance !== "undefined" &&
    typeof performance.now === "function"
  );
}

function computeMonotoneCubicSegments(points) {
  const n = points.length;
  if (n < 2) return [];
  if (n === 2) {
    const [p0, p1] = points;
    const step = (p1.x - p0.x) / 3;
    return [
      {
        x0: p0.x,
        y0: p0.y,
        c1x: p0.x + step,
        c1y: p0.y,
        c2x: p1.x - step,
        c2y: p1.y,
        x1: p1.x,
        y1: p1.y,
      },
    ];
  }
  const dx = new Array(n - 1);
  const slope = new Array(n - 1);
  for (let i = 0; i < n - 1; i += 1) {
    dx[i] = Math.max(0.0001, points[i + 1].x - points[i].x);
    slope[i] = (points[i + 1].y - points[i].y) / dx[i];
  }
  const tangents = new Array(n);
  tangents[0] = slope[0];
  tangents[n - 1] = slope[n - 2];
  for (let i = 1; i < n - 1; i += 1) {
    tangents[i] = slope[i - 1] * slope[i] <= 0 ? 0 : (slope[i - 1] + slope[i]) / 2;
  }
  for (let i = 0; i < n - 1; i += 1) {
    if (Math.abs(slope[i]) < 1e-6) {
      tangents[i] = 0;
      tangents[i + 1] = 0;
    } else {
      const a = tangents[i] / slope[i];
      const b = tangents[i + 1] / slope[i];
      const mag = Math.hypot(a, b);
      if (mag > 3) {
        const tau = 3 / mag;
        tangents[i] = tau * a * slope[i];
        tangents[i + 1] = tau * b * slope[i];
      }
    }
  }
  const segs = [];
  for (let i = 0; i < n - 1; i += 1) {
    const step = dx[i] / 3;
    segs.push({
      x0: points[i].x,
      y0: points[i].y,
      c1x: points[i].x + step,
      c1y: points[i].y + tangents[i] * step,
      c2x: points[i + 1].x - step,
      c2y: points[i + 1].y - tangents[i + 1] * step,
      x1: points[i + 1].x,
      y1: points[i + 1].y,
    });
  }
  return segs;
}

export function buildSmoothPath(points) {
  if (!points || points.length === 0) return "";
  if (points.length === 1) {
    return `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  }
  if (points.length === 2) {
    return `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)} L ${points[1].x.toFixed(1)} ${points[1].y.toFixed(1)}`;
  }
  const segs = computeMonotoneCubicSegments(points);
  let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  for (const s of segs) {
    d += ` C ${s.c1x.toFixed(1)} ${s.c1y.toFixed(1)} ${s.c2x.toFixed(1)} ${s.c2y.toFixed(1)} ${s.x1.toFixed(1)} ${s.y1.toFixed(1)}`;
  }
  return d;
}

function splitRightAlignedSegments(arr, niceMax) {
  const segments = [];
  let cur = [];
  const total = arr.length;
  for (let idx = 0; idx < total; idx += 1) {
    const raw = arr[idx];
    if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) {
      if (cur.length > 0) {
        segments.push(cur);
        cur = [];
      }
      continue;
    }
    const slotFromRight = total - 1 - idx;
    const x = CHART_W - slotFromRight * STEP_X;
    const clamped = Math.min(niceMax, Math.max(0, raw));
    const y = CHART_PAD_T + CHART_PLOT_H - (clamped / niceMax) * CHART_PLOT_H;
    cur.push({ x, y });
  }
  if (cur.length > 0) {
    segments.push(cur);
  }
  return segments;
}

function sampleSplineYAtX(pts, segs, targetX) {
  if (!pts || pts.length === 0) return null;
  if (pts.length === 1 || pts[pts.length - 1].x <= targetX) {
    return pts[pts.length - 1].y;
  }
  for (let i = pts.length - 2; i >= 0; i -= 1) {
    const a = pts[i];
    const b = pts[i + 1];
    if (a.x <= targetX && targetX <= b.x && b.x - a.x > 0.0001) {
      if (segs && i < segs.length) {
        const s = segs[i];
        let lo = 0;
        let hi = 1;
        for (let iter = 0; iter < 12; iter += 1) {
          const mid = 0.5 * (lo + hi);
          const mt = 1 - mid;
          const bx =
            mt * mt * mt * s.x0 +
            3 * mt * mt * mid * s.c1x +
            3 * mt * mid * mid * s.c2x +
            mid * mid * mid * s.x1;
          if (bx < targetX) lo = mid;
          else hi = mid;
        }
        const u = 0.5 * (lo + hi);
        const mt = 1 - u;
        return (
          mt * mt * mt * s.y0 +
          3 * mt * mt * u * s.c1y +
          3 * mt * u * u * s.c2y +
          u * u * u * s.y1
        );
      }
      const frac = (targetX - a.x) / (b.x - a.x);
      return a.y + (b.y - a.y) * frac;
    }
  }
  return pts[pts.length - 1].y;
}

function buildLegendRow(items) {
  if (!Array.isArray(items) || items.length === 0) return { row: null, labels: [] };
  const row = el("div", "health-chart-legend");
  const labels = [];
  for (const item of items) {
    const entry = el("span", "health-legend-item");
    const swatch = el("span", `health-legend-swatch${item.dashed ? " is-dashed" : ""}`);
    swatch.style.borderColor = item.color;
    const lblEl = el("span", "health-legend-label", item.label);
    entry.appendChild(swatch);
    entry.appendChild(lblEl);
    row.appendChild(entry);
    labels.push({ el: lblEl, key: item.key || "", fallback: item.label });
  }
  return { row, labels };
}

function createStreamingChartCard({
  titleKey = "",
  title,
  legend = [],
  maxHint = 10,
  unit = "",
  strokeVar = "var(--accent)",
  fillHex = "#3b82f6",
  secondaryStrokeVar = "var(--warn)",
  ariaLabel = "Telemetry chart",
}) {
  const card = el("div", "health-chart-card");
  const head = el("div", "health-chart-head");
  const titleEl = el("span", "health-chart-title", titleKey ? t(titleKey, title) : title);
  head.appendChild(titleEl);
  const readoutEl = el("span", "health-chart-readout", "—");
  head.appendChild(readoutEl);
  card.appendChild(head);

  const plotWrap = el("div", "health-chart-plot");
  const yAxis = el("div", "health-y-axis");
  const yTop = el("span", "health-y-tick", "");
  const yMid = el("span", "health-y-tick", "");
  const yBot = el("span", "health-y-tick", unit ? `0${unit}` : "0");
  yAxis.appendChild(yTop);
  yAxis.appendChild(yMid);
  yAxis.appendChild(yBot);
  plotWrap.appendChild(yAxis);

  const canvasBox = el("div", "health-chart-canvas-box");
  const svg = svgEl("svg", {
    viewBox: `0 0 ${CHART_W} ${CHART_H}`,
    class: "health-chart-svg",
    role: "img",
    "aria-label": ariaLabel,
    preserveAspectRatio: "none",
  });

  const gradId = `slider-chart-grad-${++chartGradSeq}`;
  const defs = svgEl("defs");
  const grad = svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
  grad.appendChild(svgEl("stop", { offset: "0%", "stop-color": fillHex, "stop-opacity": "0.32" }));
  grad.appendChild(svgEl("stop", { offset: "100%", "stop-color": fillHex, "stop-opacity": "0.02" }));
  defs.appendChild(grad);
  svg.appendChild(defs);

  for (const frac of [0, 0.5, 1]) {
    const y = CHART_PAD_T + CHART_PLOT_H * (1 - frac);
    svg.appendChild(
      svgEl("line", {
        x1: 0,
        y1: y.toFixed(1),
        x2: CHART_W,
        y2: y.toFixed(1),
        class: "health-grid-line",
        "vector-effect": "non-scaling-stroke",
      })
    );
  }

  const streamTrack = svgEl("g", { class: "health-chart-stream-track" });
  svg.appendChild(streamTrack);
  canvasBox.appendChild(svg);

  const emptyEl = el(
    "div",
    "health-chart-empty-overlay",
    t("waiting_live_samples", "Waiting for live samples…")
  );
  emptyEl.hidden = true;
  canvasBox.appendChild(emptyEl);

  const dotEl = el("span", "health-chart-last-dot");
  dotEl.style.background = strokeVar;
  dotEl.hidden = true;
  canvasBox.appendChild(dotEl);

  plotWrap.appendChild(canvasBox);
  card.appendChild(plotWrap);

  const foot = el("div", "health-chart-foot");
  const builtLegend = buildLegendRow(legend);
  if (builtLegend.row) foot.appendChild(builtLegend.row);
  const subEl = el("div", "health-chart-sub", "");
  foot.appendChild(subEl);
  card.appendChild(foot);

  let prevRenderPrim = [];
  let prevRenderSec = [];
  let curPrimRender = [];
  let curSecRender = [];
  let lastPrimSeg = null;
  let lastPrimCubic = null;
  let scrollOffset = 0; // in slot units (matches Qt _SmoothSplineCanvas)
  let scrollRate = 1.0; // slots / second
  let targetMaxY = maxHint;
  let displayMaxY = maxHint;
  let hasDataOnce = false;
  let totalSamplesSeen = 0;
  let lastTickMs = 0;
  let rafId = null;

  function stopAnim() {
    if (rafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafId);
    }
    rafId = null;
  }

  function sliceWithCushion(rawArr, prevRender, shift) {
    if (!Array.isArray(rawArr)) return { vis: [], render: [] };
    const vis = rawArr.length > VISIBLE_SLOTS ? rawArr.slice(-VISIBLE_SLOTS) : rawArr.slice();
    if (rawArr.length > VISIBLE_SLOTS) {
      return { vis, render: rawArr.slice(-(VISIBLE_SLOTS + PREFIX_PAD)) };
    }
    if (shift > 0 && prevRender.length >= VISIBLE_SLOTS) {
      const overlap = Math.max(0, vis.length - shift);
      const prefixEnd = Math.max(0, prevRender.length - overlap);
      const prefix = prevRender.slice(Math.max(0, prefixEnd - PREFIX_PAD), prefixEnd);
      return { vis, render: prefix.concat(vis) };
    }
    if (shift === 0 && prevRender.length > vis.length) {
      const prefixLen = Math.min(PREFIX_PAD, prevRender.length - vis.length);
      return { vis, render: prevRender.slice(0, prefixLen).concat(vis) };
    }
    return { vis, render: vis.slice() };
  }

  function placeDot(dxVal) {
    if (!lastPrimSeg || lastPrimSeg.length === 0) {
      dotEl.hidden = true;
      return;
    }
    const lastPt = lastPrimSeg[lastPrimSeg.length - 1];
    const rawX = lastPt.x + dxVal;
    const clampedX = Math.min(CHART_W, Math.max(0, rawX));
    const yAtEdge = sampleSplineYAtX(lastPrimSeg, lastPrimCubic, CHART_W - dxVal);
    const yFinal = rawX > CHART_W && yAtEdge !== null ? yAtEdge : lastPt.y;
    dotEl.style.left = `${(clampedX / CHART_W) * 100}%`;
    dotEl.style.top = `${(yFinal / CHART_H) * 100}%`;
    dotEl.hidden = false;
  }

  function rebuildPaths(maxY) {
    const fmtTick = (v) => (unit ? `${v}${unit}` : String(v));
    yTop.textContent = fmtTick(Math.round(maxY));
    yMid.textContent = fmtTick(Math.round(maxY / 2));

    const primSegments = splitRightAlignedSegments(curPrimRender, maxY);
    if (primSegments.length === 0) {
      streamTrack.replaceChildren();
      lastPrimSeg = null;
      lastPrimCubic = null;
      emptyEl.hidden = false;
      dotEl.hidden = true;
      return false;
    }
    emptyEl.hidden = true;

    const frag = document.createDocumentFragment();
    const baseY = (CHART_PAD_T + CHART_PLOT_H).toFixed(1);
    let finalSeg = null;
    let finalCubic = null;
    for (const pts of primSegments) {
      const segs = computeMonotoneCubicSegments(pts);
      const lineD = buildSmoothPath(pts);
      if (pts.length >= 2) {
        frag.appendChild(
          svgEl("path", {
            d: `${lineD} L ${pts[pts.length - 1].x.toFixed(1)} ${baseY} L ${pts[0].x.toFixed(1)} ${baseY} Z`,
            fill: `url(#${gradId})`,
            class: "health-chart-area-path",
          })
        );
      }
      frag.appendChild(
        svgEl("path", {
          d: lineD,
          fill: "none",
          stroke: strokeVar,
          "stroke-width": "2.2",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "vector-effect": "non-scaling-stroke",
          class: "health-chart-line-path",
        })
      );
      finalSeg = pts;
      finalCubic = segs;
    }

    if (curSecRender.length > 0) {
      const secSegments = splitRightAlignedSegments(curSecRender, maxY);
      const idx0 = Math.max(0, totalSamplesSeen - curSecRender.length);
      const dashOffset = ((idx0 * STEP_X) % 10).toFixed(2);
      for (const secPts of secSegments) {
        frag.appendChild(
          svgEl("path", {
            d: buildSmoothPath(secPts),
            fill: "none",
            stroke: secondaryStrokeVar,
            "stroke-width": "1.7",
            "stroke-dasharray": "6 4",
            "stroke-dashoffset": dashOffset,
            "stroke-linecap": "round",
            "vector-effect": "non-scaling-stroke",
          })
        );
      }
    }
    streamTrack.replaceChildren(frag);
    lastPrimSeg = finalSeg;
    lastPrimCubic = finalCubic;
    return true;
  }

  function ensureRafRunning() {
    if (rafId !== null || !canRunSmoothRaf()) {
      return;
    }
    lastTickMs = performance.now();
    let syncGuard = true;
    const step = (now) => {
      if (syncGuard) {
        // Synchronous mock rAF in unit tests: settle cleanly without recursing
        scrollOffset = 0;
        displayMaxY = targetMaxY;
        rebuildPaths(displayMaxY);
        streamTrack.setAttribute("transform", "translate(0 0)");
        placeDot(0);
        rafId = null;
        return;
      }
      const tsNow = typeof now === "number" ? now : performance.now();
      const dt = Math.max(0.004, Math.min(0.05, (tsNow - lastTickMs) / 1000));
      lastTickMs = tsNow;

      const catchup = 1.0 + Math.max(0, scrollOffset - 1.05) * 0.65;
      scrollOffset = Math.max(0, scrollOffset - scrollRate * catchup * dt);

      const yDiff = targetMaxY - displayMaxY;
      let needPathRebuild = false;
      if (Math.abs(yDiff) > 0.05) {
        displayMaxY += yDiff * Math.min(1, dt * 6.5);
        needPathRebuild = true;
      } else if (displayMaxY !== targetMaxY) {
        displayMaxY = targetMaxY;
        needPathRebuild = true;
      }

      if (needPathRebuild) {
        rebuildPaths(displayMaxY);
      }
      const dxVal = scrollOffset * STEP_X;
      streamTrack.setAttribute("transform", `translate(${dxVal.toFixed(2)} 0)`);
      placeDot(dxVal);

      if (scrollOffset > 0.001 || Math.abs(targetMaxY - displayMaxY) > 0.05) {
        rafId = requestAnimationFrame(step);
      } else {
        scrollOffset = 0;
        displayMaxY = targetMaxY;
        streamTrack.setAttribute("transform", "translate(0 0)");
        placeDot(0);
        rafId = null;
      }
    };
    rafId = requestAnimationFrame(step);
    syncGuard = false;
  }

  function retranslate() {
    if (titleKey) {
      titleEl.textContent = t(titleKey, title);
    }
    emptyEl.textContent = t("waiting_live_samples", "Waiting for live samples…");
    for (const item of builtLegend.labels) {
      if (item.key) {
        item.el.textContent = t(item.key, item.fallback);
      }
    }
  }

  function update({
    values,
    secondaryValues = null,
    readout,
    subtext,
    shift = 0,
    sampleDtS = null,
  }) {
    retranslate();
    readoutEl.textContent = readout;
    subEl.textContent = subtext || "";

    const prevVisLen = Math.min(VISIBLE_SLOTS, prevRenderPrim.length);
    const primSliced = sliceWithCushion(values, prevRenderPrim, shift);
    const secSliced = Array.isArray(secondaryValues)
      ? sliceWithCushion(secondaryValues, prevRenderSec, shift)
      : { vis: [], render: [] };
    prevRenderPrim = primSliced.render;
    prevRenderSec = secSliced.render;
    curPrimRender = primSliced.render;
    curSecRender = secSliced.render;

    const validPrim = primSliced.vis.filter((v) => typeof v === "number" && Number.isFinite(v) && v >= 0);
    const validSec = secSliced.vis.filter((v) => typeof v === "number" && Number.isFinite(v) && v >= 0);
    const peak = Math.max(maxHint, ...validPrim, ...validSec, 1);
    targetMaxY = peak <= 10 ? Math.ceil(peak) : Math.ceil(peak / 5) * 5;

    const hasValid = validPrim.length > 0;
    if (!hasValid) {
      stopAnim();
      scrollOffset = 0;
      displayMaxY = targetMaxY;
      totalSamplesSeen = 0;
      rebuildPaths(displayMaxY);
      streamTrack.setAttribute("transform", "translate(0 0)");
      return;
    }

    if (!hasDataOnce) {
      hasDataOnce = true;
      totalSamplesSeen = curPrimRender.length;
      displayMaxY = targetMaxY;
      scrollOffset = 0;
      rebuildPaths(displayMaxY);
      streamTrack.setAttribute("transform", "translate(0 0)");
      placeDot(0);
      return;
    }

    if (shift > 0 && canRunSmoothRaf()) {
      totalSamplesSeen += shift;
      if (typeof sampleDtS === "number" && Number.isFinite(sampleDtS) && sampleDtS > 0) {
        const instRate = Math.max(0.4, Math.min(2.5, 1.0 / sampleDtS));
        scrollRate = scrollRate * 0.7 + instRate * 0.3;
      }
      scrollOffset = Math.min(PREFIX_PAD - 1, scrollOffset + shift);
      rebuildPaths(displayMaxY);
      const dxVal = scrollOffset * STEP_X;
      streamTrack.setAttribute("transform", `translate(${dxVal.toFixed(2)} 0)`);
      placeDot(dxVal);
      ensureRafRunning();
      return;
    }

    // Preserve in-flight smooth glide across non-shift polls unless series reset/shrank
    if (
      shift === 0 &&
      primSliced.vis.length >= prevVisLen &&
      (scrollOffset > 0.001 || Math.abs(targetMaxY - displayMaxY) > 0.05) &&
      canRunSmoothRaf()
    ) {
      rebuildPaths(displayMaxY);
      const dxVal = scrollOffset * STEP_X;
      streamTrack.setAttribute("transform", `translate(${dxVal.toFixed(2)} 0)`);
      placeDot(dxVal);
      ensureRafRunning();
      return;
    }

    stopAnim();
    scrollOffset = 0;
    displayMaxY = targetMaxY;
    if (primSliced.vis.length < prevVisLen) {
      totalSamplesSeen = curPrimRender.length;
    }
    rebuildPaths(displayMaxY);
    streamTrack.setAttribute("transform", "translate(0 0)");
    placeDot(0);
  }

  return { card, update, stopAnim, retranslate };
}

function createHistogramCard() {
  const card = el("div", "health-chart-card");
  const head = el("div", "health-chart-head");
  const titleEl = el(
    "span",
    "health-chart-title",
    t("chart_encode_dist", "Encode Latency Distribution")
  );
  head.appendChild(titleEl);
  const readoutEl = el("span", "health-chart-readout", "—");
  head.appendChild(readoutEl);
  card.appendChild(head);

  const specs = [
    ["lt_5ms", "<5ms"],
    ["5_15ms", "5–15ms"],
    ["15_30ms", "15–30ms"],
    ["30_60ms", "30–60ms"],
    ["gt_60ms", ">60ms"],
  ];
  const bars = el("div", "health-hist-bars");
  const rows = specs.map(([key, label], idx) => {
    const col = el("div", "health-hist-col");
    const track = el("div", "health-hist-track");
    const fill = el("div", "health-hist-fill");
    track.appendChild(fill);
    const cntEl = el("span", "health-hist-cnt", "0");
    col.appendChild(track);
    col.appendChild(cntEl);
    col.appendChild(el("span", "health-hist-lbl", label));
    bars.appendChild(col);
    return { key, idx, fill, cntEl };
  });
  card.appendChild(bars);
  const subEl = el("div", "health-chart-sub", "");
  card.appendChild(subEl);

  function update(buckets, encode) {
    titleEl.textContent = t("chart_encode_dist", "Encode Latency Distribution");
    const p95 =
      encode && encode.p95 !== null && encode.p95 !== undefined ? `${encode.p95}ms p95` : "—";
    readoutEl.textContent = p95;
    const counts = rows.map((r) => Number((buckets && buckets[r.key]) || 0));
    const maxVal = Math.max(1, ...counts);
    rows.forEach((r, i) => {
      const cnt = counts[i];
      const pct = cnt > 0 ? Math.max(8, Math.round((cnt / maxVal) * 100)) : 2;
      r.fill.style.height = `${pct}%`;
      r.fill.classList.toggle("is-warn", r.idx >= 3 && cnt > 0);
      r.fill.classList.toggle("is-danger", r.idx === 4 && cnt > 0);
      r.cntEl.textContent = String(cnt);
    });
    const kf = Number((encode && encode.keyframes) || 0);
    const dl = Number((encode && encode.deltas) || 0);
    const sk = Number((encode && encode.skipped_identical) || 0);
    subEl.textContent = `${t("chart_keyframes", "Keyframes")}: ${kf} · ${t("chart_deltas", "Deltas")}: ${dl} · ${t("chart_skipped", "Skipped identical")}: ${sk}`;
  }

  return { card, update };
}

function mountChartsDashboard(container) {
  const grid = el("div", "health-charts-grid");
  const fpsChart = createStreamingChartCard({
    titleKey: "chart_preview_fps",
    title: "Preview Stream FPS",
    maxHint: 24,
    strokeVar: "var(--ok)",
    fillHex: "#22c55e",
    ariaLabel: "Preview frames per second history",
    legend: [
      {
        key: "legend_fps",
        color: "var(--ok)",
        label: t("legend_fps", "Frames / sec (FPS)"),
        dashed: false,
      },
    ],
  });
  const rttChart = createStreamingChartCard({
    titleKey: "chart_rtt_jitter",
    title: "Network Ping / RTT & Jitter",
    maxHint: 25,
    unit: "ms",
    strokeVar: "var(--accent)",
    fillHex: "#3b82f6",
    secondaryStrokeVar: "var(--warn)",
    ariaLabel: "Network RTT and jitter milliseconds history",
    legend: [
      { key: "legend_rtt", color: "var(--accent)", label: t("legend_rtt", "RTT (ms)"), dashed: false },
      {
        key: "legend_jitter",
        color: "var(--warn)",
        label: t("legend_jitter", "Jitter (ms)"),
        dashed: true,
      },
    ],
  });
  const encChart = createStreamingChartCard({
    titleKey: "chart_encode_latency",
    title: "Frame Encode Latency & Throughput",
    maxHint: 20,
    unit: "ms",
    strokeVar: "var(--accent-text)",
    fillHex: "#93c5fd",
    secondaryStrokeVar: "var(--ok)",
    ariaLabel: "Frame encode duration milliseconds history",
    legend: [
      {
        key: "legend_encode",
        color: "var(--accent-text)",
        label: t("legend_encode", "Encode (ms)"),
        dashed: false,
      },
      {
        key: "legend_throughput",
        color: "var(--ok)",
        label: t("legend_throughput", "Throughput (KB/s ÷ 4)"),
        dashed: true,
      },
    ],
  });
  const histCard = createHistogramCard();
  grid.appendChild(fpsChart.card);
  grid.appendChild(rttChart.card);
  grid.appendChild(encChart.card);
  grid.appendChild(histCard.card);

  const summary = el("div", "health-metrics-strip");
  const clientStrip = el("div", "health-clients-rtt");
  clientStrip.hidden = true;

  const frag = document.createDocumentFragment();
  frag.appendChild(grid);
  frag.appendChild(summary);
  frag.appendChild(clientStrip);
  container.replaceChildren(frag);

  return {
    grid,
    fpsChart,
    rttChart,
    encChart,
    histCard,
    summary,
    clientStrip,
    lastTs: null,
    lastLen: 0,
    lastPollAt: 0,
  };
}

export function renderAdminHealthCharts(container, telemetry) {
  if (!container) return;
  if (!telemetry || typeof telemetry !== "object") {
    if (container._sliderChartsState) {
      container._sliderChartsState.fpsChart.stopAnim();
      container._sliderChartsState.rttChart.stopAnim();
      container._sliderChartsState.encChart.stopAnim();
      container._sliderChartsState = null;
    }
    container.replaceChildren(
      el("div", "device-meta", t("telemetry_unavailable", "Telemetry unavailable."))
    );
    return;
  }

  const existing = container._sliderChartsState;
  const stillMounted = Boolean(
    existing &&
      existing.grid &&
      (typeof container.contains !== "function" || container.contains(existing.grid))
  );
  if (existing && !stillMounted) {
    existing.fpsChart.stopAnim();
    existing.rttChart.stopAnim();
    existing.encChart.stopAnim();
    container._sliderChartsState = null;
  }
  const firstPaint = !container._sliderChartsState;
  const st = container._sliderChartsState || mountChartsDashboard(container);
  container._sliderChartsState = st;
  if (container.dataset) {
    container.dataset.chartsMounted = "1";
  }
  container.classList.toggle("is-charts-entering", firstPaint);

  const history = Array.isArray(telemetry.history) ? telemetry.history : [];
  const rtt = telemetry.rtt_ms || {};
  const enc = telemetry.encode_ms || {};

  let shift = 0;
  let sampleDtS = null;
  const nowMs =
    typeof performance !== "undefined" && typeof performance.now === "function"
      ? performance.now()
      : Date.now();
  const validTs = history.map((h) => Number(h && h.ts ? h.ts : 0)).filter((tsVal) => tsVal > 0);
  if (validTs.length > 0) {
    const latestTs = validTs[validTs.length - 1];
    if (st.lastTs !== null && latestTs > st.lastTs) {
      let newer = 0;
      for (let i = validTs.length - 1; i >= 0; i -= 1) {
        if (validTs[i] > st.lastTs) newer += 1;
        else break;
      }
      shift = Math.max(1, Math.min(6, newer));
      const perSample = (latestTs - st.lastTs) / 1000 / shift;
      sampleDtS = Math.max(0.35, Math.min(3.0, perSample));
    }
    st.lastTs = latestTs;
  } else if (st.lastLen > 0 && history.length > st.lastLen) {
    shift = Math.min(6, history.length - st.lastLen);
    if (st.lastPollAt > 0) {
      sampleDtS = Math.max(0.35, Math.min(3.0, (nowMs - st.lastPollAt) / 1000 / shift));
    }
  }
  st.lastLen = history.length;
  if (shift > 0 || st.lastPollAt === 0) {
    st.lastPollAt = nowMs;
  }

  const fpsSeries = history.map((h) => Number(h.fps || 0));
  const rttSeries = history.map((h) => (typeof h.rtt_ms === "number" ? h.rtt_ms : null));
  const jitterSeries = history.map((h) =>
    typeof h.rtt_ms === "number" ? Number(h.jitter_ms || 0) : null
  );
  const encSeries = history.map((h) => Number(h.encode_ms || 0));
  const kbpsSeries = history.map((h) => Number(h.kbps || 0));

  const curFps = typeof enc.fps === "number" ? `${enc.fps.toFixed(1)} FPS` : "0.0 FPS";
  const curKbps = typeof enc.kbps === "number" ? `${enc.kbps.toFixed(1)} KB/s` : "0 KB/s";
  st.fpsChart.update({
    values: fpsSeries,
    readout: curFps,
    subtext: `${t("chart_throughput", "Throughput")}: ${curKbps} · ${t("chart_avg_packet", "Avg packet")}: ${enc.avg_kb ?? 0} KB`,
    shift,
    sampleDtS,
  });

  const rttLast = rtt.last !== null && rtt.last !== undefined ? `${rtt.last} ms` : "—";
  st.rttChart.update({
    values: rttSeries,
    secondaryValues: jitterSeries,
    readout: rttLast,
    subtext: `p50: ${rtt.p50 ?? "—"}ms · p95: ${rtt.p95 ?? "—"}ms · ${t("diag_jitter", "Jitter")}: ${rtt.jitter ?? 0}ms`,
    shift,
    sampleDtS,
  });

  const encLast = enc.last !== null && enc.last !== undefined ? `${enc.last} ms` : "—";
  st.encChart.update({
    values: encSeries,
    secondaryValues: kbpsSeries.map((k) => Math.min(60, k / 4)),
    readout: encLast,
    subtext: `${t("chart_avg", "Avg")}: ${enc.avg ?? "—"}ms · p50: ${enc.p50 ?? "—"}ms · BW: ${curKbps}`,
    shift,
    sampleDtS,
  });

  st.histCard.update(enc.buckets || {}, enc);

  const pillItems = [
    `${t("chart_frames", "Frames")}: ${telemetry.frames_sent ?? 0}`,
    `${t("chart_dropped", "Dropped")}: ${telemetry.dropped_frames ?? 0} (${telemetry.packet_loss_pct ?? 0}%)`,
    `${t("chart_ws_queue", "WS Queue")}: ${telemetry.queue_depth ?? 0} (${t("chart_peak", "peak")} ${telemetry.max_queue_depth ?? 0})`,
    `WS: ${telemetry.ws_connections ?? 0} · SSE: ${telemetry.sse_connections ?? 0}`,
    `${t("chart_fallbacks", "Fallbacks")}: ${telemetry.ws_fallbacks ?? 0}`,
  ];
  const sumFrag = document.createDocumentFragment();
  for (const txt of pillItems) {
    sumFrag.appendChild(el("span", "health-metric-chip", txt));
  }
  st.summary.replaceChildren(sumFrag);

  const perClient = telemetry.per_client_rtt || {};
  const clientEntries = Object.entries(perClient);
  if (clientEntries.length > 0) {
    const cFrag = document.createDocumentFragment();
    clientEntries.slice(0, 6).forEach(([ip, cst]) => {
      cFrag.appendChild(
        el(
          "span",
          "health-client-chip",
          `${ip} · ${cst.last_ms}ms (${t("chart_avg_short", "avg")} ${cst.avg_ms}ms, ±${cst.jitter_ms}ms, ${(cst.transport || "ws").toUpperCase()})`
        )
      );
    });
    st.clientStrip.replaceChildren(cFrag);
    st.clientStrip.hidden = false;
  } else {
    st.clientStrip.replaceChildren();
    st.clientStrip.hidden = true;
  }
}
