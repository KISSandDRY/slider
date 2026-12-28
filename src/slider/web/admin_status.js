// Status cards, grouped overview telemetry, and mode/join-policy controls for Admin Console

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
    return t("jump_mode_digits", "Jump to # (Slides)");
  }
  if (mode === "relative_steps") {
    return t("jump_mode_arrows", "Step Arrows (PDF)");
  }
  return formatKvValue(mode);
}

function formatKvValue(val) {
  return val === null || val === undefined || val === "" ? "—" : String(val);
}

function makeKvGrid(pairs) {
  const grid = el("div", { className: "admin-kv-grid" });
  for (const entry of pairs) {
    const [key, val, customTitle, isWide] = entry;
    const textVal = formatKvValue(val);
    const titleVal = customTitle !== undefined && customTitle !== null ? String(customTitle) : textVal;
    const wide =
      Boolean(isWide) || key === t("kv_title", "Title") || key === t("kv_deck", "Deck");
    grid.appendChild(
      el(
        "div",
        { className: wide ? "admin-kv admin-kv-wide" : "admin-kv" },
        el("div", { className: "admin-k", text: key }),
        el("div", { className: "admin-v", text: textVal, title: titleVal })
      )
    );
  }
  return grid;
}

function makeGroupedBody(groups) {
  const wrap = el("div", { className: "admin-overview-groups" });
  for (const grp of groups) {
    if (!grp.pairs || grp.pairs.length === 0) continue;
    wrap.appendChild(
      el(
        "div",
        { className: "admin-overview-group" },
        el("div", { className: "admin-subblock-title", text: grp.title }),
        makeKvGrid(grp.pairs)
      )
    );
  }
  return wrap;
}

export function updateStatusCardsInPlace(containerEl, sections, lastLayoutKey) {
  const layoutKey = sections
    .map((s) => {
      const grpSig = Array.isArray(s.groups)
        ? s.groups.map((g) => `${g.key}:${g.title}:${g.pairs.map(([k]) => k).join("|")}`).join(";")
        : s.pairs.map(([k]) => k).join("|");
      return `${s.key}:${s.title}:${s.actionKeys || ""}:${grpSig}`;
    })
    .join("::");
  if (layoutKey === lastLayoutKey && containerEl.children.length === sections.length) {
    sections.forEach((secSpec, idx) => {
      const secEl = containerEl.children[idx];
      const valEls = secEl.querySelectorAll(".admin-v");
      const allPairs = Array.isArray(secSpec.groups)
        ? secSpec.groups.flatMap((g) => g.pairs)
        : secSpec.pairs;
      allPairs.forEach(([_k, v, customTitle], pIdx) => {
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
    const body =
      Array.isArray(secSpec.groups) && secSpec.groups.length > 0
        ? makeGroupedBody(secSpec.groups)
        : makeKvGrid(secSpec.pairs);
    frag.appendChild(
      makeAdminSection(secSpec.title, body, secSpec.buildActions ? secSpec.buildActions() : null)
    );
  });
  containerEl.replaceChildren(frag);
  return layoutKey;
}

export function buildStatusSections(data, { clientsMuted }) {
  const health = data.host_health || {};
  const win = data.window || {};
  const pres = data.presentation || null;

  // Sub-block 1: Live Session & Stage (dynamic presentation/window activity only)
  const sessionPairs = [
    [t("kv_uptime", "Uptime"), formatDurationHuman(data.uptime_s ?? 0), `${data.uptime_s ?? 0}s`],
  ];
  if (win.app_id) {
    sessionPairs.push([t("kv_active_app", "Active App"), win.app_id]);
  }
  if (pres) {
    const slideText = pres.total_slides
      ? `${pres.current_slide} / ${pres.total_slides}`
      : `${pres.current_slide}`;
    const phaseLabel =
      pres.presentation_phase === "presenting"
        ? t("phase_presenting", "Presenting")
        : pres.presentation_phase === "deck_open"
          ? t("phase_deck_open", "Deck Open")
          : t("phase_idle", "Idle");
    sessionPairs.push(
      [t("kv_slide", "Slide"), slideText],
      [t("kv_slideshow", "Slideshow"), phaseLabel],
      [t("kv_jump_mode", "Jump Mode"), formatJumpModeLabel(pres.jump_mode)],
      [t("kv_deck", "Deck"), pres.deck || t("auto_none", "Auto / None"), null, true]
    );
  }
  if (win.title) {
    sessionPairs.push([t("kv_title", "Title"), win.title, null, true]);
  }
  if (data.stage_handoff && (data.stage_handoff.active_name || data.stage_handoff.next_name)) {
    sessionPairs.push([
      t("kv_stage", "Stage"),
      `${data.stage_handoff.active_name || t("any_presenter", "Any presenter")}${data.stage_handoff.next_name ? ` → ${t("next_short", "Next")}: ${data.stage_handoff.next_name}` : ""}`,
      null,
      true,
    ]);
  }
  if (data.rehearsal && data.rehearsal.enabled) {
    const elapsedRaw = data.rehearsal.elapsed_s ?? 0;
    sessionPairs.push([
      t("rehearsal_label", "Rehearsal"),
      `${formatDurationHuman(elapsedRaw)} (${data.rehearsal.pace_status || "idle"})`,
      `${elapsedRaw}s`,
    ]);
  }
  if (data.qa && data.qa.enabled) {
    sessionPairs.push([
      t("live_qa", "Live Q&A"),
      `${data.qa.open_count ?? 0} / ${data.qa.total ?? 0}`,
    ]);
  }
  if (data.overlay) {
    const ovText = data.overlay.failed
      ? `${t("unavailable", "Unavailable")} (${data.overlay.backend || "fallback"})`
      : data.overlay.active
        ? data.overlay.backend
        : data.overlay.enabled
          ? t("ready", "Ready")
          : t("disabled", "Disabled");
    sessionPairs.push([t("kv_screen_overlay", "Screen Overlay"), ovText]);
  }

  // Sub-block 2: Host & Network (live performance & transport counters)
  const networkPairs = [];
  if (typeof health.cpu_pct === "number") {
    networkPairs.push([t("kv_host_cpu", "Host CPU"), `${health.cpu_pct.toFixed(1)}%`]);
  }
  if (typeof health.ram_pct === "number") {
    networkPairs.push([
      t("kv_host_ram", "Host RAM"),
      typeof health.ram_used_gb === "number" && typeof health.ram_total_gb === "number"
        ? `${health.ram_used_gb.toFixed(1)} / ${health.ram_total_gb.toFixed(1)} GB (${health.ram_pct.toFixed(0)}%)`
        : `${health.ram_pct.toFixed(0)}%`,
    ]);
  }
  networkPairs.push([
    t("kv_ws_sse", "WS / SSE"),
    `${data.ws_clients ?? 0} WS • ${data.sse_subscribers ?? 0} SSE`,
  ]);
  if (
    data.telemetry &&
    data.telemetry.rtt_ms &&
    data.telemetry.rtt_ms.p50 !== null &&
    data.telemetry.rtt_ms.p50 !== undefined
  ) {
    networkPairs.push([
      t("kv_lan_rtt", "LAN RTT (p50/p95)"),
      `${data.telemetry.rtt_ms.p50}ms / ${data.telemetry.rtt_ms.p95 ?? "—"}ms${data.telemetry.rtt_ms.jitter ? ` (±${data.telemetry.rtt_ms.jitter}ms)` : ""}`,
    ]);
  }
  if (
    data.telemetry &&
    data.telemetry.encode_ms &&
    data.telemetry.encode_ms.p50 !== null &&
    data.telemetry.encode_ms.p50 !== undefined
  ) {
    networkPairs.push([
      t("kv_encode", "Encode (p50/p95)"),
      `${data.telemetry.encode_ms.p50}ms / ${data.telemetry.encode_ms.p95 ?? "—"}ms (${data.telemetry.encode_ms.avg_kb ?? 0} KB)`,
    ]);
    if (typeof data.telemetry.encode_ms.fps === "number" && data.mode === "remote") {
      networkPairs.push([
        t("kv_preview_fps", "Preview FPS"),
        `${data.telemetry.encode_ms.fps.toFixed(1)} fps`,
      ]);
    }
  }

  // Sub-block 3: Room & Moderation (live audience / security state)
  const roomPairs = [
    [
      t("kv_audience_input", "Audience Input"),
      clientsMuted ? t("filter_muted", "Muted") : t("active", "Active"),
    ],
    [t("kv_muted_banned", "Muted / Banned"), `${data.muted_count ?? 0} / ${data.banned_count ?? 0}`],
    [t("kv_log_lines", "Log Lines"), data.log_count ?? 0],
  ];
  if (data.security && data.security.token_rotation && data.security.token_rotation.grace_active) {
    roomPairs.push([
      t("kv_token_grace", "Token Grace"),
      `${data.security.token_rotation.grace_remaining_s}s`,
    ]);
  }
  if (
    data.retention &&
    (data.retention.ephemeral || data.retention.zero_trace || data.retention.purge_on_exit)
  ) {
    roomPairs.push([
      t("kv_retention", "Retention"),
      data.retention.ephemeral || data.retention.zero_trace
        ? t("retention_zero_trace", "Zero-Trace")
        : t("retention_purge_exit", "Purge on exit"),
    ]);
  }

  const groups = [
    { key: "session", title: t("overview_group_session", "Live Session & Stage"), pairs: sessionPairs },
    { key: "network", title: t("overview_group_network", "Host & Network"), pairs: networkPairs },
    { key: "room", title: t("overview_group_room", "Room & Moderation"), pairs: roomPairs },
  ].filter((g) => g.pairs.length > 0);

  return [
    {
      key: "overview",
      title: t("server_overview", "Server Overview"),
      actionKeys: "",
      groups,
      pairs: groups.flatMap((g) => g.pairs),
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
