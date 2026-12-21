// Status cards, overview telemetry, and mode/join-policy controls for Admin Console

function makeAdminSection(titleText, childNode, headerAction = null) {
  const sec = document.createElement("div");
  sec.className = "admin-section";
  const header = document.createElement("div");
  header.className = "admin-section-header";
  const heading = document.createElement("div");
  heading.className = "admin-section-title";
  heading.textContent = titleText;
  header.appendChild(heading);
  if (headerAction) {
    header.appendChild(headerAction);
  }
  sec.appendChild(header);
  sec.appendChild(childNode);
  return sec;
}

function formatKvValue(val) {
  return val === null || val === undefined || val === "" ? "—" : String(val);
}

function makeKvGrid(pairs) {
  const grid = document.createElement("div");
  grid.className = "admin-kv-grid";
  pairs.forEach(([key, val]) => {
    const box = document.createElement("div");
    const isWide = key === "Title" || key === "Deck";
    box.className = isWide ? "admin-kv admin-kv-wide" : "admin-kv";
    const kEl = document.createElement("div");
    kEl.className = "admin-k";
    kEl.textContent = key;
    const vEl = document.createElement("div");
    vEl.className = "admin-v";
    const textVal = formatKvValue(val);
    vEl.textContent = textVal;
    vEl.title = textVal;
    box.appendChild(kEl);
    box.appendChild(vEl);
    grid.appendChild(box);
  });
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
      secSpec.pairs.forEach(([_k, v], pIdx) => {
        if (valEls[pIdx]) {
          const nextText = formatKvValue(v);
          if (valEls[pIdx].textContent !== nextText) {
            valEls[pIdx].textContent = nextText;
            valEls[pIdx].title = nextText;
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
    ["Uptime", `${data.uptime_s ?? 0}s`],
    ["IP Lock", data.lock_ip ? data.authorized_ip || "Waiting" : "Disabled"],
    ["Audience Input", clientsMuted ? "Muted (view-only)" : "Active"],
    ["New Joiners Policy", currentJoinPolicy],
    ["Trusted MACs", trustStoreEnabled ? trustedCount : "Disabled"],
    ["WS Clients", data.ws_clients ?? 0],
    ["SSE Clients", data.sse_subscribers ?? 0],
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
    winPairs.push(["Slide", slideText], ["Jump Mode", pres.jump_mode], ["Deck", pres.deck || "Auto / None"]);
  }
  if (data.pointer) {
    winPairs.push(["Scroll Mode", data.pointer.scroll_mode]);
  }
  if (data.overlay) {
    winPairs.push(["Screen Overlay", data.overlay.active ? data.overlay.backend : data.overlay.enabled ? "Ready" : "Disabled"]);
  }
  if (data.rehearsal && data.rehearsal.enabled) {
    winPairs.push(["Rehearsal", `${data.rehearsal.elapsed_s ?? 0}s (${data.rehearsal.pace_status || "idle"})`]);
  }
  if (data.qa && data.qa.enabled) {
    winPairs.push(["Live Q&A", `${data.qa.open_count ?? 0} open / ${data.qa.total ?? 0} total`]);
  }
  sections.push({ key: "desktop", title: "Desktop & Mode State", pairs: winPairs });

  if (data.hotspot) {
    sections.push({
      key: "hotspot",
      title: "Hotspot",
      pairs: [
        ["SSID", data.hotspot.ssid],
        ["Interface", data.hotspot.ap_iface],
        ["AP IP", data.hotspot.ap_ip],
        ["Passthrough", data.hotspot.passthrough ? "Yes" : "No"],
      ],
    });
  }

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
