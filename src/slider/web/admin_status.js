// Status cards, overview telemetry, and mode/join-policy controls for Admin Console

import { el } from "./dom_utils.js";
import { t } from "./i18n.js";

function makeAdminSection(titleText, childNode, headerAction = null) {
  return el(
    "div",
    { className: "admin-section" },
    el(
      "div",
      { className: "admin-section-header" },
      el("div", { className: "admin-section-title", text: titleText }),
      headerAction
    ),
    childNode
  );
}

export function formatDurationHuman(rawSeconds) {
  const sec = Math.max(0, Math.floor(Number(rawSeconds) || 0));
  const days = Math.floor(sec / 86400);
  const hours = Math.floor((sec % 86400) / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  const rem = sec % 60;
  if (days > 0) {
    return `${days}d ${hours}h`;
  }
  if (hours > 0) {
    return `${hours}h ${String(mins).padStart(2, "0")}m`;
  }
  if (mins > 0) {
    return `${mins}m ${String(rem).padStart(2, "0")}s`;
  }
  return `${rem}s`;
}

function formatJumpModeLabel(mode) {
  if (mode === "digits_enter") {
    return "Jump to # (Slides)";
  }
  if (mode === "relative_steps") {
    return "Step Arrows (PDF)";
  }
  return formatKvValue(mode);
}

function formatKvValue(val) {
  return val === null || val === undefined || val === "" ? "—" : String(val);
}

function makeKvGrid(pairs) {
  const grid = el("div", { className: "admin-kv-grid" });
  for (const entry of pairs) {
    const [key, val, customTitle] = entry;
    const textVal = formatKvValue(val);
    const titleVal = customTitle !== undefined && customTitle !== null ? String(customTitle) : textVal;
    grid.appendChild(
      el(
        "div",
        { className: key === "Title" || key === "Deck" || key === "TLS SHA-256" ? "admin-kv admin-kv-wide" : "admin-kv" },
        el("div", { className: "admin-k", text: key }),
        el("div", { className: "admin-v", text: textVal, title: titleVal })
      )
    );
  }
  return grid;
}

export function updateStatusCardsInPlace(containerEl, sections, lastLayoutKey) {
  const layoutKey = sections
    .map((s) => `${s.key}:${s.actionKeys || ""}:${s.pairs.map(([k]) => k).join("|")}`)
    .join("::");
  if (layoutKey === lastLayoutKey && containerEl.children.length === sections.length) {
    sections.forEach((secSpec, idx) => {
      const secEl = containerEl.children[idx];
      const valEls = secEl.querySelectorAll(".admin-v");
      secSpec.pairs.forEach(([_k, v, customTitle], pIdx) => {
        if (valEls[pIdx]) {
          const nextText = formatKvValue(v);
          const nextTitle =
            customTitle !== undefined && customTitle !== null ? String(customTitle) : nextText;
          if (valEls[pIdx].textContent !== nextText) {
            valEls[pIdx].textContent = nextText;
          }
          if (valEls[pIdx].title !== nextTitle) {
            valEls[pIdx].title = nextTitle;
          }
        }
      });
      if (secSpec.syncActions) {
        secSpec.syncActions(secEl);
      }
    });
    return layoutKey;
  }

  const frag = document.createDocumentFragment();
  sections.forEach((secSpec) => {
    frag.appendChild(
      makeAdminSection(
        secSpec.title,
        makeKvGrid(secSpec.pairs),
        secSpec.buildActions ? secSpec.buildActions() : null
      )
    );
  });
  containerEl.replaceChildren(frag);
  return layoutKey;
}

export function buildStatusSections(data, { clientsMuted }) {
  const health = data.host_health || {};
  const overviewPairs = [
    [t("kv_backend", "Backend"), data.backend],
    [t("kv_platform", "Platform"), data.platform],
    ...(data.commit ? [["Commit", data.commit]] : []),
    ["Admin Mode", data.admin_mode === "password" ? "Password" : "First Join"],
    [t("kv_uptime", "Uptime"), formatDurationHuman(data.uptime_s ?? 0), `${data.uptime_s ?? 0}s`],
    ...(typeof health.cpu_pct === "number" ? [["Host CPU", `${health.cpu_pct.toFixed(1)}%`]] : []),
    ...(typeof health.ram_pct === "number"
      ? [
          [
            "Host RAM",
            typeof health.ram_used_gb === "number" && typeof health.ram_total_gb === "number"
              ? `${health.ram_used_gb.toFixed(1)} / ${health.ram_total_gb.toFixed(1)} GB (${health.ram_pct.toFixed(0)}%)`
              : `${health.ram_pct.toFixed(0)}%`,
          ],
        ]
      : []),
    ...(data.tls_sha256 ? [["TLS SHA-256", data.tls_sha256]] : []),
    [
      t("kv_audience_input", "Audience Input"),
      clientsMuted ? t("filter_muted", "Muted") : t("active", "Active"),
    ],
    ["WS / SSE", `${data.ws_clients ?? 0} WS • ${data.sse_subscribers ?? 0} SSE`],
    ...(data.telemetry &&
    data.telemetry.rtt_ms &&
    data.telemetry.rtt_ms.p50 !== null &&
    data.telemetry.rtt_ms.p50 !== undefined
      ? [
          [
            "LAN RTT (p50/p95)",
            `${data.telemetry.rtt_ms.p50}ms / ${data.telemetry.rtt_ms.p95 ?? "—"}ms${data.telemetry.rtt_ms.jitter ? ` (±${data.telemetry.rtt_ms.jitter}ms)` : ""}`,
          ],
        ]
      : []),
    ...(data.telemetry &&
    data.telemetry.encode_ms &&
    data.telemetry.encode_ms.p50 !== null &&
    data.telemetry.encode_ms.p50 !== undefined
      ? [
          [
            "Encode (p50/p95)",
            `${data.telemetry.encode_ms.p50}ms / ${data.telemetry.encode_ms.p95 ?? "—"}ms (${data.telemetry.encode_ms.avg_kb ?? 0} KB)`,
          ],
          ...(typeof data.telemetry.encode_ms.fps === "number" && data.mode === "remote"
            ? [["Preview FPS", `${data.telemetry.encode_ms.fps.toFixed(1)} fps`]]
            : []),
        ]
      : []),
    ...(data.mdns
      ? [
          [
            "mDNS",
            data.mdns.active
              ? `${data.mdns.hostname}${data.mdns.conflict_count ? ` (renamed ×${data.mdns.conflict_count})` : ""}`
              : "Off",
          ],
        ]
      : []),
    ...(data.stage_handoff && (data.stage_handoff.active_name || data.stage_handoff.next_name)
      ? [
          [
            "Stage",
            `${data.stage_handoff.active_name || "Any presenter"}${data.stage_handoff.next_name ? ` → Next: ${data.stage_handoff.next_name}` : ""}`,
          ],
        ]
      : []),
    ...(data.security && data.security.token_rotation && data.security.token_rotation.grace_active
      ? [["Token Grace", `${data.security.token_rotation.grace_remaining_s}s left`]]
      : []),
    ...(data.retention &&
    (data.retention.ephemeral || data.retention.retention_minutes > 0 || data.retention.purge_on_exit)
      ? [
          [
            "Retention",
            data.retention.ephemeral
              ? "Zero-Trace (Ephemeral)"
              : data.retention.retention_minutes > 0
                ? `Auto-purge ${data.retention.retention_minutes}m`
                : "Purge on exit",
          ],
        ]
      : []),
    [t("kv_muted_banned", "Muted / Banned"), `${data.muted_count ?? 0} / ${data.banned_count ?? 0}`],
    [t("kv_log_lines", "Log Lines"), data.log_count ?? 0],
  ];

  const win = data.window || {};
  const pres = data.presentation || null;
  if (win.app_id) {
    overviewPairs.push(["Active App", win.app_id]);
  }
  if (win.title) {
    overviewPairs.push(["Title", win.title]);
  }
  if (pres) {
    const slideText = pres.total_slides
      ? `${pres.current_slide} / ${pres.total_slides}`
      : `${pres.current_slide}`;
    const phaseLabel =
      pres.presentation_phase === "presenting"
        ? "Presenting"
        : pres.presentation_phase === "deck_open"
          ? "Deck Open"
          : "Idle";
    overviewPairs.push(
      ["Slide", slideText],
      ["Slideshow", phaseLabel],
      ["Jump Mode", formatJumpModeLabel(pres.jump_mode)],
      ["Deck", pres.deck || "Auto / None"]
    );
  }
  if (data.overlay) {
    const ovText = data.overlay.failed
      ? `Unavailable (${data.overlay.backend || "fallback"})`
      : data.overlay.active
        ? data.overlay.backend
        : data.overlay.enabled
          ? "Ready"
          : "Disabled";
    overviewPairs.push(["Screen Overlay", ovText]);
  }
  if (data.rehearsal && data.rehearsal.enabled) {
    const elapsedRaw = data.rehearsal.elapsed_s ?? 0;
    overviewPairs.push([
      "Rehearsal",
      `${formatDurationHuman(elapsedRaw)} (${data.rehearsal.pace_status || "idle"})`,
      `${elapsedRaw}s`,
    ]);
  }
  if (data.qa && data.qa.enabled) {
    overviewPairs.push(["Live Q&A", `${data.qa.open_count ?? 0} open / ${data.qa.total ?? 0} total`]);
  }

  return [
    {
      key: "overview",
      title: t("server_overview", "Server Overview"),
      actionKeys: "",
      pairs: overviewPairs,
    },
  ];
}

export function syncModeSwitchUi(containerEl, availableModes, currentMode) {
  if (!containerEl) {
    return;
  }
  const allowed = Array.isArray(availableModes) ? new Set(availableModes) : null;
  containerEl.querySelectorAll("[data-mode]").forEach((btn) => {
    const val = btn.getAttribute("data-mode");
    if (allowed && val) {
      btn.hidden = !allowed.has(val);
    }
    const active = val === currentMode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
}

export function syncJoinPolicyUi(containerEl, currentJoinPolicy) {
  if (!containerEl) {
    return;
  }
  containerEl.querySelectorAll("[data-join-policy]").forEach((btn) => {
    const val = btn.getAttribute("data-join-policy");
    const active = val === currentJoinPolicy;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
}
