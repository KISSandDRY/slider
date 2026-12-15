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
}) {
  const adminBtn = document.getElementById("admin-btn");
  const adminModal = document.getElementById("admin-modal");
  const adminPage = document.getElementById("admin-page");
  const adminPageHost = document.getElementById("admin-page-host");
  const adminModalHost = document.getElementById("admin-modal-host");
  const adminConsolePanel = document.getElementById("admin-console-panel");
  const adminBackLink = document.getElementById("admin-back-link");
  const adminDeniedBack = document.getElementById("admin-denied-back");
  const adminOpenFullLink = document.getElementById("admin-open-full-link");
  const adminLogoutBtn = document.getElementById("admin-logout-btn");
  const adminLoginCard = document.getElementById("admin-login-card");
  const adminLoginForm = document.getElementById("admin-login-form");
  const adminPassInput = document.getElementById("admin-pass-input");
  const adminLoginError = document.getElementById("admin-login-error");
  const adminDeniedCard = document.getElementById("admin-denied-card");
  const adminClientsListEl = document.getElementById("admin-clients-list");
  const adminClientFilterEl = document.getElementById("admin-client-filter");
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

  let adminPollTimer = null;
  let adminLastLogSeq = 0;
  let activeAdminTab = "status";
  let isCurrentAdmin = false;
  let adminMode = "first";
  let clientsMuted = false;
  let cachedClients = [];
  let cachedLogs = [];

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
      if (!isCurrentAdmin && !adminModal.hidden) {
        stopPolling();
        if (closeModal) {
          closeModal(adminModal);
        }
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

  function renderAdminState(data) {
    adminSummaryEl.textContent = `v${data.version || "?"} • ${data.profile || "?"} • ${data.backend || "?"} • ${data.admin_mode || "first"}`;
    adminRawEl.textContent = JSON.stringify(data, null, 2);
    adminStatusCardsEl.replaceChildren();
    clientsMuted = Boolean(data.clients_muted);

    if (adminMuteAllBtn) {
      adminMuteAllBtn.className = `mini-btn client-action-btn${clientsMuted ? " primary" : " warn"}`;
      adminMuteAllBtn.textContent = clientsMuted ? "Unmute All Clients" : "Mute All Clients";
      adminMuteAllBtn.setAttribute("aria-pressed", String(clientsMuted));
    }

    const overviewActions = document.createElement("div");
    overviewActions.className = "admin-toolbar-actions";

    const muteAllOverviewBtn = document.createElement("button");
    muteAllOverviewBtn.type = "button";
    muteAllOverviewBtn.className = `mini-btn client-action-btn${clientsMuted ? " primary" : " warn"}`;
    muteAllOverviewBtn.textContent = clientsMuted ? "Unmute All" : "Mute All";
    muteAllOverviewBtn.addEventListener("click", () => {
      const target = !clientsMuted;
      postAdmin(
        "clients/mute-all",
        { muted: target },
        target ? "All clients muted (view-only)" : "All clients unmuted"
      );
    });
    overviewActions.appendChild(muteAllOverviewBtn);

    if (data.lock_ip && data.authorized_ip) {
      const releaseLockBtn = document.createElement("button");
      releaseLockBtn.type = "button";
      releaseLockBtn.className = "mini-btn client-action-btn warn";
      releaseLockBtn.textContent = "Release IP lock";
      releaseLockBtn.addEventListener("click", () => {
        postAdmin("ip-lock/release", {}, "IP lock released");
      });
      overviewActions.appendChild(releaseLockBtn);
    }

    adminStatusCardsEl.appendChild(
      makeAdminSection(
        "Server Overview",
        makeKvGrid([
          ["Profile", data.profile],
          ["Backend", data.backend],
          ["Platform", data.platform],
          ["Admin Mode", data.admin_mode === "password" ? "Password" : "First Join"],
          ["Uptime", `${data.uptime_s ?? 0}s`],
          ["IP Lock", data.lock_ip ? data.authorized_ip || "Waiting" : "Disabled"],
          ["Audience Input", clientsMuted ? "Muted (view-only)" : "Active"],
          ["WS Clients", data.ws_clients ?? 0],
          ["SSE Clients", data.sse_subscribers ?? 0],
          ["Muted / Banned", `${data.muted_count ?? 0} / ${data.banned_count ?? 0}`],
          ["Log Lines", data.log_count ?? 0],
        ]),
        overviewActions
      )
    );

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
    adminStatusCardsEl.appendChild(makeAdminSection("Desktop & Mode State", makeKvGrid(winPairs)));

    if (data.hotspot) {
      adminStatusCardsEl.appendChild(
        makeAdminSection(
          "Hotspot",
          makeKvGrid([
            ["SSID", data.hotspot.ssid],
            ["Interface", data.hotspot.ap_iface],
            ["AP IP", data.hotspot.ap_ip],
            ["Passthrough", data.hotspot.passthrough ? "Yes" : "No"],
          ])
        )
      );
    }

    const clients = Array.isArray(data.clients) ? data.clients : [];
    cachedClients = clients;
    const clientsTabBtn = adminConsolePanel.querySelector('[data-admin-tab="clients"]');
    if (clientsTabBtn) {
      clientsTabBtn.textContent = `Clients (${clients.length})`;
    }
    renderFilteredClients();
  }

  function renderFilteredClients() {
    const statusFilter = adminClientFilterEl ? adminClientFilterEl.value : "all";
    const query = (adminClientSearchEl ? adminClientSearchEl.value : "").trim().toLowerCase();
    const filtered = cachedClients.filter((client) => {
      if (statusFilter === "muted" && !client.muted) {
        return false;
      }
      if (statusFilter === "banned" && !client.banned) {
        return false;
      }
      if (statusFilter === "active" && (client.muted || client.banned)) {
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
      card.className = "device-card";

      const topRow = document.createElement("div");
      topRow.className = "device-row";
      const ipEl = document.createElement("span");
      ipEl.className = "device-ip";
      ipEl.textContent = client.hostname ? `${client.hostname} (${client.ip})` : client.ip;

      const badges = document.createElement("div");
      badges.className = "device-badges";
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

      if (client.role === "client") {
        const actionsRow = document.createElement("div");
        actionsRow.className = "device-actions";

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
          makeAdminBtn.textContent = "Make Admin";
          makeAdminBtn.addEventListener("click", () => {
            postAdmin("transfer", { ip: client.ip }, `Admin transferred to ${client.ip}`, makeAdminBtn);
          });
          actionsRow.appendChild(makeAdminBtn);
        }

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

        card.appendChild(actionsRow);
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

  async function loadAdminState({ includeLogs = false } = {}) {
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
      if (!isAdminRoute && adminModal.hidden) {
        return;
      }
      loadAdminState({ includeLogs: activeAdminTab === "logs" });
    }, 2000);
  }

  function stopPolling() {
    clearInterval(adminPollTimer);
    adminPollTimer = null;
  }

  function mountAdminPanel(targetHost) {
    if (adminConsolePanel.parentElement !== targetHost) {
      targetHost.appendChild(adminConsolePanel);
    }
    setAdminTab(activeAdminTab);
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
    adminOpenFullLink.hidden = true;
    adminBackLink.href = `${basePath}/`;
    adminDeniedBack.href = `${basePath}/`;

    if (isCurrentAdmin) {
      adminLoginCard.hidden = true;
      adminDeniedCard.hidden = true;
      adminPageHost.hidden = false;
      adminLogoutBtn.hidden = adminMode !== "password";
      mountAdminPanel(adminPageHost);
      loadAdminState({ includeLogs: true });
      startAdminPolling();
      return;
    }

    stopPolling();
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

  adminBtn.addEventListener("click", () => {
    adminOpenFullLink.hidden = false;
    adminOpenFullLink.href = `${basePath}/admin`;
    mountAdminPanel(adminModalHost);
    openModal(adminModal, adminBtn);
    loadAdminState({ includeLogs: true });
    startAdminPolling();
  });
  adminRefreshBtn.addEventListener("click", () => loadAdminState({ includeLogs: true }));

  adminConsolePanel.querySelectorAll("[data-admin-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
      }
    });
  });

  if (adminClientFilterEl) {
    adminClientFilterEl.addEventListener("change", renderFilteredClients);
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

  if (adminMuteAllBtn) {
    adminMuteAllBtn.addEventListener("click", () => {
      const target = !clientsMuted;
      postAdmin(
        "clients/mute-all",
        { muted: target },
        target ? "All clients muted (view-only)" : "All clients unmuted"
      );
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

  adminLogoutBtn.addEventListener("click", async () => {
    try {
      await fetch(`${basePath}/api/admin/logout`, { method: "POST" });
    } catch (_) {}
    stopPolling();
    const cfgResp = await fetch(`${basePath}/api/config`);
    if (cfgResp.ok) {
      renderAdminRoute(await cfgResp.json());
    }
  });

  return {
    applyRemoteConfig(config) {
      isCurrentAdmin = Boolean(config.is_admin);
      adminMode = config.admin_mode || "first";
      adminBtn.hidden = !isCurrentAdmin;
      adminPage.hidden = true;
      controlsEl.hidden = false;
    },
    setAdminStatus,
    renderAdminRoute,
    stopPolling,
    isModalOpen: () => !adminModal.hidden,
    modalElement: adminModal,
    refreshIfOpen() {
      if ((isAdminRoute && isCurrentAdmin) || !adminModal.hidden) {
        loadAdminState({ includeLogs: activeAdminTab === "logs" });
      }
    },
  };
}
