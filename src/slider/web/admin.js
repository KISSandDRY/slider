// Admin Console coordinator: /admin auth route, status/clients/logs tabs, and policy controls

import {
  FILTER_CONFLICTS,
  renderFilteredClients,
  renderTrustedDevices,
  syncClientFilterButtons,
  syncTrustDevicePicker,
} from "./admin_clients.js";
import { createAdminLogPanelController } from "./admin_log_panel.js";
import { createAdminModalsController } from "./admin_modals.js";
import {
  buildStatusSections,
  syncJoinPolicyUi,
  syncModeSwitchUi,
  updateStatusCardsInPlace,
} from "./admin_status.js";
import {
  bindSearchClear,
  bindTablistKeyboard,
  enhanceSelectDropdown,
  safeStorageGet,
  safeStorageSet,
  syncRovingTabindex,
} from "./dom_utils.js";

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
  const checkAdminRoute =
    typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);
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
  const adminClientSearchClearBtn = document.getElementById("admin-client-search-clear");
  const adminMuteAllBtn = document.getElementById("admin-mute-all-btn");
  const adminSummaryEl = document.getElementById("admin-status-summary");
  const adminStatusCardsEl = document.getElementById("admin-status-cards");
  const adminRawEl = document.getElementById("admin-raw");
  const adminRawWrapEl = adminRawEl ? adminRawEl.closest("details") : null;
  const adminRefreshBtn = document.getElementById("admin-refresh-btn");
  const adminModeSwitchEl = document.getElementById("admin-mode-switch");
  const adminMonitorRowEl = document.getElementById("admin-monitor-row");
  const adminMonitorSelectEl = document.getElementById("admin-monitor-select");
  const adminMonitorDropdown = enhanceSelectDropdown(adminMonitorSelectEl);
  const adminRehearsalToggleBtn = document.getElementById("admin-rehearsal-toggle");
  const adminHandoffToggleBtn = document.getElementById("admin-handoff-toggle");
  const adminQaToggleBtn = document.getElementById("admin-qa-toggle");
  const adminQaModToggleBtn = document.getElementById("admin-qa-mod-toggle");
  const adminReactionsToggleBtn = document.getElementById("admin-reactions-toggle");
  const adminPaintToggleBtn = document.getElementById("admin-paint-toggle");
  const adminAudioStreamToggleBtn = document.getElementById("admin-audio-stream-toggle");
  const adminRemoteFpsPill = document.getElementById("admin-remote-fps-pill");
  const adminPresToolsCard = document.getElementById("admin-pres-tools-card");
  const adminRemoteToolsCard = document.getElementById("admin-remote-tools-card");
  const adminClipboardToggleBtn = document.getElementById("admin-clipboard-toggle");
  const adminMdnsToggleBtn = document.getElementById("admin-mdns-toggle");
  const adminModDelegateToggleBtn = document.getElementById("admin-mod-delegate-toggle");
  const adminPrivacyAudioBtn = document.getElementById("admin-privacy-audio-btn");
  const adminPrivacyDndBtn = document.getElementById("admin-privacy-dnd-btn");
  const adminClearAllPaintsBtn = document.getElementById("admin-clear-all-paints-btn");
  const adminPinToggleBtn = document.getElementById("admin-pin-toggle");
  const adminRotateTokenBtn = document.getElementById("admin-rotate-token-btn");
  const adminRotateKickToggle = document.getElementById("admin-rotate-kick-toggle");
  let rotateKickGuests = false;
  const adminOneUseInviteBtn = document.getElementById("admin-oneuse-invite-btn");
  const adminReportsCard = document.getElementById("admin-reports-card");
  const adminReportsSummary = document.getElementById("admin-reports-summary");
  const adminOpenReportBtn = document.getElementById("admin-open-report-btn");
  const reportExportModal = document.getElementById("report-export-modal");
  const reportScopeSeg = document.getElementById("report-scope-seg");
  const reportFormatSeg = document.getElementById("report-format-seg");
  const reportExportHintEl = document.getElementById("report-export-hint");
  const adminReportRedactBtn = document.getElementById("admin-report-redact-toggle");
  const reportDownloadBtn = document.getElementById("report-download-btn");
  const adminExportDebugZipLink = document.getElementById("admin-export-debug-zip");
  const adminAboutVersionEl = document.getElementById("admin-about-version");
  const adminAboutDetailsEl = document.getElementById("admin-about-details");
  const adminPurgeNowBtn = document.getElementById("admin-purge-now-btn");
  const adminQaPendingSection = document.getElementById("admin-qa-pending-section");
  const adminQaPendingTitle = document.getElementById("admin-qa-pending-title");
  const adminQaPendingList = document.getElementById("admin-qa-pending-list");
  const adminJoinPolicyEl = document.getElementById("admin-join-policy");
  const adminTrustedSection = document.getElementById("admin-trusted-section");
  const adminTrustedTitle = document.getElementById("admin-trusted-title");
  const adminTrustedStatus = document.getElementById("admin-trusted-status");
  const trustMacForm = document.getElementById("trust-mac-form");
  const trustDeviceSelect = document.getElementById("trust-device-select");
  const trustDeviceDropdown = enhanceSelectDropdown(trustDeviceSelect);
  const trustMacInput = document.getElementById("trust-mac-input");
  const trustLabelInput = document.getElementById("trust-label-input");
  const trustMacSubmit = document.getElementById("trust-mac-submit");
  const adminTrustedList = document.getElementById("admin-trusted-list");

  let adminPollTimer = null;
  let stateRequestSeq = 0;
  let lastAdminStateData = null;
  let activeAdminTab = "status";
  let isCurrentAdmin = false;
  let adminMode = "first";
  let myClientIp = "";
  let clientsMuted = false;
  let currentMode = "";
  let currentJoinPolicy = "allow";
  let currentRehearsalEnabled = false;
  let currentHandoffEnabled = false;
  let currentQaEnabled = false;
  let currentQaModEnabled = false;
  let currentReactionsEnabled = false;
  let currentClientPaintEnabled = false;
  let currentAudioStreamEnabled = false;
  let currentClipboardEnabled = false;
  let currentMdnsActive = true;
  let currentModDelegated = true;
  let currentPrivacyAudio = false;
  let currentPrivacyDnd = false;
  let currentPinEnabled = false;
  let reportRedactPii = true;
  let reportScope = "combined";
  let reportFormat = "md";
  let lastPendingQaSig = "";
  let trustStoreEnabled = true;
  let cachedTrustedDevices = [];
  let pendingTransferState = null;
  let lastOutcomeKey = "";
  let cachedClients = [];
  let lastStatusLayoutKey = "";
  let lastTrustedSig = "";
  let adminPollInFlight = false;
  const activeClientFilters = new Set();

  const savedTab = safeStorageGet(typeof sessionStorage !== "undefined" ? sessionStorage : null, ADMIN_TAB_KEY);
  if (savedTab && ["status", "clients", "logs", "about"].includes(savedTab)) {
    activeAdminTab = savedTab;
  }

  function clearSensitiveAdminDom() {
    lastAdminStateData = null;
    cachedClients = [];
    cachedTrustedDevices = [];
    lastStatusLayoutKey = "";
    lastTrustedSig = "";
    if (adminStatusCardsEl) adminStatusCardsEl.replaceChildren();
    if (adminClientsListEl) adminClientsListEl.replaceChildren();
    if (adminTrustedList) adminTrustedList.replaceChildren();
    if (adminRawEl) adminRawEl.textContent = "";
    if (reportExportModal && !reportExportModal.hidden) {
      if (closeModal) {
        closeModal(reportExportModal, { fromPopstate: true });
      } else {
        reportExportModal.hidden = true;
      }
    }
    if (adminLoginError) {
      adminLoginError.hidden = true;
      adminLoginError.textContent = "";
    }
  }

  function setAdminStatus(isAdmin) {
    const next = Boolean(isAdmin);
    if (next === isCurrentAdmin) {
      return;
    }
    isCurrentAdmin = next;
    if (!checkAdminRoute()) {
      adminBtn.hidden = !isCurrentAdmin;
      if (isCurrentAdmin) {
        adminBtn.href = `${basePath}/admin`;
      }
    } else if (!isCurrentAdmin) {
      stopPolling();
      modals.closeAllAdminModals();
      logPanel.resetSession();
      clearSensitiveAdminDom();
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

  const modals = createAdminModalsController({
    basePath,
    isAdminRoute: checkAdminRoute,
    isAdmin: () => isCurrentAdmin,
    openModal,
    closeModal,
    showToast,
    postAdmin,
    onAdminAccepted: () => setAdminStatus(true),
    getMyClientIp: () => myClientIp,
  });

  const logPanel = createAdminLogPanelController({
    basePath,
    showToast,
    onAuthRevoked: () => setAdminStatus(false),
    confirmAction: modals.confirmAction,
  });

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
      confirmAction: modals.confirmAction,
    });
  }

  function renderAdminPendingQa(qaData) {
    if (!adminQaPendingSection || !adminQaPendingList) {
      return;
    }
    const items = Array.isArray(qaData && qaData.items)
      ? qaData.items.filter((it) => it && it.status === "pending")
      : [];
    adminQaPendingSection.hidden = items.length === 0;
    if (adminQaPendingTitle) {
      adminQaPendingTitle.textContent = `Pending Q&A Moderation (${items.length})`;
    }
    const sig = items.map((it) => `${it.id}:${it.text}:${it.author}`).join("\n");
    if (sig === lastPendingQaSig) {
      return;
    }
    lastPendingQaSig = sig;
    const frag = document.createDocumentFragment();
    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "device-card";
      const txt = document.createElement("div");
      txt.className = "device-ip";
      txt.textContent = item.text;
      const meta = document.createElement("div");
      meta.className = "device-meta";
      meta.textContent = `From ${item.author || "Audience"}`;
      const row = document.createElement("div");
      row.className = "device-actions";
      const approveBtn = document.createElement("button");
      approveBtn.type = "button";
      approveBtn.className = "mini-btn client-action-btn primary";
      approveBtn.textContent = "✓ Approve";
      approveBtn.addEventListener("click", () =>
        postAdmin("qa/update", { id: item.id, action: "approve" }, "Question approved", approveBtn)
      );
      const declineBtn = document.createElement("button");
      declineBtn.type = "button";
      declineBtn.className = "mini-btn client-action-btn danger";
      declineBtn.textContent = "✕ Decline";
      declineBtn.addEventListener("click", () =>
        postAdmin("qa/update", { id: item.id, action: "decline" }, "Question declined", declineBtn)
      );
      row.append(approveBtn, declineBtn);
      card.append(txt, meta, row);
      frag.appendChild(card);
    });
    adminQaPendingList.replaceChildren(frag);
  }

  let lastAdminMonitorSig = "";

  async function refreshAdminMonitors(selectedMonitor) {
    if (!adminMonitorRowEl || !adminMonitorSelectEl) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/monitors`);
      if (!resp.ok) {
        adminMonitorRowEl.hidden = true;
        return;
      }
      const data = await resp.json();
      const list = Array.isArray(data.monitors) ? data.monitors : [];
      adminMonitorRowEl.hidden = list.length <= 1;
      const sig = list.map((m) => `${m.id}:${m.label}`).join("|");
      if (sig !== lastAdminMonitorSig) {
        lastAdminMonitorSig = sig;
        const frag = document.createDocumentFragment();
        list.forEach((m) => {
          const opt = document.createElement("option");
          opt.value = m.id;
          opt.textContent = m.label || m.id;
          frag.appendChild(opt);
        });
        adminMonitorSelectEl.replaceChildren(frag);
      }
      adminMonitorSelectEl.value = selectedMonitor || data.selected || "auto";
      adminMonitorDropdown.sync();
    } catch (_) {}
  }

  if (adminMonitorSelectEl) {
    adminMonitorSelectEl.addEventListener("change", async () => {
      const mon = adminMonitorSelectEl.value || "auto";
      try {
        const resp = await fetch(`${basePath}/api/monitor`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ monitor: mon }),
        });
        if (resp.ok) {
          showToast(`Display monitor set to ${mon}`);
          loadAdminState();
        }
      } catch (_) {}
    });
  }

  function renderAdminState(data) {
    lastAdminStateData = data;
    const onlineCnt =
      typeof data.online_client_count === "number"
        ? data.online_client_count
        : (Array.isArray(data.clients) ? data.clients : []).filter(
            (c) => c && c.online && c.role !== "host"
          ).length;
    adminSummaryEl.textContent = `${data.mode || "?"} • ${onlineCnt} online • ${data.admin_mode || "first"}`;
    if (adminAboutVersionEl) {
      adminAboutVersionEl.textContent = `Slider v${data.version_full || data.version || "?"}`;
    }
    if (adminAboutDetailsEl) {
      const details = [
        `Backend: ${data.backend || "?"}`,
        `Platform: ${data.platform || "?"}`,
        `Window Source: ${data.window_source || "auto"}`,
        `Clients: ${onlineCnt} online (${data.ws_clients || 0} WS, ${data.sse_subscribers || 0} SSE)`,
      ];
      adminAboutDetailsEl.textContent = details.join(" • ");
    }
    if (adminRawEl && (!adminRawWrapEl || adminRawWrapEl.open)) {
      adminRawEl.textContent = JSON.stringify(data, null, 2);
    }
    updateReportsAvailability(data);
    clientsMuted = Boolean(data.clients_muted);
    currentMode = data.mode || "";
    currentJoinPolicy = data.join_policy || "allow";
    trustStoreEnabled = Boolean(data.trust_store_enabled);
    cachedTrustedDevices = Array.isArray(data.trusted_devices) ? data.trusted_devices : [];
    pendingTransferState = data.pending_transfer || null;
    syncModeSwitchUi(adminModeSwitchEl, data.available_modes, currentMode);
    syncJoinPolicyUi(adminJoinPolicyEl, currentJoinPolicy);
    refreshAdminMonitors(data.selected_monitor);
    currentRehearsalEnabled = Boolean(data.rehearsal && data.rehearsal.enabled);
    currentHandoffEnabled = Boolean(
      data.stage_handoff_enabled || (data.stage_handoff && data.stage_handoff.enabled)
    );
    currentQaEnabled = Boolean(data.qa && data.qa.enabled);
    currentQaModEnabled = Boolean(data.qa && data.qa.moderation_required);
    currentReactionsEnabled = Boolean(data.reactions_enabled);
    currentClientPaintEnabled = Boolean(data.client_paint_enabled);
    currentAudioStreamEnabled = Boolean(data.remote_audio && data.remote_audio.enabled);
    currentClipboardEnabled = Boolean(data.clipboard_enabled);

    if (adminPresToolsCard) {
      adminPresToolsCard.hidden = currentMode !== "presentation";
    }
    if (adminRemoteToolsCard) {
      adminRemoteToolsCard.hidden = currentMode !== "remote";
    }
    if (adminRemoteFpsPill) {
      const fpsVal =
        data.telemetry && data.telemetry.encode_ms && typeof data.telemetry.encode_ms.fps === "number"
          ? data.telemetry.encode_ms.fps
          : 0;
      adminRemoteFpsPill.textContent = `${fpsVal.toFixed(1)} FPS`;
    }
    if (adminHandoffToggleBtn) {
      adminHandoffToggleBtn.textContent = currentHandoffEnabled ? "Stage Handoff: On" : "Stage Handoff: Off";
      adminHandoffToggleBtn.classList.toggle("primary", currentHandoffEnabled);
      adminHandoffToggleBtn.setAttribute("aria-pressed", String(currentHandoffEnabled));
    }
    if (adminAudioStreamToggleBtn) {
      const audioAvail = Boolean(data.remote_audio && data.remote_audio.available);
      adminAudioStreamToggleBtn.disabled = !audioAvail;
      adminAudioStreamToggleBtn.textContent = !audioAvail
        ? "Host Audio: Unavailable"
        : currentAudioStreamEnabled
          ? "Host Audio Stream: On"
          : "Host Audio Stream: Off";
      adminAudioStreamToggleBtn.classList.toggle("primary", currentAudioStreamEnabled && audioAvail);
      adminAudioStreamToggleBtn.setAttribute("aria-pressed", String(currentAudioStreamEnabled));
    }
    currentMdnsActive = Boolean(data.mdns && data.mdns.active);
    currentModDelegated = data.moderator_can_moderate_clients !== false;
    currentPrivacyAudio = Boolean(data.privacy_guard && data.privacy_guard.audio_muted);
    currentPrivacyDnd = Boolean(data.privacy_guard && data.privacy_guard.dnd_active);
    const secPin = data.security && data.security.pin ? data.security.pin : null;
    currentPinEnabled = Boolean(secPin && secPin.enabled);
    if (adminPinToggleBtn) {
      adminPinToggleBtn.textContent = currentPinEnabled
        ? `Join PIN: ${secPin.pin || "On"}`
        : "Join PIN: Off";
      adminPinToggleBtn.classList.toggle("primary", currentPinEnabled);
      adminPinToggleBtn.setAttribute("aria-pressed", String(currentPinEnabled));
    }
    if (adminRehearsalToggleBtn) {
      adminRehearsalToggleBtn.textContent = currentRehearsalEnabled ? "Rehearsal: On" : "Rehearsal: Off";
      adminRehearsalToggleBtn.classList.toggle("primary", currentRehearsalEnabled);
      adminRehearsalToggleBtn.setAttribute("aria-pressed", String(currentRehearsalEnabled));
    }
    if (adminQaToggleBtn) {
      const openQ = data.qa ? Number(data.qa.open_count) || 0 : 0;
      const pendQ = data.qa ? Number(data.qa.pending_count) || 0 : 0;
      const countTxt = pendQ > 0 ? `${openQ} / ${pendQ} pending` : `${openQ}`;
      adminQaToggleBtn.textContent = currentQaEnabled
        ? openQ > 0 || pendQ > 0
          ? `Live Q&A: On (${countTxt})`
          : "Live Q&A: On"
        : "Live Q&A: Off";
      adminQaToggleBtn.classList.toggle("primary", currentQaEnabled);
      adminQaToggleBtn.setAttribute("aria-pressed", String(currentQaEnabled));
    }
    if (adminQaModToggleBtn) {
      adminQaModToggleBtn.textContent = currentQaModEnabled ? "Q&A Approval: On" : "Q&A Approval: Off";
      adminQaModToggleBtn.classList.toggle("primary", currentQaModEnabled);
      adminQaModToggleBtn.setAttribute("aria-pressed", String(currentQaModEnabled));
    }
    if (adminPaintToggleBtn) {
      adminPaintToggleBtn.textContent = currentClientPaintEnabled ? "Client Paint: On" : "Client Paint: Off";
      adminPaintToggleBtn.classList.toggle("primary", currentClientPaintEnabled);
      adminPaintToggleBtn.setAttribute("aria-pressed", String(currentClientPaintEnabled));
    }
    if (adminClipboardToggleBtn) {
      adminClipboardToggleBtn.textContent = currentClipboardEnabled ? "Clipboard: On" : "Clipboard: Off";
      adminClipboardToggleBtn.classList.toggle("primary", currentClipboardEnabled);
      adminClipboardToggleBtn.setAttribute("aria-pressed", String(currentClipboardEnabled));
    }
    if (adminReactionsToggleBtn) {
      adminReactionsToggleBtn.textContent = currentReactionsEnabled ? "Reactions: On" : "Reactions: Off";
      adminReactionsToggleBtn.classList.toggle("primary", currentReactionsEnabled);
      adminReactionsToggleBtn.setAttribute("aria-pressed", String(currentReactionsEnabled));
    }
    if (adminMdnsToggleBtn) {
      const mHost = data.mdns && data.mdns.hostname ? data.mdns.hostname : "slider.local";
      adminMdnsToggleBtn.textContent = currentMdnsActive ? `mDNS: ${mHost}` : "mDNS: Off";
      adminMdnsToggleBtn.classList.toggle("primary", currentMdnsActive);
      adminMdnsToggleBtn.setAttribute("aria-pressed", String(currentMdnsActive));
    }
    if (adminModDelegateToggleBtn) {
      adminModDelegateToggleBtn.textContent = currentModDelegated ? "Mod Mute/Ban: On" : "Mod Mute/Ban: Off";
      adminModDelegateToggleBtn.classList.toggle("primary", currentModDelegated);
      adminModDelegateToggleBtn.setAttribute("aria-pressed", String(currentModDelegated));
    }
    if (adminPrivacyAudioBtn) {
      adminPrivacyAudioBtn.textContent = currentPrivacyAudio ? "Host Audio: Muted" : "Mute Host Audio";
      adminPrivacyAudioBtn.classList.toggle("primary", currentPrivacyAudio);
      adminPrivacyAudioBtn.setAttribute("aria-pressed", String(currentPrivacyAudio));
    }
    if (adminPrivacyDndBtn) {
      adminPrivacyDndBtn.textContent = currentPrivacyDnd ? "Host DND: On" : "Host DND";
      adminPrivacyDndBtn.classList.toggle("primary", currentPrivacyDnd);
      adminPrivacyDndBtn.setAttribute("aria-pressed", String(currentPrivacyDnd));
    }
    renderAdminPendingQa(data.qa);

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
    const remoteClientCount =
      typeof data.remote_client_count === "number"
        ? data.remote_client_count
        : cachedClients.filter((c) => c && c.role !== "host").length;
    const clientsTabBtn = adminConsolePanel.querySelector('[data-admin-tab="clients"]');
    if (clientsTabBtn) {
      clientsTabBtn.textContent = `Clients (${remoteClientCount})`;
    }
    refreshClientsView();
    syncTrustDevicePicker(trustDeviceSelect, cachedClients, cachedTrustedDevices);
    trustDeviceDropdown.sync();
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
      await logPanel.load({ reset: !logPanel.hasLoadedOnce() });
    }
  }

  function setAdminTab(tabName) {
    activeAdminTab = tabName;
    safeStorageSet(typeof sessionStorage !== "undefined" ? sessionStorage : null, ADMIN_TAB_KEY, tabName);
    const tabBtns = Array.from(adminConsolePanel.querySelectorAll("[data-admin-tab]"));
    let activeBtn = null;
    tabBtns.forEach((btn) => {
      const selected = btn.getAttribute("data-admin-tab") === tabName;
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-selected", String(selected));
      if (selected) {
        activeBtn = btn;
      }
    });
    syncRovingTabindex(tabBtns, activeBtn);
    document.getElementById("admin-tab-status").hidden = tabName !== "status";
    document.getElementById("admin-tab-clients").hidden = tabName !== "clients";
    document.getElementById("admin-tab-logs").hidden = tabName !== "logs";
    const aboutTab = document.getElementById("admin-tab-about");
    if (aboutTab) {
      aboutTab.hidden = tabName !== "about";
    }
    if (tabName === "logs") {
      logPanel.load({ reset: !logPanel.hasLoadedOnce() });
    }
  }

  function startAdminPolling() {
    stopPolling();
    adminPollTimer = setInterval(() => {
      if (document.visibilityState !== "visible") {
        return;
      }
      if (!checkAdminRoute() || !isCurrentAdmin) {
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
    if (adminLoginError) {
      adminLoginError.hidden = true;
      adminLoginError.textContent = "";
    }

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
    modals.closeAllAdminModals();
    logPanel.resetSession();
    clearSensitiveAdminDom();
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
  adminTabButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
      }
    });
  });
  bindTablistKeyboard(adminTabButtons, (targetBtn) => {
    const tab = targetBtn.getAttribute("data-admin-tab");
    if (tab) {
      setAdminTab(tab);
    }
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
    bindSearchClear(adminClientSearchEl, adminClientSearchClearBtn, refreshClientsView);
  }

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

  if (adminRehearsalToggleBtn) {
    adminRehearsalToggleBtn.addEventListener("click", () => {
      const next = !currentRehearsalEnabled;
      postAdmin(
        "rehearsal",
        { action: next ? "start" : "disable" },
        next ? "Rehearsal mode started" : "Rehearsal mode stopped",
        adminRehearsalToggleBtn
      );
    });
  }

  if (adminHandoffToggleBtn) {
    adminHandoffToggleBtn.addEventListener("click", () => {
      const next = !currentHandoffEnabled;
      postAdmin(
        "handoff/toggle",
        { enabled: next },
        next ? "Stage handoff queue enabled" : "Stage handoff queue disabled (all presenters active)",
        adminHandoffToggleBtn
      );
    });
  }

  if (adminAudioStreamToggleBtn) {
    adminAudioStreamToggleBtn.addEventListener("click", () => {
      const next = !currentAudioStreamEnabled;
      postAdmin(
        "audio/toggle",
        { enabled: next },
        next ? "Host audio streaming enabled for Remote mode" : "Host audio streaming disabled",
        adminAudioStreamToggleBtn
      );
    });
  }

  if (adminQaToggleBtn) {
    adminQaToggleBtn.addEventListener("click", () => {
      const next = !currentQaEnabled;
      postAdmin(
        "qa/toggle",
        { enabled: next },
        next ? "Live audience Q&A enabled" : "Live audience Q&A disabled",
        adminQaToggleBtn
      );
    });
  }

  if (adminQaModToggleBtn) {
    adminQaModToggleBtn.addEventListener("click", () => {
      const next = !currentQaModEnabled;
      postAdmin(
        "qa/moderation",
        { enabled: next },
        next ? "Q&A pre-approval enabled" : "Q&A pre-approval disabled",
        adminQaModToggleBtn
      );
    });
  }

  if (adminPaintToggleBtn) {
    adminPaintToggleBtn.addEventListener("click", () => {
      const next = !currentClientPaintEnabled;
      postAdmin(
        "paint/toggle",
        { enabled: next },
        next ? "Client slide drawing enabled" : "Client slide drawing disabled",
        adminPaintToggleBtn
      );
    });
  }

  if (adminClipboardToggleBtn) {
    adminClipboardToggleBtn.addEventListener("click", () => {
      const next = !currentClipboardEnabled;
      postAdmin(
        "clipboard/toggle",
        { enabled: next },
        next ? "Host clipboard sync enabled" : "Host clipboard sync disabled",
        adminClipboardToggleBtn
      );
    });
  }

  if (adminReactionsToggleBtn) {
    adminReactionsToggleBtn.addEventListener("click", () => {
      const next = !currentReactionsEnabled;
      postAdmin(
        "reactions/toggle",
        { enabled: next },
        next ? "Audience reactions enabled" : "Audience reactions disabled",
        adminReactionsToggleBtn
      );
    });
  }

  if (adminMdnsToggleBtn) {
    adminMdnsToggleBtn.addEventListener("click", () => {
      const next = !currentMdnsActive;
      postAdmin(
        "mdns/toggle",
        { enabled: next },
        next ? "mDNS discovery enabled" : "mDNS discovery disabled (enterprise mode)",
        adminMdnsToggleBtn
      );
    });
  }

  if (adminModDelegateToggleBtn) {
    adminModDelegateToggleBtn.addEventListener("click", () => {
      const next = !currentModDelegated;
      postAdmin(
        "clients/moderator-delegation",
        { enabled: next },
        next ? "Moderators can mute/kick/ban" : "Moderator client moderation disabled",
        adminModDelegateToggleBtn
      );
    });
  }

  if (adminPrivacyAudioBtn) {
    adminPrivacyAudioBtn.addEventListener("click", () => {
      const next = !currentPrivacyAudio;
      postAdmin(
        "privacy",
        { mute_audio: next },
        next ? "Host desktop audio muted" : "Host desktop audio restored",
        adminPrivacyAudioBtn
      );
    });
  }

  if (adminPrivacyDndBtn) {
    adminPrivacyDndBtn.addEventListener("click", () => {
      const next = !currentPrivacyDnd;
      postAdmin(
        "privacy",
        { dnd: next },
        next ? "Host Do-Not-Disturb enabled" : "Host Do-Not-Disturb restored",
        adminPrivacyDndBtn
      );
    });
  }

  function updateReportsAvailability(data) {
    const qaTotal = data && data.qa ? Number(data.qa.total) || 0 : 0;
    const rehSlides =
      data && data.rehearsal && Array.isArray(data.rehearsal.slides)
        ? data.rehearsal.slides.length
        : 0;
    const rehVisited =
      data && data.rehearsal ? Number(data.rehearsal.visited_slides) || 0 : 0;
    const hasReh = rehSlides > 0 || rehVisited > 0;
    const modCount = data ? Number(data.moderation_count) || 0 : 0;
    const hasAny = qaTotal > 0 || hasReh || modCount > 0;
    if (adminReportsCard) {
      adminReportsCard.hidden = !hasAny;
    }
    if (adminReportsSummary) {
      const parts = [];
      if (qaTotal > 0) parts.push(`${qaTotal} Q&A`);
      if (hasReh) parts.push(`${Math.max(rehSlides, rehVisited)} slide timings`);
      if (modCount > 0) parts.push(`${modCount} moderation event${modCount === 1 ? "" : "s"}`);
      adminReportsSummary.textContent = parts.length
        ? `Available: ${parts.join(" • ")}`
        : "No report data yet";
    }
    if (reportScopeSeg) {
      const availMap = {
        combined: hasAny,
        qa: qaTotal > 0,
        rehearsal: hasReh,
        moderation: modCount > 0,
      };
      reportScopeSeg.querySelectorAll("[data-report-scope]").forEach((btn) => {
        const sc = btn.getAttribute("data-report-scope") || "combined";
        const ok = Boolean(availMap[sc]);
        btn.hidden = !ok;
        btn.disabled = !ok;
      });
      if (!availMap[reportScope]) {
        reportScope = hasAny ? "combined" : "combined";
      }
      syncReportExportLinks();
    }
  }

  function syncReportExportLinks() {
    const rFlag = reportRedactPii ? "1" : "0";
    if (adminReportRedactBtn) {
      adminReportRedactBtn.textContent = reportRedactPii ? "Redact IP/MAC: On" : "Redact IP/MAC: Off";
      adminReportRedactBtn.classList.toggle("primary", reportRedactPii);
      adminReportRedactBtn.setAttribute("aria-pressed", String(reportRedactPii));
    }
    if (reportScopeSeg) {
      reportScopeSeg.querySelectorAll("[data-report-scope]").forEach((btn) => {
        const active = btn.getAttribute("data-report-scope") === reportScope;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }
    if (reportFormatSeg) {
      reportFormatSeg.querySelectorAll("[data-report-format]").forEach((btn) => {
        const active = btn.getAttribute("data-report-format") === reportFormat;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }
    if (reportExportHintEl) {
      const hints = {
        combined: "Includes approved Q&A, per-slide rehearsal pacing, and moderation actions.",
        qa: "Includes approved & moderated audience Q&A questions, votes, tags, and outcomes.",
        rehearsal: "Includes presentation pacing summary and timing breakdown per slide.",
        moderation: "Includes moderation actions and security event history from this session.",
      };
      reportExportHintEl.textContent = hints[reportScope] || hints.combined;
    }
    if (reportDownloadBtn) {
      reportDownloadBtn.href = `${basePath}/api/admin/reports/export?format=${encodeURIComponent(reportFormat)}&scope=${encodeURIComponent(reportScope)}&redact=${rFlag}`;
    }
    if (adminExportDebugZipLink) {
      adminExportDebugZipLink.href = `${basePath}/api/admin/debug-bundle`;
    }
  }
  syncReportExportLinks();

  if (adminOpenReportBtn && reportExportModal) {
    adminOpenReportBtn.addEventListener("click", () => {
      syncReportExportLinks();
      if (openModal) {
        openModal(reportExportModal, adminOpenReportBtn);
      } else {
        reportExportModal.hidden = false;
      }
    });
  }

  if (reportScopeSeg) {
    reportScopeSeg.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-report-scope]") : null;
      if (!btn || btn.disabled) return;
      reportScope = btn.getAttribute("data-report-scope") || "combined";
      syncReportExportLinks();
    });
  }

  if (reportFormatSeg) {
    reportFormatSeg.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-report-format]") : null;
      if (!btn) return;
      reportFormat = btn.getAttribute("data-report-format") || "md";
      syncReportExportLinks();
    });
  }

  if (adminPurgeNowBtn) {
    adminPurgeNowBtn.addEventListener("click", async () => {
      const ok = await modals.confirmAction({
        title: "Purge session data?",
        message: "Immediately wipe all Q&A questions, ink strokes, and buffered logs from memory.",
        confirmLabel: "Purge Now",
        danger: true,
        triggerEl: adminPurgeNowBtn,
      });
      if (!ok) return;
      postAdmin("retention/purge", {}, "Session Q&A, strokes, and logs purged", adminPurgeNowBtn);
    });
  }

  if (adminReportRedactBtn) {
    adminReportRedactBtn.addEventListener("click", () => {
      reportRedactPii = !reportRedactPii;
      syncReportExportLinks();
    });
  }

  if (adminPinToggleBtn) {
    adminPinToggleBtn.addEventListener("click", () => {
      const next = !currentPinEnabled;
      postAdmin(
        "security/pin",
        { enabled: next },
        next ? "Join PIN enabled" : "Join PIN disabled",
        adminPinToggleBtn
      );
    });
  }

  function syncRotateKickUi() {
    if (adminRotateKickToggle) {
      adminRotateKickToggle.setAttribute("aria-pressed", String(rotateKickGuests));
      adminRotateKickToggle.classList.toggle("danger", rotateKickGuests);
      adminRotateKickToggle.textContent = rotateKickGuests ? "Kick Guests: On" : "Kick Guests: Off";
    }
    if (adminRotateTokenBtn) {
      adminRotateTokenBtn.textContent = rotateKickGuests ? "Rotate Token (kick now)" : "Rotate Token (60s)";
    }
  }

  if (adminRotateKickToggle) {
    adminRotateKickToggle.addEventListener("click", () => {
      rotateKickGuests = !rotateKickGuests;
      syncRotateKickUi();
    });
  }

  if (adminRotateTokenBtn) {
    adminRotateTokenBtn.addEventListener("click", async () => {
      const kick = rotateKickGuests;
      const ok = await modals.confirmAction({
        title: kick ? "Rotate token and kick all guests?" : "Rotate session token?",
        message: kick
          ? "Generate a brand-new URL token and disconnect every guest right now. Only you (admin) stay connected; others must scan the new QR."
          : "Generate a brand-new URL token for the next talk. Existing devices keep working for a 60s grace window.",
        confirmLabel: kick ? "Rotate & Kick" : "Rotate Token",
        danger: kick,
        triggerEl: adminRotateTokenBtn,
      });
      if (!ok) return;
      const res = await postAdmin(
        "security/rotate-token",
        { grace_seconds: kick ? 0 : 60, kick_guests: kick },
        kick ? "Token rotated — guests disconnected" : "Token rotated (60s grace window)",
        adminRotateTokenBtn
      );
      if (res && res.new_base_path) {
        window.location.replace(`${res.new_base_path}/admin`);
      }
    });
  }

  if (adminOneUseInviteBtn) {
    adminOneUseInviteBtn.addEventListener("click", async () => {
      const res = await postAdmin(
        "invites",
        { ttl_seconds: 120, max_uses: 1, role: "presenter", view: "presenter", bypass_pin: true },
        "Created 1-use QR invite (valid 2 min)",
        adminOneUseInviteBtn
      );
      if (res && res.url && modals.showCustomInvite) {
        modals.showCustomInvite({
          url: res.url,
          qrSvg: res.qr_svg,
          tlsSha256: res.tls_sha256 || "",
          isTls: Boolean(res.is_tls),
          triggerEl: adminOneUseInviteBtn,
        });
      }
    });
  }

  if (adminClearAllPaintsBtn) {
    adminClearAllPaintsBtn.addEventListener("click", () => {
      postAdmin(
        "annotations/clear-client",
        { all: true },
        "Cleared all slide annotations",
        adminClearAllPaintsBtn
      );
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

  if (adminMuteAllBtn) {
    adminMuteAllBtn.addEventListener("click", () => toggleMuteAll(adminMuteAllBtn));
  }

  if (trustDeviceSelect && trustMacInput) {
    trustDeviceSelect.addEventListener("change", () => {
      const selectedMac = trustDeviceSelect.value.trim();
      if (!selectedMac) {
        return;
      }
      trustMacInput.value = selectedMac;
      if (trustLabelInput) {
        const opt = trustDeviceSelect.options && trustDeviceSelect.options[trustDeviceSelect.selectedIndex];
        const suggestedLabel = opt && opt.dataset ? opt.dataset.label || "" : "";
        if (suggestedLabel && !trustLabelInput.value.trim()) {
          trustLabelInput.value = suggestedLabel;
        }
      }
    });
  }

  if (trustMacForm && trustMacInput) {
    trustMacForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const macVal = trustMacInput.value.trim();
      const labelVal = trustLabelInput ? trustLabelInput.value.trim() : "";
      if (!macVal) {
        showToast("Enter a MAC address or pick a connected device");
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
        if (trustDeviceSelect) {
          trustDeviceSelect.value = "";
          trustDeviceDropdown.sync();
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

  adminLogoutBtn.addEventListener("click", async () => {
    adminLogoutBtn.disabled = true;
    try {
      const resp = await fetch(`${basePath}/api/admin/logout`, { method: "POST" });
      if (!resp.ok) {
        showToast(`Logout failed (HTTP ${resp.status})`);
        return;
      }
      stopPolling();
      modals.closeAllAdminModals();
      logPanel.resetSession();
      clearSensitiveAdminDom();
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
      stopPolling();
      modals.closeAllAdminModals();
      logPanel.resetSession();
      isCurrentAdmin = Boolean(config.is_admin);
      adminMode = config.admin_mode || "first";
      myClientIp = config.client_ip || "";
      adminBtn.href = `${basePath}/admin`;
      adminBtn.hidden = !isCurrentAdmin;
      adminPage.hidden = true;
      controlsEl.hidden = false;
    },
    isAdmin: () => isCurrentAdmin,
    setAdminStatus,
    handleTransferPrompt: modals.handleTransferPrompt,
    closeTransferPrompt: modals.closeTransferPrompt,
    closeConfirmModal: modals.closeConfirmModal,
    renderAdminRoute,
    stopPolling,
    isModalOpen: modals.isModalOpen,
    transferModalElement: modals.transferModalElement,
    inviteModalElement: modals.inviteModalElement,
    confirmModalElement: modals.confirmModalElement,
    refreshIfOpen() {
      if (checkAdminRoute() && isCurrentAdmin) {
        loadAdminState({ includeLogs: activeAdminTab === "logs" });
      }
    },
  };
}
