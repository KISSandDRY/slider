// Live SVG System Health & Telemetry charts for the Admin Console (XSS-safe DOM/SVG)

const SVG_NS = "http://www.w3.org/2000/svg";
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

export function buildSmoothPath(points) {
  if (!points || points.length === 0) return "";
  if (points.length === 1) {
    return `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  }
  if (points.length === 2) {
    return `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)} L ${points[1].x.toFixed(1)} ${points[1].y.toFixed(1)}`;
  }
  // Fritsch-Carlson monotone cubic Hermite spline (zero overshoot, silky smooth curves)
  const n = points.length;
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
    if (slope[i - 1] * slope[i] <= 0) {
      tangents[i] = 0;
    } else {
      tangents[i] = (slope[i - 1] + slope[i]) / 2;
    }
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
  let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  for (let i = 0; i < n - 1; i += 1) {
    const step = dx[i] / 3;
    const c1x = points[i].x + step;
    const c1y = points[i].y + tangents[i] * step;
    const c2x = points[i + 1].x - step;
    const c2y = points[i + 1].y - tangents[i + 1] * step;
    d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)} ${c2x.toFixed(1)} ${c2y.toFixed(1)} ${points[i + 1].x.toFixed(1)} ${points[i + 1].y.toFixed(1)}`;
  }
  return d;
}

function splitSegments(arr, count, plotW, plotH, padT, niceMax) {
  const segments = [];
  let cur = [];
  for (let idx = 0; idx < arr.length; idx += 1) {
    const raw = arr[idx];
    if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) {
      if (cur.length > 0) {
        segments.push(cur);
        cur = [];
      }
      continue;
    }
    const x = count <= 1 ? plotW : (idx / (count - 1)) * plotW;
    const clamped = Math.min(niceMax, Math.max(0, raw));
    const y = padT + plotH - (clamped / niceMax) * plotH;
    cur.push({ x, y });
  }
  if (cur.length > 0) {
    segments.push(cur);
  }
  return segments;
}

function buildAreaChartPlot({
  values,
  secondaryValues = null,
  maxHint = 10,
  unit = "",
  strokeVar = "var(--accent)",
  fillHex = "#3b82f6",
  secondaryStrokeVar = "var(--warn)",
  ariaLabel = "Telemetry chart",
}) {
  const W = 560;
  const H = 132;
  const padT = 8;
  const padB = 8;
  const plotW = W;
  const plotH = H - padT - padB;

  const validPrim = values.filter((v) => typeof v === "number" && Number.isFinite(v) && v >= 0);
  const validSec = Array.isArray(secondaryValues)
    ? secondaryValues.filter((v) => typeof v === "number" && Number.isFinite(v) && v >= 0)
    : [];
  const allVals = [...validPrim, ...validSec];
  const peak = Math.max(maxHint, ...allVals, 1);
  const niceMax = peak <= 10 ? Math.ceil(peak) : Math.ceil(peak / 5) * 5;

  const plotWrap = el("div", "health-chart-plot");
  const yAxis = el("div", "health-y-axis");
  const fmtTick = (v) => (unit ? `${v}${unit}` : String(v));
  yAxis.appendChild(el("span", "health-y-tick", fmtTick(Math.round(niceMax))));
  yAxis.appendChild(el("span", "health-y-tick", fmtTick(Math.round(niceMax / 2))));
  yAxis.appendChild(el("span", "health-y-tick", fmtTick(0)));
  plotWrap.appendChild(yAxis);

  const canvasBox = el("div", "health-chart-canvas-box");
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "health-chart-svg",
    role: "img",
    "aria-label": ariaLabel,
    preserveAspectRatio: "none",
  });

  // Crisp area gradient
  const gradId = `slider-chart-grad-${++chartGradSeq}`;
  const defs = svgEl("defs");
  const grad = svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
  grad.appendChild(svgEl("stop", { offset: "0%", "stop-color": fillHex, "stop-opacity": "0.32" }));
  grad.appendChild(svgEl("stop", { offset: "100%", "stop-color": fillHex, "stop-opacity": "0.02" }));
  defs.appendChild(grad);
  svg.appendChild(defs);

  // Horizontal gridlines (0%, 50%, 100%)
  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(
      svgEl("line", {
        x1: 0,
        y1: y.toFixed(1),
        x2: W,
        y2: y.toFixed(1),
        class: "health-grid-line",
        "vector-effect": "non-scaling-stroke",
      })
    );
  }

  const count = values.length;
  const primSegments = count > 0 ? splitSegments(values, count, plotW, plotH, padT, niceMax) : [];
  if (primSegments.length === 0) {
    canvasBox.appendChild(svg);
    canvasBox.appendChild(el("div", "health-chart-empty-overlay", "Waiting for live samples…"));
    plotWrap.appendChild(canvasBox);
    return plotWrap;
  }

  const baseY = (padT + plotH).toFixed(1);
  for (const pts of primSegments) {
    const lineD = buildSmoothPath(pts);
    if (pts.length >= 2) {
      svg.appendChild(
        svgEl("path", {
          d: `${lineD} L ${pts[pts.length - 1].x.toFixed(1)} ${baseY} L ${pts[0].x.toFixed(1)} ${baseY} Z`,
          fill: `url(#${gradId})`,
          class: "health-chart-area-path",
        })
      );
    }
    svg.appendChild(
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
  }

  if (Array.isArray(secondaryValues) && secondaryValues.length > 0) {
    const secSegments = splitSegments(secondaryValues, count, plotW, plotH, padT, niceMax);
    for (const secPts of secSegments) {
      svg.appendChild(
        svgEl("path", {
          d: buildSmoothPath(secPts),
          fill: "none",
          stroke: secondaryStrokeVar,
          "stroke-width": "1.7",
          "stroke-dasharray": "6 4",
          "stroke-linecap": "round",
          "vector-effect": "non-scaling-stroke",
        })
      );
    }
  }

  canvasBox.appendChild(svg);
  // Crisp non-distorted CSS dot for latest primary sample
  const lastSeg = primSegments[primSegments.length - 1];
  const lastPt = lastSeg[lastSeg.length - 1];
  const dot = el("span", "health-chart-last-dot");
  dot.style.left = `${(lastPt.x / W) * 100}%`;
  dot.style.top = `${(lastPt.y / H) * 100}%`;
  dot.style.background = strokeVar;
  canvasBox.appendChild(dot);

  plotWrap.appendChild(canvasBox);
  return plotWrap;
}

function buildLegendRow(items) {
  if (!Array.isArray(items) || items.length === 0) return null;
  const row = el("div", "health-chart-legend");
  for (const item of items) {
    const entry = el("span", "health-legend-item");
    const swatch = el("span", `health-legend-swatch${item.dashed ? " is-dashed" : ""}`);
    swatch.style.borderColor = item.color;
    entry.appendChild(swatch);
    entry.appendChild(el("span", "health-legend-label", item.label));
    row.appendChild(entry);
  }
  return row;
}

function buildChartCard({ title, readout, subtext, plotEl, legend = [] }) {
  const card = el("div", "health-chart-card");
  const head = el("div", "health-chart-head");
  head.appendChild(el("span", "health-chart-title", title));
  head.appendChild(el("span", "health-chart-readout", readout));
  card.appendChild(head);
  card.appendChild(plotEl);
  const foot = el("div", "health-chart-foot");
  const leg = buildLegendRow(legend);
  if (leg) foot.appendChild(leg);
  if (subtext) foot.appendChild(el("div", "health-chart-sub", subtext));
  card.appendChild(foot);
  return card;
}

function buildHistogramCard(buckets, encode) {
  const card = el("div", "health-chart-card");
  const head = el("div", "health-chart-head");
  head.appendChild(el("span", "health-chart-title", "Encode Latency Distribution"));
  const p95 = encode && encode.p95 !== null && encode.p95 !== undefined ? `${encode.p95}ms p95` : "—";
  head.appendChild(el("span", "health-chart-readout", p95));
  card.appendChild(head);

  const specs = [
    ["lt_5ms", "<5ms"],
    ["5_15ms", "5–15ms"],
    ["15_30ms", "15–30ms"],
    ["30_60ms", "30–60ms"],
    ["gt_60ms", ">60ms"],
  ];
  const counts = specs.map(([k]) => Number((buckets && buckets[k]) || 0));
  const maxVal = Math.max(1, ...counts);
  const bars = el("div", "health-hist-bars");
  specs.forEach(([, label], idx) => {
    const cnt = counts[idx];
    const col = el("div", "health-hist-col");
    const track = el("div", "health-hist-track");
    const fill = el("div", "health-hist-fill");
    const pct = cnt > 0 ? Math.max(8, Math.round((cnt / maxVal) * 100)) : 2;
    fill.style.height = `${pct}%`;
    if (idx >= 3 && cnt > 0) fill.classList.add("is-warn");
    if (idx === 4 && cnt > 0) fill.classList.add("is-danger");
    track.appendChild(fill);
    col.appendChild(track);
    col.appendChild(el("span", "health-hist-cnt", String(cnt)));
    col.appendChild(el("span", "health-hist-lbl", label));
    bars.appendChild(col);
  });
  card.appendChild(bars);
  const kf = Number((encode && encode.keyframes) || 0);
  const dl = Number((encode && encode.deltas) || 0);
  const sk = Number((encode && encode.skipped_identical) || 0);
  card.appendChild(
    el("div", "health-chart-sub", `Keyframes: ${kf} · Deltas: ${dl} · Skipped identical: ${sk}`)
  );
  return card;
}

export function renderAdminHealthCharts(container, telemetry) {
  if (!container) return;
  if (!telemetry || typeof telemetry !== "object") {
    container.replaceChildren(el("div", "device-meta", "Telemetry unavailable."));
    return;
  }

  const history = Array.isArray(telemetry.history) ? telemetry.history : [];
  const rtt = telemetry.rtt_ms || {};
  const enc = telemetry.encode_ms || {};

  const fpsSeries = history.map((h) => Number(h.fps || 0));
  const rttSeries = history.map((h) => (typeof h.rtt_ms === "number" ? h.rtt_ms : null));
  const jitterSeries = history.map((h) =>
    typeof h.rtt_ms === "number" ? Number(h.jitter_ms || 0) : null
  );
  const encSeries = history.map((h) => Number(h.encode_ms || 0));
  const kbpsSeries = history.map((h) => Number(h.kbps || 0));

  const grid = el("div", "health-charts-grid");

  // 1. Preview FPS
  const curFps = typeof enc.fps === "number" ? `${enc.fps.toFixed(1)} FPS` : "0.0 FPS";
  const curKbps = typeof enc.kbps === "number" ? `${enc.kbps.toFixed(1)} KB/s` : "0 KB/s";
  grid.appendChild(
    buildChartCard({
      title: "Preview Stream FPS",
      readout: curFps,
      subtext: `Throughput: ${curKbps} · Avg packet: ${enc.avg_kb ?? 0} KB`,
      legend: [{ color: "var(--ok)", label: "Frames / sec (FPS)", dashed: false }],
      plotEl: buildAreaChartPlot({
        values: fpsSeries,
        maxHint: 24,
        strokeVar: "var(--ok)",
        fillHex: "#22c55e",
        ariaLabel: "Preview frames per second history",
      }),
    })
  );

  // 2. Network Ping / RTT & Jitter
  const rttLast = rtt.last !== null && rtt.last !== undefined ? `${rtt.last} ms` : "—";
  const rttSub = `p50: ${rtt.p50 ?? "—"}ms · p95: ${rtt.p95 ?? "—"}ms · Jitter: ${rtt.jitter ?? 0}ms`;
  grid.appendChild(
    buildChartCard({
      title: "Network Ping / RTT & Jitter",
      readout: rttLast,
      subtext: rttSub,
      legend: [
        { color: "var(--accent)", label: "RTT (ms)", dashed: false },
        { color: "var(--warn)", label: "Jitter (ms)", dashed: true },
      ],
      plotEl: buildAreaChartPlot({
        values: rttSeries,
        secondaryValues: jitterSeries,
        maxHint: 25,
        unit: "ms",
        strokeVar: "var(--accent)",
        fillHex: "#3b82f6",
        secondaryStrokeVar: "var(--warn)",
        ariaLabel: "Network RTT and jitter milliseconds history",
      }),
    })
  );

  // 3. Encode Latency & Throughput
  const encLast = enc.last !== null && enc.last !== undefined ? `${enc.last} ms` : "—";
  grid.appendChild(
    buildChartCard({
      title: "Frame Encode Latency & Throughput",
      readout: encLast,
      subtext: `Avg: ${enc.avg ?? "—"}ms · p50: ${enc.p50 ?? "—"}ms · BW: ${curKbps}`,
      legend: [
        { color: "var(--accent-text)", label: "Encode (ms)", dashed: false },
        { color: "var(--ok)", label: "Throughput (KB/s ÷ 4)", dashed: true },
      ],
      plotEl: buildAreaChartPlot({
        values: encSeries,
        secondaryValues: kbpsSeries.map((k) => Math.min(60, k / 4)),
        maxHint: 20,
        unit: "ms",
        strokeVar: "var(--accent-text)",
        fillHex: "#93c5fd",
        secondaryStrokeVar: "var(--ok)",
        ariaLabel: "Frame encode duration milliseconds history",
      }),
    })
  );

  // 4. Encode Latency Histogram
  grid.appendChild(buildHistogramCard(enc.buckets || {}, enc));

  // Summary strip: queue, loss, transports, per-client RTT
  const summary = el("div", "health-metrics-strip");
  const pillItems = [
    `Frames: ${telemetry.frames_sent ?? 0}`,
    `Dropped: ${telemetry.dropped_frames ?? 0} (${telemetry.packet_loss_pct ?? 0}%)`,
    `WS Queue: ${telemetry.queue_depth ?? 0} (peak ${telemetry.max_queue_depth ?? 0})`,
    `WS: ${telemetry.ws_connections ?? 0} · SSE: ${telemetry.sse_connections ?? 0}`,
    `Fallbacks: ${telemetry.ws_fallbacks ?? 0}`,
  ];
  pillItems.forEach((txt) => {
    summary.appendChild(el("span", "health-metric-chip", txt));
  });

  const perClient = telemetry.per_client_rtt || {};
  const clientEntries = Object.entries(perClient);
  const frag = document.createDocumentFragment();
  frag.appendChild(grid);
  frag.appendChild(summary);

  if (clientEntries.length > 0) {
    const clientStrip = el("div", "health-clients-rtt");
    clientEntries.slice(0, 6).forEach(([ip, st]) => {
      const chip = el(
        "span",
        "health-client-chip",
        `${ip} · ${st.last_ms}ms (avg ${st.avg_ms}ms, ±${st.jitter_ms}ms, ${(st.transport || "ws").toUpperCase()})`
      );
      clientStrip.appendChild(chip);
    });
    frag.appendChild(clientStrip);
  }

  const firstPaint = !container.dataset || container.dataset.chartsMounted !== "1";
  if (container.dataset) {
    container.dataset.chartsMounted = "1";
  }
  container.classList.toggle("is-charts-entering", firstPaint);
  container.replaceChildren(frag);
}
