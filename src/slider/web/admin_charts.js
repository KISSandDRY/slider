// Live SVG System Health & Telemetry charts for the Admin Console (XSS-safe DOM/SVG)

const SVG_NS = "http://www.w3.org/2000/svg";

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
  let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  for (let i = 1; i < points.length; i += 1) {
    const prev = points[i - 1];
    const cur = points[i];
    const midX = ((prev.x + cur.x) / 2).toFixed(1);
    d += ` Q ${prev.x.toFixed(1)} ${prev.y.toFixed(1)} ${midX} ${((prev.y + cur.y) / 2).toFixed(1)}`;
  }
  const last = points[points.length - 1];
  d += ` L ${last.x.toFixed(1)} ${last.y.toFixed(1)}`;
  return d;
}

function buildAreaChartSvg({
  values,
  secondaryValues = null,
  maxHint = 10,
  unit = "",
  strokeVar = "var(--accent)",
  fillColor = "rgba(59, 130, 246, 0.22)",
  secondaryStrokeVar = "var(--warn)",
  ariaLabel = "Telemetry chart",
}) {
  const W = 280;
  const H = 86;
  const padL = 28;
  const padR = 8;
  const padT = 8;
  const padB = 14;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const clean = values.map((v) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : 0));
  const secClean = Array.isArray(secondaryValues)
    ? secondaryValues.map((v) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : 0))
    : null;
  const allVals = secClean ? [...clean, ...secClean] : clean;
  const peak = Math.max(maxHint, ...allVals, 1);
  const niceMax = peak <= 10 ? Math.ceil(peak) : Math.ceil(peak / 5) * 5;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "health-chart-svg",
    role: "img",
    "aria-label": ariaLabel,
    preserveAspectRatio: "none",
  });

  // Horizontal gridlines (0%, 50%, 100%)
  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(
      svgEl("line", {
        x1: padL,
        y1: y.toFixed(1),
        x2: W - padR,
        y2: y.toFixed(1),
        class: "health-grid-line",
      })
    );
    const lblVal = Math.round(niceMax * frac);
    const lbl = svgEl("text", {
      x: padL - 4,
      y: (y + 3).toFixed(1),
      class: "health-axis-label",
      "text-anchor": "end",
    });
    lbl.textContent = `${lblVal}${frac === 1 && unit ? "" : ""}`;
    svg.appendChild(lbl);
  }

  const count = clean.length;
  if (count === 0) {
    const emptyText = svgEl("text", {
      x: (padL + plotW / 2).toFixed(1),
      y: (padT + plotH / 2 + 3).toFixed(1),
      class: "health-axis-label",
      "text-anchor": "middle",
    });
    emptyText.textContent = "Collecting samples…";
    svg.appendChild(emptyText);
    return svg;
  }

  const mapPoints = (arr) =>
    arr.map((v, idx) => {
      const x = count === 1 ? padL + plotW : padL + (idx / (count - 1)) * plotW;
      const clamped = Math.min(niceMax, Math.max(0, v));
      const y = padT + plotH - (clamped / niceMax) * plotH;
      return { x, y };
    });

  const pts = mapPoints(clean);
  const lineD = buildSmoothPath(pts);
  const baseY = (padT + plotH).toFixed(1);
  const firstX = pts[0].x.toFixed(1);
  const lastX = pts[pts.length - 1].x.toFixed(1);

  if (pts.length >= 2) {
    svg.appendChild(
      svgEl("path", {
        d: `${lineD} L ${lastX} ${baseY} L ${firstX} ${baseY} Z`,
        fill: fillColor,
      })
    );
  }
  svg.appendChild(
    svgEl("path", {
      d: lineD,
      fill: "none",
      stroke: strokeVar,
      "stroke-width": "2.1",
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    })
  );

  if (secClean && secClean.length > 0) {
    const secPts = mapPoints(secClean);
    svg.appendChild(
      svgEl("path", {
        d: buildSmoothPath(secPts),
        fill: "none",
        stroke: secondaryStrokeVar,
        "stroke-width": "1.5",
        "stroke-dasharray": "4 3",
        "stroke-linecap": "round",
      })
    );
  }

  // Highlight latest sample point
  const lastPt = pts[pts.length - 1];
  svg.appendChild(
    svgEl("circle", {
      cx: lastPt.x.toFixed(1),
      cy: lastPt.y.toFixed(1),
      r: "3.2",
      fill: strokeVar,
    })
  );

  return svg;
}

function buildChartCard({ title, readout, subtext, svg }) {
  const card = el("div", "health-chart-card");
  const head = el("div", "health-chart-head");
  head.appendChild(el("span", "health-chart-title", title));
  head.appendChild(el("span", "health-chart-readout", readout));
  card.appendChild(head);
  card.appendChild(svg);
  if (subtext) {
    card.appendChild(el("div", "health-chart-sub", subtext));
  }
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
    ["5_15ms", "5-15"],
    ["15_30ms", "15-30"],
    ["30_60ms", "30-60"],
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
  card.appendChild(el("div", "health-chart-sub", `Keyframes: ${kf} · Deltas: ${dl} · Skipped: ${sk}`));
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
  const rttSeries = history.map((h) => (typeof h.rtt_ms === "number" ? h.rtt_ms : 0));
  const jitterSeries = history.map((h) => Number(h.jitter_ms || 0));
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
      svg: buildAreaChartSvg({
        values: fpsSeries,
        maxHint: 24,
        strokeVar: "var(--ok)",
        fillColor: "rgba(34, 197, 94, 0.2)",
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
      svg: buildAreaChartSvg({
        values: rttSeries,
        secondaryValues: jitterSeries,
        maxHint: 25,
        strokeVar: "var(--accent)",
        fillColor: "rgba(59, 130, 246, 0.22)",
        secondaryStrokeVar: "var(--warn)",
        ariaLabel: "Network RTT and jitter milliseconds history",
      }),
    })
  );

  // 3. Encode Latency & Throughput
  const encLast = enc.last !== null && enc.last !== undefined ? `${enc.last} ms` : "—";
  grid.appendChild(
    buildChartCard({
      title: "Frame Encode Latency",
      readout: encLast,
      subtext: `Avg: ${enc.avg ?? "—"}ms · p50: ${enc.p50 ?? "—"}ms · BW: ${curKbps}`,
      svg: buildAreaChartSvg({
        values: encSeries,
        secondaryValues: kbpsSeries.map((k) => Math.min(60, k / 4)),
        maxHint: 20,
        strokeVar: "var(--accent-text)",
        fillColor: "rgba(147, 197, 253, 0.18)",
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

  container.replaceChildren(frag);
}
