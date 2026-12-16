// Admin Console UI: /admin auth route, status/clients/logs tabs, ban/mute, and log export

const ADMIN_TAB_KEY = "phone_slider_admin_tab";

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

function makeKvGrid(pairs) {
  const grid = document.createElement("div");
  grid.className = "admin-kv-grid";
  pairs.forEach(([key, val]) => {
    const box = document.createElement("div");
    box.className = "admin-kv";
    const kEl = document.createElement("div");
    kEl.className = "admin-k";
    kEl.textContent = key;
    const vEl = document.createElement("div");
    vEl.className = "admin-v";
    vEl.textContent = val === null || val === undefined || val === "" ? "—" : String(val);
    box.appendChild(kEl);
    box.appendChild(vEl);
    grid.appendChild(box);
  });
  return grid;
}

export function createAdminController({
  basePath,
  isAdminRoute,
  openModal,
  closeModal,
  showToast,
  titleEl,
  controlsEl,
  hideRemoteUi,
  onAdminAuthChange,
}) {
  const adminBtn = document.getElementById("admin-btn");
  const adminPage = document.getElementById("admin-page");
  const adminPageHost = document.getElementById("admin-page-host");
  const adminConsolePanel = document.getElementById("admin-console-panel");
  const adminBackLink = document.getElementById("admin-back-link");
  const adminDeniedBack = document.getElementById("admin-denied-back");
  const adminLogoutBtn = document.getElementById("admin-logout-btn");
  const adminLoginCard = document.getElementById("admin-login-card");
  const adminLoginForm = document.getElementById("admin-login-form");
  const adminPassInput = document.getElementById("admin-pass-input");
  const adminLoginError = document.getElementById("admin-login-error");
  const adminDeniedCard = document.getElementById("admin-denied-card");
  const adminClientsListEl = document.getElementById("admin-clients-list");
  const adminClientFiltersEl = document.getElementById("admin-client-filters");
  const adminClientSearchEl = document.getElementById("admin-client-search");
  const adminMuteAllBtn = document.getElementById("admin-mute-all-btn");
  const adminLogLevelEl = document.getElementById("admin-log-level");
  const adminLogSearchEl = document.getElementById("admin-log-search");
  const adminLogsExportBtn = document.getElementById("admin-logs-export-btn");
  const adminLogsClearBtn = document.getElementById("admin-logs-clear-btn");
  const adminLogsFeedEl = document.getElementById("admin-logs-feed");
  const adminSummaryEl = document.getElementById("admin-status-summary");
  const adminStatusCardsEl = document.getElementById("admin-status-cards");
  const adminRawEl = document.getElementById("admin-raw");
  const adminRefreshBtn = document.getElementById("admin-refresh-btn");
  const adminInviteBtn = document.getElementById("admin-invite-btn");
  const adminProfileSwitchEl = document.getElementById("admin-profile-switch");
  const adminJoinPolicyEl = document.getElementById("admin-join-policy");
  const adminTrustedSection = document.getElementById("admin-trusted-section");
  const adminTrustedTitle = document.getElementById("admin-trusted-title");
  const adminTrustedStatus = document.getElementById("admin-trusted-status");
  const trustMacForm = document.getElementById("trust-mac-form");
  const trustMacInput = document.getElementById("trust-mac-input");
  const trustLabelInput = document.getElementById("trust-label-input");
  const trustMacSubmit = document.getElementById("trust-mac-submit");
  const adminTrustedList = document.getElementById("admin-trusted-list");
  const inviteModal = document.getElementById("invite-modal");
  const inviteLockBanner = document.getElementById("invite-lock-banner");
  const inviteUnlockBtn = document.getElementById("invite-unlock-btn");
  const inviteQrFrame = document.getElementById("invite-qr-frame");
  const inviteUrlInput = document.getElementById("invite-url-input");
  const inviteCopyBtn = document.getElementById("invite-copy-btn");
  const transferModal = document.getElementById("transfer-modal");
  const transferModalDesc = document.getElementById("transfer-modal-desc");
  const transferAcceptForm = document.getElementById("transfer-accept-form");
  const transferPassInput = document.getElementById("transfer-pass-input");
  const transferError = document.getElementById("transfer-error");
  const transferAcceptBtn = document.getElementById("transfer-accept-btn");
  const transferDeclineBtn = document.getElementById("transfer-decline-btn");

  let adminPollTimer = null;
  let adminLastLogSeq = 0;
  let activeAdminTab = "status";
  let isCurrentAdmin = false;
  let adminMode = "first";
  let myClientIp = "";
  let clientsMuted = false;
  let currentProfile = "";
  let currentJoinPolicy = "allow";
  let trustStoreEnabled = true;
  let cachedTrustedDevices = [];
  let pendingTransferState = null;
  let lastOutcomeKey = "";
  let activePromptTransferId = null;
  let transferCountdownTimer = null;
  let transferExpiresAtMs = 0;
  let cachedClients = [];
  let cachedLogs = [];
  let lastStatusLayoutKey = "";
  let lastTrustedSig = "";
  let adminPollInFlight = false;
  const activeClientFilters = new Set();

  const FILTER_CONFLICTS = {
    online: ["offline"],
    offline: ["online"],
    muted: ["unmuted"],
    unmuted: ["muted", "banned"],
    banned: ["unmuted"],
  };

  try {
    const savedTab = sessionStorage.getItem(ADMIN_TAB_KEY);
    if (savedTab && ["status", "clients", "logs"].includes(savedTab)) {
      activeAdminTab = savedTab;
    }
  } catch (_) {}

  function setAdminStatus(isAdmin) {
    const next = Boolean(isAdmin);
    if (next === isCurrentAdmin) {
      return;
    }
    isCurrentAdmin = next;
    if (!isAdminRoute) {
      adminBtn.hidden = !isCurrentAdmin;
      if (isCurrentAdmin) {
        adminBtn.href = `${basePath}/admin`;
      }
    } else if (!isCurrentAdmin) {
      stopPolling();
      adminPageHost.hidden = true;
      adminLogoutBtn.hidden = true;
      if (adminMode === "password") {
        adminLoginCard.hidden = false;
        adminDeniedCard.hidden = true;
      } else {
        adminLoginCard.hidden = true;
        adminDeniedCard.hidden = false;
      }
    }
  }

  async function postAdmin(path, body, successToast, triggerBtn = null) {
    if (triggerBtn) {
      triggerBtn.disabled = true;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return null;
      }
      if (data.caller_is_admin === false) {
        setAdminStatus(false);
        if (isAdminRoute) {
          adminPageHost.hidden = true;
          adminDeniedCard.hidden = false;
          stopPolling();
        }
      } else if (data.state) {
        renderAdminState(data.state);
      } else {
        loadAdminState();
      }
      if (successToast) {
        showToast(successToast);
      }
      return data;
    } catch (_) {
      showToast("Admin action failed");
      return null;
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
      }
    }
  }

  function formatKvValue(val) {
    return val === null || val === undefined || val === "" ? "—" : String(val);
  }

  function updateStatusCardsInPlace(sections) {
    const layoutKey = sections
      .map((s) => `${s.key}:${s.actionKeys || ""}:${s.pairs.map(([k]) => k).join("|")}`)
      .join("::");
    if (
      layoutKey === lastStatusLayoutKey &&
      adminStatusCardsEl.children.length === sections.length
    ) {
      sections.forEach((secSpec, idx) => {
        const secEl = adminStatusCardsEl.children[idx];
        const valEls = secEl.querySelectorAll(".admin-v");
        secSpec.pairs.forEach(([_k, v], pIdx) => {
          if (valEls[pIdx]) {
            const nextText = formatKvValue(v);
            if (valEls[pIdx].textContent !== nextText) {
              valEls[pIdx].textContent = nextText;
            }
          }
        });
        if (secSpec.syncActions) {
          secSpec.syncActions(secEl);
        }
      });
      return;
    }

    lastStatusLayoutKey = layoutKey;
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
    adminStatusCardsEl.replaceChildren(frag);
  }

  function renderAdminState(data) {
    adminSummaryEl.textContent = `v${data.version || "?"} • ${data.profile || "?"} • ${data.backend || "?"} • ${data.admin_mode || "first"}`;
    adminRawEl.textContent = JSON.stringify(data, null, 2);
    clientsMuted = Boolean(data.clients_muted);
    currentProfile = data.profile || "";
    currentJoinPolicy = data.join_policy || "allow";
    trustStoreEnabled = Boolean(data.trust_store_enabled);
    cachedTrustedDevices = Array.isArray(data.trusted_devices) ? data.trusted_devices : [];
    pendingTransferState = data.pending_transfer || null;
    syncProfileSwitchUi(data.available_profiles);
    syncJoinPolicyUi();

    if (data.transfer_outcome) {
      const key = `${data.transfer_outcome.status}:${data.transfer_outcome.target_ip}`;
      if (key !== lastOutcomeKey) {
        lastOutcomeKey = key;
        const st = data.transfer_outcome.status;
        const tip = data.transfer_outcome.target_ip;
        if (st === "declined") showToast(`Admin transfer declined by ${tip}`);
        else if (st === "expired") showToast(`Admin transfer to ${tip} timed out`);
        else if (st === "left") showToast(`Admin transfer cancelled — ${tip} left`);
        else if (st === "accepted") showToast(`Admin transferred to ${tip}`);
      }
    } else {
      lastOutcomeKey = "";
    }

    if (adminMuteAllBtn) {
      adminMuteAllBtn.className = `mini-btn client-action-btn${clientsMuted ? " primary" : " warn"}`;
      adminMuteAllBtn.textContent = clientsMuted ? "Unmute All Clients" : "Mute All Clients";
      adminMuteAllBtn.setAttribute("aria-pressed", String(clientsMuted));
    }

    const canReleaseIp = Boolean(data.lock_ip && data.authorized_ip);
    const overviewPairs = [
      ["Profile", data.profile],
      ["Backend", data.backend],
      ["Platform", data.platform],
      ["Admin Mode", data.admin_mode === "password" ? "Password" : "First Join"],
      ["Uptime", `${data.uptime_s ?? 0}s`],
      ["IP Lock", data.lock_ip ? data.authorized_ip || "Waiting" : "Disabled"],
      ["Audience Input", clientsMuted ? "Muted (view-only)" : "Active"],
      ["New Joiners Policy", currentJoinPolicy],
      ["Trusted MACs", trustStoreEnabled ? cachedTrustedDevices.length : "Disabled"],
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
          muteAllOverviewBtn.addEventListener("click", () => toggleMuteAll(muteAllOverviewBtn));
          overviewActions.appendChild(muteAllOverviewBtn);

          if (canReleaseIp) {
            const releaseLockBtn = document.createElement("button");
            releaseLockBtn.type = "button";
            releaseLockBtn.dataset.ovAction = "release-ip";
            releaseLockBtn.className = "mini-btn client-action-btn warn";
            releaseLockBtn.textContent = "Release IP lock";
            releaseLockBtn.addEventListener("click", () => {
              postAdmin("ip-lock/release", {}, "IP lock released");
            });
            overviewActions.appendChild(releaseLockBtn);
          }

          if (trustStoreEnabled) {
            const trustedJumpBtn = document.createElement("button");
            trustedJumpBtn.type = "button";
            trustedJumpBtn.dataset.ovAction = "trusted";
            trustedJumpBtn.className = "mini-btn client-action-btn trust";
            trustedJumpBtn.textContent = `Trusted (${cachedTrustedDevices.length})`;
            trustedJumpBtn.addEventListener("click", () => {
              setAdminTab("clients");
              if (adminTrustedSection) {
                requestAnimationFrame(() => {
                  adminTrustedSection.scrollIntoView({ behavior: "smooth", block: "start" });
                });
              }
            });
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
            trustedBtn.textContent = `Trusted (${cachedTrustedDevices.length})`;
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
      const slideText = pres.total_slides ? `${pres.current_slide} / ${pres.total_slides}` : `${pres.current_slide}`;
      winPairs.push(["Slide", slideText], ["Jump Mode", pres.jump_mode], ["Deck", pres.deck || "Auto / None"]);
    }
    if (data.pointer) {
      winPairs.push(["Scroll Mode", data.pointer.scroll_mode]);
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

    updateStatusCardsInPlace(sections);

    const clients = Array.isArray(data.clients) ? data.clients : [];
    cachedClients = clients;
    const clientsTabBtn = adminConsolePanel.querySelector('[data-admin-tab="clients"]');
    if (clientsTabBtn) {
      clientsTabBtn.textContent = `Clients (${clients.length})`;
    }
    renderFilteredClients();
    renderTrustedDevices();
  }

  function syncProfileSwitchUi(availableProfiles) {
    if (!adminProfileSwitchEl) {
      return;
    }
    const allowed = Array.isArray(availableProfiles) ? new Set(availableProfiles) : null;
    adminProfileSwitchEl.querySelectorAll("[data-profile]").forEach((btn) => {
      const val = btn.getAttribute("data-profile");
      if (allowed && val) {
        btn.hidden = !allowed.has(val);
      }
      const active = val === currentProfile;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  function syncJoinPolicyUi() {
    if (!adminJoinPolicyEl) {
      return;
    }
    adminJoinPolicyEl.querySelectorAll("[data-join-policy]").forEach((btn) => {
      const val = btn.getAttribute("data-join-policy");
      const active = val === currentJoinPolicy;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  function renderTrustedDevices() {
    if (!adminTrustedSection || !adminTrustedList) {
      return;
    }
    adminTrustedSection.hidden = false;
    if (adminTrustedTitle) {
      adminTrustedTitle.textContent = `Trusted MACs (${cachedTrustedDevices.length})`;
    }
    if (adminTrustedStatus) {
      adminTrustedStatus.className = `device-badge ${trustStoreEnabled ? "is-trusted" : "is-offline"}`;
      adminTrustedStatus.textContent = trustStoreEnabled ? "Active" : "Disabled";
    }
    if (trustMacForm) {
      trustMacForm.hidden = !trustStoreEnabled;
    }
    const sig = `${trustStoreEnabled ? 1 : 0}:${JSON.stringify(cachedTrustedDevices)}`;
    if (sig === lastTrustedSig) {
      return;
    }
    lastTrustedSig = sig;
    if (!trustStoreEnabled) {
      const disabledMsg = document.createElement("div");
      disabledMsg.className = "device-meta";
      disabledMsg.textContent = "Trust store is disabled (--no-trust-store).";
      adminTrustedList.replaceChildren(disabledMsg);
      return;
    }
    if (cachedTrustedDevices.length === 0) {
      const emptyMsg = document.createElement("div");
      emptyMsg.className = "device-meta";
      emptyMsg.textContent = "No trusted MACs yet. Add one above or tap Trust MAC on a client card.";
      adminTrustedList.replaceChildren(emptyMsg);
      return;
    }
    const frag = document.createDocumentFragment();
    cachedTrustedDevices.forEach((dev) => {
      const row = document.createElement("div");
      row.className = "device-card";
      const top = document.createElement("div");
      top.className = "device-row";
      const title = document.createElement("span");
      title.className = "device-ip";
      title.textContent = dev.label ? `${dev.label} (${dev.mac})` : dev.mac;
      const untrustBtn = document.createElement("button");
      untrustBtn.type = "button";
      untrustBtn.className = "mini-btn client-action-btn danger";
      untrustBtn.textContent = "Untrust";
      untrustBtn.addEventListener("click", () => {
        postAdmin(
          "trust",
          { mac: dev.mac, trusted: false },
          `Removed trust for ${dev.mac}`,
          untrustBtn
        );
      });
      top.appendChild(title);
      top.appendChild(untrustBtn);
      row.appendChild(top);
      if (dev.trusted_at) {
        const meta = document.createElement("div");
        meta.className = "device-meta";
        meta.textContent = `Trusted at: ${dev.trusted_at}`;
        row.appendChild(meta);
      }
      frag.appendChild(row);
    });
    adminTrustedList.replaceChildren(frag);
  }

  function syncFilterButtons() {
    if (!adminClientFiltersEl) {
      return;
    }
    const isAll = activeClientFilters.size === 0;
    adminClientFiltersEl.querySelectorAll("[data-client-filter]").forEach((btn) => {
      const key = btn.getAttribute("data-client-filter");
      const active = key === "all" ? isAll : activeClientFilters.has(key);
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  function renderFilteredClients() {
    const query = (adminClientSearchEl ? adminClientSearchEl.value : "").trim().toLowerCase();
    const filtered = cachedClients.filter((client) => {
      if (activeClientFilters.has("online") && !client.online) {
        return false;
      }
      if (activeClientFilters.has("offline") && client.online) {
        return false;
      }
      if (activeClientFilters.has("muted") && !client.muted) {
        return false;
      }
      if (activeClientFilters.has("unmuted") && (client.muted || client.banned)) {
        return false;
      }
      if (activeClientFilters.has("banned") && !client.banned) {
        return false;
      }
      if (query) {
        const hay = `${client.ip || ""} ${client.hostname || ""} ${client.mac || ""} ${client.device || ""} ${client.role || ""} ${client.last_action || ""}`.toLowerCase();
        if (!hay.includes(query)) {
          return false;
        }
      }
      return true;
    });

    adminClientsListEl.replaceChildren();
    if (pendingTransferState) {
      const pendingBar = document.createElement("div");
      pendingBar.className = "transfer-pending-bar";
      const txt = document.createElement("span");
      txt.textContent = `Waiting for ${pendingTransferState.target_ip} to accept (${pendingTransferState.expires_in_s}s)…`;
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "mini-btn client-action-btn danger";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        postAdmin("transfer/cancel", {}, "Transfer cancelled", cancelBtn);
      });
      pendingBar.appendChild(txt);
      pendingBar.appendChild(cancelBtn);
      adminClientsListEl.appendChild(pendingBar);
    }

    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "device-meta";
      empty.textContent =
        cachedClients.length === 0
          ? "No clients recorded yet."
          : "No clients match the selected filter.";
      adminClientsListEl.appendChild(empty);
      return;
    }

    filtered.forEach((client) => {
      const card = document.createElement("div");
      card.className = `device-card${!client.online && client.role !== "host" ? " is-offline-card" : ""}`;

      const topRow = document.createElement("div");
      topRow.className = "device-row";
      const ipEl = document.createElement("span");
      ipEl.className = "device-ip";
      ipEl.textContent = client.hostname ? `${client.hostname} (${client.ip})` : client.ip;

      const badges = document.createElement("div");
      badges.className = "device-badges";
      if (client.role !== "host") {
        const connBadge = document.createElement("span");
        connBadge.className = `device-badge ${client.online ? "is-online" : "is-offline"}`;
        connBadge.textContent = client.online ? "Online" : "Left";
        badges.appendChild(connBadge);
        if (client.online) {
          const txBadge = document.createElement("span");
          txBadge.className = `device-badge ${client.ws ? "is-ws" : "is-http"}`;
          txBadge.textContent = client.ws ? "WS" : "HTTP";
          badges.appendChild(txBadge);
        }
      }
      if (client.trusted) {
        const trustBadge = document.createElement("span");
        trustBadge.className = "device-badge is-trusted";
        trustBadge.textContent = "Trusted";
        badges.appendChild(trustBadge);
      }
      if (client.role && client.role !== "client") {
        const roleBadge = document.createElement("span");
        roleBadge.className = `device-badge role-${client.role}`;
        roleBadge.textContent = client.role === "host" ? "Host" : "Admin";
        badges.appendChild(roleBadge);
      }
      if (client.muted) {
        const muteBadge = document.createElement("span");
        muteBadge.className = "device-badge is-muted";
        muteBadge.textContent = "Muted";
        badges.appendChild(muteBadge);
      }
      if (client.banned) {
        const banBadge = document.createElement("span");
        banBadge.className = "device-badge is-banned";
        banBadge.textContent = "Banned";
        badges.appendChild(banBadge);
      }
      const badge = document.createElement("span");
      badge.className = "device-badge";
      badge.textContent = client.device || "Browser";
      badges.appendChild(badge);

      topRow.appendChild(ipEl);
      topRow.appendChild(badges);
      card.appendChild(topRow);

      const meta = document.createElement("div");
      meta.className = "device-meta";
      const macText = client.mac ? `MAC: ${client.mac}` : "MAC: unavailable";
      const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
      meta.textContent = `${macText} • ${actText} • ${client.requests} reqs • ${client.last_seen_ago_s}s ago`;
      card.appendChild(meta);

      if (client.role !== "host") {
        const actionsRow = document.createElement("div");
        actionsRow.className = "device-actions";

        if (client.role === "client") {
          const muteBtn = document.createElement("button");
          muteBtn.type = "button";
          muteBtn.className = `mini-btn client-action-btn${client.muted ? "" : " warn"}`;
          muteBtn.textContent = client.muted ? "Unmute" : "Mute";
          muteBtn.addEventListener("click", () => {
            postAdmin(
              "clients/mute",
              { ip: client.ip, muted: !client.muted },
              `${client.muted ? "Unmuted" : "Muted"} ${client.ip}`,
              muteBtn
            );
          });
          actionsRow.appendChild(muteBtn);

          if (adminMode === "first" && !client.banned) {
            const makeAdminBtn = document.createElement("button");
            makeAdminBtn.type = "button";
            makeAdminBtn.className = "mini-btn client-action-btn";
            const hasPending = Boolean(pendingTransferState);
            makeAdminBtn.disabled = !client.online || hasPending;
            makeAdminBtn.textContent =
              pendingTransferState && pendingTransferState.target_ip === client.ip
                ? `Waiting (${pendingTransferState.expires_in_s}s)`
                : "Make Admin";
            if (!client.online) {
              makeAdminBtn.title = "Cannot transfer: client has left";
            }
            makeAdminBtn.addEventListener("click", () => {
              postAdmin(
                "transfer/request",
                { ip: client.ip },
                `Transfer confirmation sent to ${client.ip}`,
                makeAdminBtn
              );
            });
            actionsRow.appendChild(makeAdminBtn);
          }
        }

        if (trustStoreEnabled && client.mac) {
          const trustBtn = document.createElement("button");
          trustBtn.type = "button";
          trustBtn.className = `mini-btn client-action-btn${client.trusted ? "" : " trust"}`;
          trustBtn.textContent = client.trusted ? "Untrust MAC" : "Trust MAC";
          trustBtn.addEventListener("click", () => {
            postAdmin(
              "trust",
              { mac: client.mac, ip: client.ip, trusted: !client.trusted },
              `${client.trusted ? "Untrusted" : "Trusted"} ${client.mac}`,
              trustBtn
            );
          });
          actionsRow.appendChild(trustBtn);
        }

        if (client.role === "client") {
          const banBtn = document.createElement("button");
          banBtn.type = "button";
          banBtn.className = `mini-btn client-action-btn${client.banned ? "" : " danger"}`;
          banBtn.textContent = client.banned ? "Unban" : "Ban";
          banBtn.addEventListener("click", () => {
            postAdmin(
              "clients/ban",
              { ip: client.ip, banned: !client.banned },
              `${client.banned ? "Unbanned" : "Banned"} ${client.ip}`,
              banBtn
            );
          });
          actionsRow.appendChild(banBtn);
        }

        if (actionsRow.children.length > 0) {
          card.appendChild(actionsRow);
        }
      }
      adminClientsListEl.appendChild(card);
    });
  }

  function renderFilteredLogs() {
    const q = (adminLogSearchEl.value || "").trim().toLowerCase();
    const filtered = q
      ? cachedLogs.filter((entry) => {
          const text = `${entry.ts} ${entry.level} ${entry.logger} ${entry.message}`.toLowerCase();
          return text.includes(q);
        })
      : cachedLogs;

    if (filtered.length === 0) {
      adminLogsFeedEl.textContent = q ? "No log entries match your filter." : "No matching log entries yet.";
      return;
    }

    const nearBottom =
      adminLogsFeedEl.scrollHeight - adminLogsFeedEl.scrollTop - adminLogsFeedEl.clientHeight < 40;
    const frag = document.createDocumentFragment();
    filtered.forEach((entry) => {
      const line = document.createElement("div");
      line.className = "log-line";
      const tsEl = document.createElement("span");
      tsEl.className = "log-ts";
      tsEl.textContent = entry.ts || "";
      const lvlEl = document.createElement("span");
      lvlEl.className = `log-lvl log-lvl-${entry.level || "INFO"}`;
      lvlEl.textContent = `[${entry.level || "INFO"}]`;
      const msgEl = document.createElement("span");
      msgEl.textContent = `${entry.logger ? `${entry.logger}: ` : ""}${entry.message || ""}`;
      line.appendChild(tsEl);
      line.appendChild(lvlEl);
      line.appendChild(msgEl);
      frag.appendChild(line);
    });
    adminLogsFeedEl.replaceChildren(frag);
    if (nearBottom) {
      adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
    }
  }

  async function loadAdminLogs({ reset = false } = {}) {
    if (reset) {
      adminLastLogSeq = 0;
      cachedLogs = [];
    }
    try {
      const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
      const resp = await fetch(`${basePath}/api/admin/logs?since=${adminLastLogSeq}&level=${level}&limit=300`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (reset) {
          adminLogsFeedEl.textContent = data.error || `HTTP ${resp.status}`;
        }
        return;
      }
      if (typeof data.latest_seq === "number") {
        adminLastLogSeq = Math.max(adminLastLogSeq, data.latest_seq);
      }
      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (entries.length > 0) {
        cachedLogs.push(...entries);
        if (cachedLogs.length > 400) {
          cachedLogs = cachedLogs.slice(-400);
        }
      }
      renderFilteredLogs();
    } catch (_) {
      if (reset) {
        adminLogsFeedEl.textContent = "Failed to load logs.";
      }
    }
  }

  function toggleMuteAll(triggerBtn = null) {
    const target = !clientsMuted;
    return postAdmin(
      "clients/mute-all",
      { muted: target },
      target ? "All clients muted (view-only)" : "All clients unmuted",
      triggerBtn
    );
  }

  async function loadAdminState({ includeLogs = false } = {}) {
    if (adminPollInFlight) {
      return;
    }
    adminPollInFlight = true;
    if (!adminStatusCardsEl.children.length) {
      adminStatusCardsEl.textContent = "Loading...";
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/state`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        adminStatusCardsEl.textContent = data.error || `HTTP ${resp.status}`;
        adminRawEl.textContent = "";
        return;
      }
      renderAdminState(data);
    } catch (_) {
      adminStatusCardsEl.textContent = "Failed to fetch admin telemetry.";
    } finally {
      adminPollInFlight = false;
    }
    if (includeLogs || activeAdminTab === "logs") {
      await loadAdminLogs({ reset: adminLastLogSeq === 0 });
    }
  }

  function setAdminTab(tabName) {
    activeAdminTab = tabName;
    try {
      sessionStorage.setItem(ADMIN_TAB_KEY, tabName);
    } catch (_) {}
    adminConsolePanel.querySelectorAll("[data-admin-tab]").forEach((btn) => {
      const selected = btn.getAttribute("data-admin-tab") === tabName;
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-selected", String(selected));
    });
    document.getElementById("admin-tab-status").hidden = tabName !== "status";
    document.getElementById("admin-tab-clients").hidden = tabName !== "clients";
    document.getElementById("admin-tab-logs").hidden = tabName !== "logs";
    if (tabName === "logs") {
      loadAdminLogs({ reset: adminLastLogSeq === 0 });
    }
  }

  function startAdminPolling() {
    stopPolling();
    adminPollTimer = setInterval(() => {
      if (document.visibilityState !== "visible") {
        return;
      }
      if (!isAdminRoute || !isCurrentAdmin) {
        return;
      }
      loadAdminState({ includeLogs: activeAdminTab === "logs" });
    }, 2000);
  }

  function stopPolling() {
    clearInterval(adminPollTimer);
    adminPollTimer = null;
  }

  function renderAdminRoute(config) {
    isCurrentAdmin = Boolean(config.is_admin);
    adminMode = config.admin_mode || "first";
    titleEl.textContent = "Admin Console";
    document.title = "Admin Console";
    hideRemoteUi();
    adminBtn.hidden = true;
    controlsEl.hidden = true;
    adminPage.hidden = false;
    adminBackLink.href = `${basePath}/`;
    adminDeniedBack.href = `${basePath}/`;

    if (isCurrentAdmin) {
      adminLoginCard.hidden = true;
      adminDeniedCard.hidden = true;
      adminPageHost.hidden = false;
      adminLogoutBtn.hidden = adminMode !== "password";
      setAdminTab(activeAdminTab);
      loadAdminState({ includeLogs: true });
      startAdminPolling();
      if (onAdminAuthChange) {
        onAdminAuthChange(true);
      }
      return;
    }

    stopPolling();
    if (onAdminAuthChange) {
      onAdminAuthChange(false);
    }
    adminPageHost.hidden = true;
    adminLogoutBtn.hidden = true;
    if (adminMode === "password") {
      adminLoginCard.hidden = false;
      adminDeniedCard.hidden = true;
      adminPassInput.focus();
    } else {
      adminLoginCard.hidden = true;
      adminDeniedCard.hidden = false;
    }
  }

  adminRefreshBtn.addEventListener("click", () => loadAdminState({ includeLogs: true }));

  adminConsolePanel.querySelectorAll("[data-admin-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
      }
    });
  });

  if (adminClientFiltersEl) {
    adminClientFiltersEl.querySelectorAll("[data-client-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-client-filter");
        if (!key || key === "all") {
          activeClientFilters.clear();
        } else if (activeClientFilters.has(key)) {
          activeClientFilters.delete(key);
        } else {
          (FILTER_CONFLICTS[key] || []).forEach((other) => activeClientFilters.delete(other));
          activeClientFilters.add(key);
        }
        syncFilterButtons();
        renderFilteredClients();
      });
    });
  }
  if (adminClientSearchEl) {
    adminClientSearchEl.addEventListener("input", renderFilteredClients);
  }
  adminLogLevelEl.addEventListener("change", () => loadAdminLogs({ reset: true }));
  adminLogSearchEl.addEventListener("input", renderFilteredLogs);
  adminLogsExportBtn.addEventListener("click", () => {
    const q = (adminLogSearchEl.value || "").trim().toLowerCase();
    const lines = cachedLogs
      .filter((entry) => {
        if (!q) return true;
        return `${entry.ts} ${entry.level} ${entry.logger} ${entry.message}`.toLowerCase().includes(q);
      })
      .map((e) => `${e.ts || ""} [${e.level || "INFO"}] ${e.logger ? `${e.logger}: ` : ""}${e.message || ""}`);
    const blob = new Blob([lines.join("\n") + (lines.length ? "\n" : "")], {
      type: "text/plain;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `phone-slider-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  adminLogsClearBtn.addEventListener("click", async () => {
    try {
      const resp = await fetch(`${basePath}/api/admin/logs/clear`, { method: "POST" });
      if (resp.ok) {
        adminLastLogSeq = 0;
        cachedLogs = [];
        renderFilteredLogs();
      }
    } catch (_) {
      showToast("Failed to clear logs");
    }
  });

  if (adminProfileSwitchEl) {
    adminProfileSwitchEl.querySelectorAll("[data-profile]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-profile");
        if (!target || target === currentProfile) {
          return;
        }
        postAdmin("profile", { profile: target }, `Switched mode to ${target}`, btn);
      });
    });
  }

  if (adminJoinPolicyEl) {
    adminJoinPolicyEl.querySelectorAll("[data-join-policy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const policy = btn.getAttribute("data-join-policy");
        if (!policy || policy === currentJoinPolicy) {
          return;
        }
        postAdmin("policy", { policy }, `New joiners policy: ${policy}`, btn);
      });
    });
  }

  async function openInviteModal() {
    if (!inviteModal) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/invite`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      if (inviteUrlInput) {
        inviteUrlInput.value = data.url || "";
      }
      if (inviteQrFrame) {
        inviteQrFrame.replaceChildren();
        if (data.qr_svg) {
          const qrImg = document.createElement("img");
          qrImg.id = "invite-qr-img";
          qrImg.className = "invite-qr-img";
          qrImg.alt = "QR code to join remote";
          qrImg.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(data.qr_svg)}`;
          inviteQrFrame.appendChild(qrImg);
          inviteQrFrame.hidden = false;
        } else {
          inviteQrFrame.hidden = true;
        }
      }
      if (inviteLockBanner) {
        inviteLockBanner.hidden = !data.lock_ip;
      }
      if (openModal) {
        openModal(inviteModal, adminInviteBtn);
      } else {
        inviteModal.hidden = false;
      }
    } catch (_) {
      showToast("Failed to load invite QR");
    }
  }

  if (adminInviteBtn) {
    adminInviteBtn.addEventListener("click", openInviteModal);
  }
  if (inviteUnlockBtn) {
    inviteUnlockBtn.addEventListener("click", async () => {
      const res = await postAdmin("ip-lock", { lock_ip: false }, "Multi-device access enabled", inviteUnlockBtn);
      if (res && inviteLockBanner) {
        inviteLockBanner.hidden = Boolean(res.lock_ip);
      }
    });
  }
  if (inviteCopyBtn && inviteUrlInput) {
    inviteCopyBtn.addEventListener("click", async () => {
      const val = inviteUrlInput.value;
      if (!val) return;
      try {
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          await navigator.clipboard.writeText(val);
        } else {
          inviteUrlInput.select();
          document.execCommand("copy");
        }
        showToast("Invite URL copied");
      } catch (_) {
        inviteUrlInput.select();
        showToast("Select & copy URL");
      }
    });
  }

  if (adminMuteAllBtn) {
    adminMuteAllBtn.addEventListener("click", () => toggleMuteAll(adminMuteAllBtn));
  }

  if (trustMacForm && trustMacInput) {
    trustMacForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const macVal = trustMacInput.value.trim();
      const labelVal = trustLabelInput ? trustLabelInput.value.trim() : "";
      if (!macVal) {
        showToast("Enter a MAC address");
        trustMacInput.focus();
        return;
      }
      const res = await postAdmin(
        "trust",
        { mac: macVal, label: labelVal, trusted: true },
        `Trusted ${macVal}`,
        trustMacSubmit
      );
      if (res) {
        trustMacInput.value = "";
        if (trustLabelInput) {
          trustLabelInput.value = "";
        }
      }
    });
  }

  adminLoginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    adminLoginError.hidden = true;
    try {
      const resp = await fetch(`${basePath}/api/admin/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: adminPassInput.value }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        adminLoginError.textContent = data.error || `HTTP ${resp.status}`;
        adminLoginError.hidden = false;
        return;
      }
      adminPassInput.value = "";
      const cfgResp = await fetch(`${basePath}/api/config`);
      if (cfgResp.ok) {
        renderAdminRoute(await cfgResp.json());
      }
    } catch (_) {
      adminLoginError.textContent = "Connection lost";
      adminLoginError.hidden = false;
    }
  });

  function closeTransferPrompt() {
    clearInterval(transferCountdownTimer);
    transferCountdownTimer = null;
    activePromptTransferId = null;
    if (transferModal && !transferModal.hidden) {
      if (closeModal) {
        closeModal(transferModal);
      } else {
        transferModal.hidden = true;
      }
    }
  }

  function updateTransferCountdownText() {
    if (!transferAcceptBtn) return;
    const rem = Math.max(0, Math.ceil((transferExpiresAtMs - Date.now()) / 1000));
    transferAcceptBtn.textContent = rem > 0 ? `Accept (${rem}s)` : "Accept";
    if (rem <= 0) {
      closeTransferPrompt();
    }
  }

  function handleTransferPrompt(pending) {
    if (!transferModal || isAdminRoute) {
      return;
    }
    const isForMe = Boolean(
      pending && (pending.for_me || (myClientIp && pending.target_ip === myClientIp))
    );
    if (!isForMe) {
      closeTransferPrompt();
      return;
    }
    transferExpiresAtMs = Date.now() + (pending.expires_in_s || 20) * 1000;
    if (activePromptTransferId !== pending.id) {
      activePromptTransferId = pending.id;
      if (transferModalDesc) {
        transferModalDesc.textContent = `${pending.from_ip || "Current Admin"} wants to transfer Admin rights to your device (${pending.target_ip}).`;
      }
      if (transferPassInput) {
        const needsPw = Boolean(pending.requires_password);
        transferPassInput.hidden = !needsPw;
        transferPassInput.required = needsPw;
        transferPassInput.value = "";
      }
      if (transferError) {
        transferError.hidden = true;
        transferError.textContent = "";
      }
      if (openModal) {
        openModal(transferModal);
      } else {
        transferModal.hidden = false;
      }
      clearInterval(transferCountdownTimer);
      transferCountdownTimer = setInterval(updateTransferCountdownText, 500);
    }
    updateTransferCountdownText();
  }

  async function submitTransferResponse(accept) {
    if (!transferAcceptBtn || !transferDeclineBtn) return;
    transferAcceptBtn.disabled = true;
    transferDeclineBtn.disabled = true;
    if (transferError) {
      transferError.hidden = true;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/transfer/respond`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          accept,
          password: transferPassInput && !transferPassInput.hidden ? transferPassInput.value : "",
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if ((resp.status === 403 || resp.status === 429) && transferError) {
          transferError.textContent = data.error || "Incorrect transfer password.";
          transferError.hidden = false;
          if (transferPassInput && !transferPassInput.hidden) {
            transferPassInput.focus();
          }
          return;
        }
        closeTransferPrompt();
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      closeTransferPrompt();
      if (data.accepted && data.is_admin) {
        setAdminStatus(true);
        showToast("Admin rights accepted");
      } else {
        showToast(data.message || "Admin transfer declined");
      }
    } catch (_) {
      showToast("Transfer request failed");
    } finally {
      transferAcceptBtn.disabled = false;
      transferDeclineBtn.disabled = false;
    }
  }

  if (transferAcceptForm) {
    transferAcceptForm.addEventListener("submit", (e) => {
      e.preventDefault();
      submitTransferResponse(true);
    });
  }
  if (transferDeclineBtn) {
    transferDeclineBtn.addEventListener("click", () => {
      submitTransferResponse(false);
    });
  }

  adminLogoutBtn.addEventListener("click", async () => {
    try {
      await fetch(`${basePath}/api/admin/logout`, { method: "POST" });
      stopPolling();
      const cfgResp = await fetch(`${basePath}/api/config`);
      if (cfgResp.ok) {
        renderAdminRoute(await cfgResp.json());
      }
    } catch (_) {
      showToast("Logout failed");
    }
  });

  return {
    applyRemoteConfig(config) {
      isCurrentAdmin = Boolean(config.is_admin);
      adminMode = config.admin_mode || "first";
      myClientIp = config.client_ip || "";
      adminBtn.href = `${basePath}/admin`;
      adminBtn.hidden = !isCurrentAdmin;
      adminPage.hidden = true;
      controlsEl.hidden = false;
    },
    setAdminStatus,
    handleTransferPrompt,
    renderAdminRoute,
    stopPolling,
    isModalOpen: () =>
      Boolean(transferModal && !transferModal.hidden) ||
      Boolean(inviteModal && !inviteModal.hidden),
    transferModalElement: transferModal,
    inviteModalElement: inviteModal,
    refreshIfOpen() {
      if (isAdminRoute && isCurrentAdmin) {
        loadAdminState({ includeLogs: activeAdminTab === "logs" });
      }
    },
  };
}
