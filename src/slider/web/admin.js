// Admin Console UI: /admin auth route, status/clients/logs tabs, transfers, and QR invite

import {
  FILTER_CONFLICTS,
  renderFilteredClients,
  renderTrustedDevices,
  syncClientFilterButtons,
} from "./admin_clients.js";
import {
  MAX_WEB_LOG_WINDOW,
  appendLogsIncremental,
  prependLogsWithAnchor,
  renderFilteredLogs,
} from "./admin_logs.js";
import {
  buildStatusSections,
  syncJoinPolicyUi,
  syncModeSwitchUi,
  updateStatusCardsInPlace,
} from "./admin_status.js";

const ADMIN_TAB_KEY = "slider_admin_tab";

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
  const adminLoginSubmitBtn = document.getElementById("admin-login-submit");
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
  const adminLogsCountEl = document.getElementById("admin-logs-count");
  const adminLogsOlderBtn = document.getElementById("admin-logs-older-btn");
  const adminLogsTopBtn = document.getElementById("admin-logs-top-btn");
  const adminLogsNewerBtn = document.getElementById("admin-logs-newer-btn");
  const adminLogsLiveBtn = document.getElementById("admin-logs-live-btn");
  const adminLogsFeedEl = document.getElementById("admin-logs-feed");
  const adminSummaryEl = document.getElementById("admin-status-summary");
  const adminStatusCardsEl = document.getElementById("admin-status-cards");
  const adminRawEl = document.getElementById("admin-raw");
  const adminRawWrapEl = adminRawEl ? adminRawEl.closest("details") : null;
  const adminRefreshBtn = document.getElementById("admin-refresh-btn");
  const adminInviteBtn = document.getElementById("admin-invite-btn");
  const adminModeSwitchEl = document.getElementById("admin-mode-switch");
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
  let adminLogGeneration = -1;
  let adminLogTotalCount = 0;
  let adminLogHasOlder = false;
  let adminLogHasNewer = false;
  let adminLogLoading = false;
  let logRequestSeq = 0;
  let logAbortController = null;
  let suppressLogScroll = false;
  let logSearchPending = false;
  let logSearchDebounce = null;
  let stateRequestSeq = 0;
  let lastAdminStateData = null;
  let activeAdminTab = "status";
  let isCurrentAdmin = false;
  let adminMode = "first";
  let myClientIp = "";
  let clientsMuted = false;
  let currentMode = "";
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
      if (onAdminAuthChange) {
        onAdminAuthChange(false);
      }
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
        stateRequestSeq += 1;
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

  function refreshClientsView() {
    renderFilteredClients({
      listEl: adminClientsListEl,
      searchEl: adminClientSearchEl,
      clients: cachedClients,
      activeFilters: activeClientFilters,
      pendingTransferState,
      adminMode,
      trustStoreEnabled,
      postAdmin,
    });
  }

  function updateLogsMetaBar() {
    if (adminLogsCountEl) {
      const shown = cachedLogs.length;
      const total = Math.max(shown, adminLogTotalCount);
      const qActive = Boolean((adminLogSearchEl.value || "").trim());
      if (total === 0 && shown === 0) {
        adminLogsCountEl.textContent = "0 logs";
      } else if (qActive) {
        adminLogsCountEl.textContent = `Showing ${shown} matches (${total} total logs)`;
      } else if (adminLogHasNewer) {
        adminLogsCountEl.textContent = `History window: ${shown} of ${total} logs`;
      } else {
        adminLogsCountEl.textContent = `Showing ${shown} of ${total} logs`;
      }
    }
    if (adminLogsOlderBtn) {
      adminLogsOlderBtn.hidden = !adminLogHasOlder;
      adminLogsOlderBtn.disabled = adminLogLoading;
    }
    if (adminLogsTopBtn) {
      adminLogsTopBtn.hidden = !adminLogHasOlder;
      adminLogsTopBtn.disabled = adminLogLoading;
    }
    if (adminLogsNewerBtn) {
      adminLogsNewerBtn.hidden = !adminLogHasNewer;
      adminLogsNewerBtn.disabled = adminLogLoading;
    }
    if (adminLogsLiveBtn) {
      adminLogsLiveBtn.hidden = !adminLogHasNewer;
      adminLogsLiveBtn.disabled = adminLogLoading;
    }
  }

  function withSuppressedLogScroll(fn) {
    suppressLogScroll = true;
    try {
      fn();
    } finally {
      requestAnimationFrame(() => {
        suppressLogScroll = false;
      });
    }
  }

  function refreshLogsView() {
    renderFilteredLogs({
      feedEl: adminLogsFeedEl,
      searchEl: adminLogSearchEl,
      logs: cachedLogs,
    });
    updateLogsMetaBar();
  }

  function renderAdminState(data) {
    lastAdminStateData = data;
    adminSummaryEl.textContent = `v${data.version_full || data.version || "?"} • ${data.mode || "?"} • ${data.backend || "?"} • ${data.admin_mode || "first"}`;
    if (adminRawEl && (!adminRawWrapEl || adminRawWrapEl.open)) {
      adminRawEl.textContent = JSON.stringify(data, null, 2);
    }
    clientsMuted = Boolean(data.clients_muted);
    currentMode = data.mode || "";
    currentJoinPolicy = data.join_policy || "allow";
    trustStoreEnabled = Boolean(data.trust_store_enabled);
    cachedTrustedDevices = Array.isArray(data.trusted_devices) ? data.trusted_devices : [];
    pendingTransferState = data.pending_transfer || null;
    syncModeSwitchUi(adminModeSwitchEl, data.available_modes, currentMode);
    syncJoinPolicyUi(adminJoinPolicyEl, currentJoinPolicy);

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

    const sections = buildStatusSections(data, {
      clientsMuted,
      currentJoinPolicy,
      trustStoreEnabled,
      trustedCount: cachedTrustedDevices.length,
      onToggleMuteAll: (btn) => toggleMuteAll(btn),
      onReleaseIpLock: () => postAdmin("ip-lock/release", {}, "IP lock released"),
      onJumpToTrusted: () => {
        setAdminTab("clients");
        if (adminTrustedSection) {
          const reduced =
            window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
          requestAnimationFrame(() => {
            adminTrustedSection.scrollIntoView({
              behavior: reduced ? "auto" : "smooth",
              block: "start",
            });
          });
        }
      },
    });
    lastStatusLayoutKey = updateStatusCardsInPlace(
      adminStatusCardsEl,
      sections,
      lastStatusLayoutKey
    );

    cachedClients = Array.isArray(data.clients) ? data.clients : [];
    const clientsTabBtn = adminConsolePanel.querySelector('[data-admin-tab="clients"]');
    if (clientsTabBtn) {
      clientsTabBtn.textContent = `Clients (${cachedClients.length})`;
    }
    refreshClientsView();
    lastTrustedSig = renderTrustedDevices({
      sectionEl: adminTrustedSection,
      titleEl: adminTrustedTitle,
      statusEl: adminTrustedStatus,
      formEl: trustMacForm,
      listEl: adminTrustedList,
      trustStoreEnabled,
      trustedDevices: cachedTrustedDevices,
      lastTrustedSig,
      postAdmin,
    });
  }

  async function loadAdminLogs({ reset = false, before = 0, after = 0, fromStart = false } = {}) {
    const isLivePoll = !reset && !fromStart && before === 0 && after === 0;
    if (isLivePoll && (adminLogLoading || adminLogHasNewer || logSearchPending)) {
      return;
    }
    if (adminLogLoading && (before > 0 || after > 0)) {
      return;
    }
    if (reset || fromStart) {
      clearTimeout(logSearchDebounce);
      logSearchPending = false;
      if (logAbortController) {
        logAbortController.abort();
      }
      adminLastLogSeq = 0;
      cachedLogs = [];
      adminLogHasOlder = false;
      adminLogHasNewer = false;
    }
    const reqSeq = ++logRequestSeq;
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    logAbortController = controller;
    adminLogLoading = true;
    updateLogsMetaBar();
    try {
      const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
      const queryText = encodeURIComponent((adminLogSearchEl.value || "").trim());
      const useFromStart = fromStart || after > 0;
      const sinceParam = after > 0 ? after : reset || fromStart || before > 0 ? 0 : adminLastLogSeq;
      const url =
        `${basePath}/api/admin/logs?since=${sinceParam}&before=${before}` +
        `&from_start=${useFromStart ? "1" : "0"}&level=${level}&q=${queryText}&limit=250`;
      const fetchOpts = controller ? { signal: controller.signal } : undefined;
      const resp = await fetch(url, fetchOpts);
      if (reqSeq !== logRequestSeq) {
        return;
      }
      const data = await resp.json().catch(() => ({}));
      if (reqSeq !== logRequestSeq) {
        return;
      }
      if (!resp.ok) {
        if (resp.status === 403) {
          setAdminStatus(false);
          showToast(data.error || "Admin session expired");
          return;
        }
        if (reset || fromStart) {
          adminLogsFeedEl.textContent = data.error || `HTTP ${resp.status}`;
        }
        return;
      }

      const gen = typeof data.generation === "number" ? data.generation : adminLogGeneration;
      if (!reset && !fromStart && adminLogGeneration >= 0 && gen !== adminLogGeneration) {
        adminLogGeneration = gen;
        adminLogLoading = false;
        return await loadAdminLogs({ reset: true });
      }
      adminLogGeneration = gen;
      if (typeof data.latest_seq === "number") {
        adminLastLogSeq = Math.max(adminLastLogSeq, data.latest_seq);
      }
      if (typeof data.total_count === "number") {
        adminLogTotalCount = data.total_count;
      }

      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (before > 0) {
        adminLogHasOlder = Boolean(data.has_older);
        if (entries.length > 0) {
          const oldestSeq = cachedLogs.length ? Number(cachedLogs[0].seq || 0) : Infinity;
          const older = entries.filter((e) => Number(e.seq || 0) < oldestSeq);
          if (older.length > 0) {
            cachedLogs = [...older, ...cachedLogs];
            if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
              cachedLogs = cachedLogs.slice(0, MAX_WEB_LOG_WINDOW);
              adminLogHasNewer = true;
            }
            withSuppressedLogScroll(() => {
              if (!(adminLogSearchEl.value || "").trim()) {
                const trimmed = prependLogsWithAnchor({
                  feedEl: adminLogsFeedEl,
                  olderEntries: older,
                  maxDomNodes: MAX_WEB_LOG_WINDOW,
                });
                if (trimmed > 0) {
                  adminLogHasNewer = true;
                }
              } else {
                refreshLogsView();
              }
            });
          }
        }
        updateLogsMetaBar();
      } else if (after > 0) {
        adminLogHasNewer = Boolean(data.has_newer);
        if (entries.length > 0) {
          const newestSeq = cachedLogs.length ? Number(cachedLogs[cachedLogs.length - 1].seq || 0) : 0;
          const newer = entries.filter((e) => Number(e.seq || 0) > newestSeq);
          if (newer.length > 0) {
            cachedLogs.push(...newer);
            if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
              cachedLogs = cachedLogs.slice(-MAX_WEB_LOG_WINDOW);
              adminLogHasOlder = true;
            }
            withSuppressedLogScroll(() => {
              if (!(adminLogSearchEl.value || "").trim()) {
                const trimmed = appendLogsIncremental({
                  feedEl: adminLogsFeedEl,
                  newEntries: newer,
                  maxDomNodes: MAX_WEB_LOG_WINDOW,
                  autoScroll: false,
                });
                if (trimmed > 0) {
                  adminLogHasOlder = true;
                }
              } else {
                refreshLogsView();
              }
              adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
            });
          }
        }
        updateLogsMetaBar();
      } else if (fromStart) {
        cachedLogs = entries;
        adminLogHasOlder = Boolean(data.has_older);
        adminLogHasNewer = Boolean(data.has_newer);
        withSuppressedLogScroll(() => {
          refreshLogsView();
          adminLogsFeedEl.scrollTop = 0;
        });
      } else if (reset) {
        cachedLogs = entries.slice(-MAX_WEB_LOG_WINDOW);
        adminLogHasOlder = Boolean(data.has_older);
        adminLogHasNewer = false;
        withSuppressedLogScroll(() => {
          refreshLogsView();
          adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
        });
      } else {
        if (entries.length > 0) {
          const prevMaxSeq = cachedLogs.length ? Number(cachedLogs[cachedLogs.length - 1].seq || 0) : 0;
          const fresh = entries.filter((e) => Number(e.seq || 0) > prevMaxSeq);
          if (fresh.length > 0) {
            cachedLogs.push(...fresh);
            if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
              cachedLogs = cachedLogs.slice(-MAX_WEB_LOG_WINDOW);
              adminLogHasOlder = true;
            }
            withSuppressedLogScroll(() => {
              if (!(adminLogSearchEl.value || "").trim()) {
                appendLogsIncremental({
                  feedEl: adminLogsFeedEl,
                  newEntries: fresh,
                  maxDomNodes: MAX_WEB_LOG_WINDOW,
                });
              } else {
                refreshLogsView();
              }
            });
          }
        }
        updateLogsMetaBar();
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      if (reqSeq === logRequestSeq && (reset || fromStart)) {
        adminLogsFeedEl.textContent = "Failed to load logs.";
      }
    } finally {
      if (reqSeq === logRequestSeq) {
        adminLogLoading = false;
        if (logAbortController === controller) {
          logAbortController = null;
        }
        updateLogsMetaBar();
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
    const reqSeq = ++stateRequestSeq;
    if (!adminStatusCardsEl.children.length) {
      adminStatusCardsEl.textContent = "Loading...";
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/state`);
      const data = await resp.json().catch(() => ({}));
      if (reqSeq !== stateRequestSeq) {
        return;
      }
      if (!resp.ok) {
        if (resp.status === 403) {
          setAdminStatus(false);
          showToast(data.error || "Admin access revoked");
          return;
        }
        if (!adminStatusCardsEl.children.length) {
          adminStatusCardsEl.textContent = data.error || `HTTP ${resp.status}`;
          if (adminRawEl) {
            adminRawEl.textContent = "";
          }
        } else {
          showToast(data.error || `HTTP ${resp.status}`);
        }
        return;
      }
      renderAdminState(data);
    } catch (_) {
      if (!adminStatusCardsEl.children.length) {
        adminStatusCardsEl.textContent = "Failed to fetch admin telemetry.";
      } else {
        showToast("Connection hiccup — retrying…");
      }
    } finally {
      adminPollInFlight = false;
    }
    if (isCurrentAdmin && (includeLogs || activeAdminTab === "logs")) {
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

  if (adminRawWrapEl && adminRawEl) {
    adminRawWrapEl.addEventListener("toggle", () => {
      if (adminRawWrapEl.open && lastAdminStateData) {
        adminRawEl.textContent = JSON.stringify(lastAdminStateData, null, 2);
      }
    });
  }

  adminRefreshBtn.addEventListener("click", () => loadAdminState({ includeLogs: true }));

  const adminTabButtons = Array.from(adminConsolePanel.querySelectorAll("[data-admin-tab]"));
  adminTabButtons.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
      }
    });
    btn.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
        return;
      }
      e.preventDefault();
      let nextIdx = idx;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % adminTabButtons.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + adminTabButtons.length) % adminTabButtons.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = adminTabButtons.length - 1;
      const targetBtn = adminTabButtons[nextIdx];
      const tab = targetBtn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
        targetBtn.focus();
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
        syncClientFilterButtons(adminClientFiltersEl, activeClientFilters);
        refreshClientsView();
      });
    });
  }
  if (adminClientSearchEl) {
    adminClientSearchEl.addEventListener("input", refreshClientsView);
  }
  adminLogLevelEl.addEventListener("change", () => loadAdminLogs({ reset: true }));
  adminLogSearchEl.addEventListener("input", () => {
    logSearchPending = true;
    refreshLogsView();
    clearTimeout(logSearchDebounce);
    logSearchDebounce = setTimeout(() => {
      logSearchPending = false;
      loadAdminLogs({ reset: true });
    }, 200);
  });
  adminLogsExportBtn.addEventListener("click", () => {
    const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
    const q = encodeURIComponent((adminLogSearchEl.value || "").trim());
    const link = document.createElement("a");
    link.href = `${basePath}/api/admin/logs/export?level=${level}&q=${q}`;
    link.download = `slider-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  });
  if (adminLogsOlderBtn) {
    adminLogsOlderBtn.addEventListener("click", () => {
      if (adminLogHasOlder && cachedLogs.length > 0) {
        loadAdminLogs({ before: Number(cachedLogs[0].seq || 0) });
      }
    });
  }
  if (adminLogsTopBtn) {
    adminLogsTopBtn.addEventListener("click", () => loadAdminLogs({ fromStart: true }));
  }
  if (adminLogsNewerBtn) {
    adminLogsNewerBtn.addEventListener("click", () => {
      if (adminLogHasNewer && cachedLogs.length > 0) {
        const newestSeq = Number(cachedLogs[cachedLogs.length - 1].seq || 0);
        if (newestSeq > 0) {
          loadAdminLogs({ after: newestSeq });
        }
      }
    });
  }
  if (adminLogsLiveBtn) {
    adminLogsLiveBtn.addEventListener("click", () => loadAdminLogs({ reset: true }));
  }
  if (adminLogsFeedEl) {
    adminLogsFeedEl.addEventListener(
      "scroll",
      () => {
        if (suppressLogScroll || logSearchPending || adminLogLoading) {
          return;
        }
        if (adminLogsFeedEl.scrollTop <= 24 && adminLogHasOlder && cachedLogs.length > 0) {
          loadAdminLogs({ before: Number(cachedLogs[0].seq || 0) });
        }
      },
      { passive: true }
    );
  }

  adminLogsClearBtn.addEventListener("click", async () => {
    clearTimeout(logSearchDebounce);
    logSearchPending = false;
    logRequestSeq += 1;
    if (logAbortController) {
      logAbortController.abort();
      logAbortController = null;
    }
    adminLogLoading = false;
    try {
      const resp = await fetch(`${basePath}/api/admin/logs/clear`, { method: "POST" });
      if (resp.ok) {
        adminLastLogSeq = 0;
        adminLogTotalCount = 0;
        adminLogHasOlder = false;
        adminLogHasNewer = false;
        cachedLogs = [];
        refreshLogsView();
      } else {
        const data = await resp.json().catch(() => ({}));
        showToast(data.error || `HTTP ${resp.status}`);
      }
    } catch (_) {
      showToast("Failed to clear logs");
    }
  });

  if (adminModeSwitchEl) {
    adminModeSwitchEl.querySelectorAll("[data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-mode");
        if (!target || target === currentMode) {
          return;
        }
        postAdmin("mode", { mode: target }, `Switched mode to ${target}`, btn);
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
          showToast("Invite URL copied");
        } else {
          inviteUrlInput.focus();
          inviteUrlInput.setSelectionRange(0, val.length);
          const ok = typeof document.execCommand === "function" && document.execCommand("copy");
          showToast(ok ? "Invite URL copied" : "Select & copy URL");
        }
      } catch (_) {
        inviteUrlInput.focus();
        inviteUrlInput.setSelectionRange(0, val.length);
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
    if (adminLoginSubmitBtn) {
      adminLoginSubmitBtn.disabled = true;
    }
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
      } else {
        adminLoginError.textContent = `Logged in, but failed to load config (HTTP ${cfgResp.status})`;
        adminLoginError.hidden = false;
      }
    } catch (_) {
      adminLoginError.textContent = "Connection lost";
      adminLoginError.hidden = false;
    } finally {
      if (adminLoginSubmitBtn) {
        adminLoginSubmitBtn.disabled = false;
      }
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
    adminLogoutBtn.disabled = true;
    try {
      const resp = await fetch(`${basePath}/api/admin/logout`, { method: "POST" });
      if (!resp.ok) {
        showToast(`Logout failed (HTTP ${resp.status})`);
        return;
      }
      stopPolling();
      if (onAdminAuthChange) {
        onAdminAuthChange(false);
      }
      const cfgResp = await fetch(`${basePath}/api/config`);
      if (cfgResp.ok) {
        renderAdminRoute(await cfgResp.json());
      } else {
        setAdminStatus(false);
      }
    } catch (_) {
      showToast("Logout failed");
    } finally {
      adminLogoutBtn.disabled = false;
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
    closeTransferPrompt,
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
