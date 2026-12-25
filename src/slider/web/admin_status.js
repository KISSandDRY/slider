// Status cards, overview telemetry, and mode/join-policy controls for Admin Console

import { el } from "./dom_utils.js";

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

export function buildStatusSections(
  data,
  {
    clientsMuted,
    currentJoinPolicy,
    trustStoreEnabled,
    trustedCount,
    onToggleMuteAll,
    onReleaseIpLock,
    onJumpToTrusted,
  }
) {
  const canReleaseIp = Boolean(data.lock_ip && data.authorized_ip);
  const overviewPairs = [
    ["Mode", data.mode],
    ["Backend", data.backend],
    ["Platform", data.platform],
    ...(data.commit ? [["Commit", data.commit]] : []),
    ["Admin Mode", data.admin_mode === "password" ? "Password" : "First Join"],
    ["Uptime", formatDurationHuman(data.uptime_s ?? 0), `${data.uptime_s ?? 0}s`],
    ...(data.tls_sha256 ? [["TLS SHA-256", data.tls_sha256]] : []),
    ["IP Lock", data.lock_ip ? data.authorized_ip || "Waiting" : "Disabled"],
    ["Audience Input", clientsMuted ? "Muted (view-only)" : "Active"],
    ["New Joiners Policy", currentJoinPolicy],
    ["Trusted MACs", trustStoreEnabled ? trustedCount : "Disabled"],
    ["WS Clients", data.ws_clients ?? 0],
    ["SSE Clients", data.sse_subscribers ?? 0],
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
    ...(data.security && data.security.pin
      ? [
          [
            "Join PIN",
            data.security.pin.enabled
              ? `${data.security.pin.pin} (${data.security.pin.verified_count || 0} verified)`
              : "Off",
          ],
        ]
      : []),
    ...(data.security && data.security.token_rotation && data.security.token_rotation.grace_active
      ? [["Token Grace", `${data.security.token_rotation.grace_remaining_s}s left`]]
      : []),
    ...(data.retention && (data.retention.ephemeral || data.retention.retention_minutes > 0 || data.retention.purge_on_exit)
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
    ["Muted / Banned", `${data.muted_count ?? 0} / ${data.banned_count ?? 0}`],
    ["Log Lines", data.log_count ?? 0],
  ];

  const sections = [
    {
      key: "overview",
      title: "Server Overview",
      actionKeys: `${canReleaseIp ? "rel" : ""}|${trustStoreEnabled ? "trust" : ""}`,
      pairs: overviewPairs,
      buildActions() {
        const overviewActions = document.createElement("div");
        overviewActions.className = "admin-toolbar-actions";

        const muteAllOverviewBtn = document.createElement("button");
        muteAllOverviewBtn.type = "button";
        muteAllOverviewBtn.dataset.ovAction = "mute";
        muteAllOverviewBtn.className = `mini-btn client-action-btn${clientsMuted ? " primary" : " warn"}`;
        muteAllOverviewBtn.textContent = clientsMuted ? "Unmute All" : "Mute All";
        muteAllOverviewBtn.setAttribute("aria-pressed", String(Boolean(clientsMuted)));
        muteAllOverviewBtn.addEventListener("click", () => onToggleMuteAll(muteAllOverviewBtn));
        overviewActions.appendChild(muteAllOverviewBtn);

        if (canReleaseIp) {
          const releaseLockBtn = document.createElement("button");
          releaseLockBtn.type = "button";
          releaseLockBtn.dataset.ovAction = "release-ip";
          releaseLockBtn.className = "mini-btn client-action-btn warn";
          releaseLockBtn.textContent = "Release IP lock";
          releaseLockBtn.addEventListener("click", onReleaseIpLock);
          overviewActions.appendChild(releaseLockBtn);
        }

        if (trustStoreEnabled) {
          const trustedJumpBtn = document.createElement("button");
          trustedJumpBtn.type = "button";
          trustedJumpBtn.dataset.ovAction = "trusted";
          trustedJumpBtn.className = "mini-btn client-action-btn trust";
          trustedJumpBtn.textContent = `Trusted (${trustedCount})`;
          trustedJumpBtn.addEventListener("click", onJumpToTrusted);
          overviewActions.appendChild(trustedJumpBtn);
        }
        return overviewActions;
      },
      syncActions(secEl) {
        const muteBtn = secEl.querySelector('[data-ov-action="mute"]');
        if (muteBtn) {
          muteBtn.className = `mini-btn client-action-btn${clientsMuted ? " primary" : " warn"}`;
          muteBtn.textContent = clientsMuted ? "Unmute All" : "Mute All";
          muteBtn.setAttribute("aria-pressed", String(Boolean(clientsMuted)));
        }
        const trustedBtn = secEl.querySelector('[data-ov-action="trusted"]');
        if (trustedBtn) {
          trustedBtn.textContent = `Trusted (${trustedCount})`;
        }
      },
    },
  ];

  const win = data.window || {};
  const pres = data.presentation || null;
  const winPairs = [
    ["Window Source", data.window_source],
    ["App", win.app_id],
    ["Title", win.title],
  ];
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
    winPairs.push(
      ["Slide", slideText],
      ["Slideshow", phaseLabel],
      ["Jump Mode", formatJumpModeLabel(pres.jump_mode)],
      ["Deck", pres.deck || "Auto / None"]
    );
  }
  if (data.pointer) {
    winPairs.push(["Scroll Mode", data.pointer.scroll_mode]);
  }
  if (data.overlay) {
    const ovText = data.overlay.failed
      ? `Unavailable (${data.overlay.backend || "fallback"})`
      : data.overlay.active
        ? data.overlay.backend
        : data.overlay.enabled
          ? "Ready"
          : "Disabled";
    winPairs.push(["Screen Overlay", ovText]);
  }
  if (data.rehearsal && data.rehearsal.enabled) {
    const elapsedRaw = data.rehearsal.elapsed_s ?? 0;
    winPairs.push([
      "Rehearsal",
      `${formatDurationHuman(elapsedRaw)} (${data.rehearsal.pace_status || "idle"})`,
      `${elapsedRaw}s`,
    ]);
  }
  if (data.qa && data.qa.enabled) {
    winPairs.push(["Live Q&A", `${data.qa.open_count ?? 0} open / ${data.qa.total ?? 0} total`]);
  }
  sections.push({ key: "desktop", title: "Desktop & Mode State", pairs: winPairs });

  return sections;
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
