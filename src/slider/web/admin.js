// Admin Console coordinator: /admin auth route, status/clients/logs tabs, and policy controls

import {
  FILTER_CONFLICTS,
  renderFilteredClients,
  renderTrustedDevices,
  syncClientFilterButtons,
  syncTrustDevicePicker,
} from "./admin_clients.js";
import { renderAdminHealthCharts } from "./admin_charts.js";
import { createAdminLogPanelController } from "./admin_log_panel.js";
import { createAdminModalsController } from "./admin_modals.js";
import { loadDefaultSearchMode, normalizeSearchMode } from "./search_utils.js";
import {
  buildStatusSections,
  syncJoinPolicyUi,
  syncModeSwitchUi,
  updateStatusCardsInPlace,
} from "./admin_status.js";
import { t } from "./i18n.js";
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
  onAdminAccepted,
  onServerStatus,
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
  const adminClientSearchModeEl = document.getElementById("admin-client-search-mode");
  const adminClientSortEl = document.getElementById("admin-client-sort");
  const adminClientSortDropdown = enhanceSelectDropdown(adminClientSortEl);
  let clientSearchMode = loadDefaultSearchMode();
  let clientSortBy = "last_active";
  const adminClientsHeadingEl = document.getElementById("admin-clients-heading");
  const adminMuteAllBtn = document.getElementById("admin-mute-all-btn");
  const adminSummaryEl = document.getElementById("admin-status-summary");
  const adminStatusCardsEl = document.getElementById("admin-status-cards");
  const adminRawEl = document.getElementById("admin-raw");
  const adminRawWrapEl = adminRawEl ? adminRawEl.closest("details") : null;
  const adminModeSwitchEl = document.getElementById("admin-mode-switch");
  const adminQualityMorphEl = document.getElementById("admin-quality-morph");
  const adminQualityAutoBtn = document.getElementById("admin-quality-auto-btn");
  const adminQualityBarEl = document.getElementById("admin-quality-bar");
  const adminQualitySvgEl = document.getElementById("admin-quality-svg");
  const adminQualityTrackBgEl = document.getElementById("admin-quality-track-bg");
  const adminQualityFillEl = document.getElementById("admin-quality-fill");
  const adminQualityBridgeEl = document.getElementById("admin-quality-bridge");
  const adminQualityGooEl = document.getElementById("admin-quality-goo");
  const adminQualityPillEl = document.getElementById("admin-quality-pill");
  const adminQualitySlider = document.getElementById("admin-quality-slider");
  const adminQualityValEl = document.getElementById("admin-quality-val");
  const adminAudienceSubblock = document.getElementById("admin-audience-subblock");
  const adminMultiClientAccessSubblock = document.getElementById("admin-multiclient-access-subblock");
  const adminMonitorRowEl = document.getElementById("admin-monitor-row");
  const adminMonitorSelectEl = document.getElementById("admin-monitor-select");
  const adminMonitorDropdown = enhanceSelectDropdown(adminMonitorSelectEl);
  const adminAutoTitleSeg = document.getElementById("admin-auto-title-seg");
  const adminCustomTitleRow = document.getElementById("admin-custom-title-row");
  const adminCustomTitleInput = document.getElementById("admin-custom-title-input");
  const adminCustomTitleSaveBtn = document.getElementById("admin-custom-title-save");
  const adminRehearsalToggleBtn = document.getElementById("admin-rehearsal-toggle");
  const adminHandoffToggleBtn = document.getElementById("admin-handoff-toggle");
  const adminQaToggleBtn = document.getElementById("admin-qa-toggle");
  const adminQaModToggleBtn = document.getElementById("admin-qa-mod-toggle");
  const adminReactionsToggleBtn = document.getElementById("admin-reactions-toggle");
  const adminPaintToggleBtn = document.getElementById("admin-paint-toggle");
  const adminAudioStreamToggleBtn = document.getElementById("admin-audio-stream-toggle");
  const adminHealthChartsEl = document.getElementById("admin-health-charts");
  const adminPresToolsCard = document.getElementById("admin-pres-tools-card");
  const adminRemoteToolsCard = document.getElementById("admin-remote-tools-card");
  const adminClipboardToggleBtn = document.getElementById("admin-clipboard-toggle");
  const adminMdnsToggleBtn = document.getElementById("admin-mdns-toggle");
  const adminPrivacyAudioBtn = document.getElementById("admin-privacy-audio-btn");
  const adminPrivacyDndBtn = document.getElementById("admin-privacy-dnd-btn");
  const adminClearAllPaintsBtn = document.getElementById("admin-clear-all-paints-btn");
  const adminPinInput = document.getElementById("admin-pin-input");
  const adminPinToggleBtn = document.getElementById("admin-pin-toggle");
  const adminResetAdminBtn = document.getElementById("admin-reset-admin-btn");
  const adminRoomModeSeg = document.getElementById("admin-room-mode-seg");
  const adminJoinPolicyRow = document.getElementById("admin-join-policy-row");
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
  const adminAboutVersionEl = document.getElementById("admin-about-version");
  const adminAboutDetailsEl = document.getElementById("admin-about-details");
  const adminAboutGridEl = document.getElementById("admin-about-grid");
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
  let currentPrivacyAudio = false;
  let currentPrivacyDnd = false;
  let currentPinEnabled = false;
  let currentPinValue = "";
  let currentLockIp = true;
  let currentQualityAuto = true;
  let currentQualityValue = 75;
  let qualityDebounceTimer = null;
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
  let adminConnDown = false;
  let lastAdminHttpErr = "";
  const activeClientFilters = new Set();

  const savedTab = safeStorageGet(typeof sessionStorage !== "undefined" ? sessionStorage : null, ADMIN_TAB_KEY);
  if (savedTab && ["status", "config", "clients", "logs", "about"].includes(savedTab)) {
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
    onAdminAccepted: () => {
      setAdminStatus(true);
      if (typeof onAdminAccepted === "function") {
        onAdminAccepted();
      }
    },
    getMyClientIp: () => myClientIp,
  });

  const logPanel = createAdminLogPanelController({
    basePath,
    showToast,
    onAuthRevoked: () => setAdminStatus(false),
    confirmAction: modals.confirmAction,
  });

  function syncClientSearchModeButtons() {
    if (!adminClientSearchModeEl) {
      return;
    }
    adminClientSearchModeEl.querySelectorAll("[data-search-mode]").forEach((btn) => {
      const active = btn.getAttribute("data-search-mode") === clientSearchMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  syncClientSearchModeButtons();

  if (adminClientSortEl) {
    adminClientSortEl.addEventListener("change", () => {
      clientSortBy = adminClientSortEl.value || "last_active";
      refreshClientsView();
    });
  }

  function refreshClientsView() {
    const viewerIsHost = myClientIp === "127.0.0.1" || myClientIp === "::1";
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
      myClientIp,
      viewerIsHost,
      sortBy: clientSortBy,
      fuzzy: clientSearchMode === "fuzzy",
    });
    if (adminClientSortDropdown) {
      adminClientSortDropdown.sync();
    }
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
      adminQaPendingTitle.textContent = `${t("pending_qa_moderation", "Pending Q&A Moderation")} (${items.length})`;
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
      approveBtn.textContent = `✓ ${t("btn_approve", "Approve")}`;
      approveBtn.addEventListener("click", () =>
        postAdmin("qa/update", { id: item.id, action: "approve" }, "Question approved", approveBtn)
      );
      const declineBtn = document.createElement("button");
      declineBtn.type = "button";
      declineBtn.className = "mini-btn client-action-btn danger";
      declineBtn.textContent = `✕ ${t("btn_decline", "Decline")}`;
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

  if (adminAutoTitleSeg) {
    adminAutoTitleSeg.addEventListener("click", async (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-auto-title]") : null;
      if (!btn) return;
      const modeVal = btn.getAttribute("data-auto-title") || "off";
      if (adminCustomTitleRow) {
        adminCustomTitleRow.hidden = modeVal !== "custom";
        if (modeVal === "custom" && adminCustomTitleInput) {
          adminCustomTitleInput.focus();
        }
      }
      try {
        const bodyObj = { mode: modeVal };
        if (modeVal === "custom" && adminCustomTitleInput && adminCustomTitleInput.value.trim()) {
          bodyObj.title = adminCustomTitleInput.value.trim();
        }
        const resp = await fetch(`${basePath}/api/admin/auto-title`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyObj),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok) {
          showToast(`Auto tab title: ${modeVal}`);
          if (data && data.state) renderAdminState(data.state);
        } else if (data && data.error) {
          showToast(data.error);
        }
      } catch (_) {
        showToast("Connection lost");
      }
    });
  }
  async function saveAdminCustomTitle() {
    if (!adminCustomTitleInput) return;
    const titleVal = adminCustomTitleInput.value.trim();
    if (!titleVal) {
      showToast("Enter a custom title first");
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/auto-title`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "custom", title: titleVal }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        showToast(`Session title set to "${titleVal}"`);
        if (data && data.state) renderAdminState(data.state);
      } else if (data && data.error) {
        showToast(data.error);
      }
    } catch (_) {
      showToast("Connection lost");
    }
  }
  if (adminCustomTitleSaveBtn) {
    adminCustomTitleSaveBtn.addEventListener("click", saveAdminCustomTitle);
  }
  if (adminCustomTitleInput) {
    adminCustomTitleInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        saveAdminCustomTitle();
      }
    });
  }

  function renderAboutGrid(data) {
    if (!adminAboutGridEl) return;
    const items = [
      ["Version", `v${data.version_full || data.version || "?"}`],
      ["Protocol", `v${data.protocol_version || 2}`],
      ["Platform", data.platform || "—"],
      ["Backend", data.backend || "—"],
      ["Window Source", data.window_source || "auto"],
      ["Transport", data.tls_sha256 ? "HTTPS / WSS (TLS)" : "HTTP / WS (LAN)"],
      ["mDNS", data.mdns && data.mdns.active ? data.mdns.hostname || "slider.local" : "Off"],
      ["License", "GPL-3.0-or-later"],
    ];
    const frag = document.createDocumentFragment();
    for (const [k, v] of items) {
      const box = document.createElement("div");
      box.className = "admin-kv";
      const kEl = document.createElement("div");
      kEl.className = "admin-k";
      kEl.textContent = k;
      const vEl = document.createElement("div");
      vEl.className = "admin-v";
      vEl.textContent = String(v);
      vEl.title = String(v);
      box.append(kEl, vEl);
      frag.appendChild(box);
    }
    adminAboutGridEl.replaceChildren(frag);
  }

  const QUALITY_MIN = 40;
  const QUALITY_MAX = 95;
  const QUALITY_SPAN = QUALITY_MAX - QUALITY_MIN;
  const GOO_H = 62;
  const GOO_CY = 31;
  const GOO_TRACK = 10;
  const GOO_PAD_X = 16;
  const GOO_AUTO_W = 58;
  const GOO_AUTO_H = 32;
  const GOO_CIRCLE = 36;
  const GOO_STIFF = 180;
  const GOO_DAMPING = 2 * Math.sqrt(GOO_STIFF) * 0.88;

  let qualityDragActive = false;
  let qualitySvgWidth = 360;
  let qualityTargetPct = ((75 - QUALITY_MIN) / QUALITY_SPAN) * 100;
  let qualityPosPct = qualityTargetPct;
  let qualityVel = 0;
  let qualityShapeT = 1; // 1 = auto pill (58x32), 0 = manual circle (36x36)
  let qualityLastTs = 0;
  let qualityRafId = 0;

  function _qualityToPct(val) {
    return Math.max(0, Math.min(100, ((Number(val) - QUALITY_MIN) / QUALITY_SPAN) * 100));
  }

  function _pctToQuality(pct) {
    return QUALITY_MIN + (Math.max(0, Math.min(100, pct)) / 100) * QUALITY_SPAN;
  }

  function _syncQualitySvgViewport() {
    if (!adminQualityBarEl || !adminQualitySvgEl) return;
    const measured = Math.round(adminQualityBarEl.clientWidth || 0);
    const w = Math.max(200, measured || qualitySvgWidth || 360);
    qualitySvgWidth = w;
    adminQualitySvgEl.setAttribute("viewBox", `0 0 ${w} ${GOO_H}`);
    const minX = GOO_PAD_X;
    const maxX = Math.max(minX + 60, w - GOO_PAD_X);
    if (adminQualityTrackBgEl) {
      adminQualityTrackBgEl.setAttribute("x", String(minX));
      adminQualityTrackBgEl.setAttribute("width", String(maxX - minX));
    }
    if (adminQualityFillEl) {
      adminQualityFillEl.setAttribute("x", String(minX));
    }
  }

  function _renderQualityGooFrame() {
    const wSvg = Math.max(200, qualitySvgWidth || 360);
    const minX = GOO_PAD_X;
    const maxX = Math.max(minX + 60, wSvg - GOO_PAD_X);
    const span = maxX - minX;
    const speed = Math.min(1, Math.abs(qualityVel) / 160);
    const dir = Math.sign(qualityVel);

    const w = GOO_CIRCLE + (GOO_AUTO_W - GOO_CIRCLE) * qualityShapeT + speed * 10;
    const h = Math.max(
      GOO_TRACK + 4,
      GOO_CIRCLE + (GOO_AUTO_H - GOO_CIRCLE) * qualityShapeT - speed * 3
    );

    const rawX = minX + (qualityPosPct / 100) * span;
    const pillX = Math.max(minX + w / 2, Math.min(maxX - w / 2, rawX));
    const fillW = Math.max(0, Math.min(maxX, rawX) - minX);
    const bridgeStart = minX + GOO_TRACK * 0.5;
    const bridgeW = Math.max(0, pillX - bridgeStart);

    if (adminQualityFillEl) {
      adminQualityFillEl.setAttribute("width", fillW.toFixed(1));
      adminQualityFillEl.setAttribute("opacity", fillW > 1 ? "1" : "0");
    }
    if (adminQualityBridgeEl) {
      adminQualityBridgeEl.setAttribute("x", bridgeStart.toFixed(1));
      adminQualityBridgeEl.setAttribute("width", bridgeW.toFixed(1));
      adminQualityBridgeEl.setAttribute("opacity", bridgeW > 1 ? "1" : "0");
    }
    if (adminQualityPillEl) {
      adminQualityPillEl.setAttribute("x", (pillX - w / 2).toFixed(1));
      adminQualityPillEl.setAttribute("y", (GOO_CY - h / 2).toFixed(1));
      adminQualityPillEl.setAttribute("width", w.toFixed(1));
      adminQualityPillEl.setAttribute("height", h.toFixed(1));
      adminQualityPillEl.setAttribute("rx", (h / 2).toFixed(1));
    }
    if (adminQualityGooEl) {
      const blobX = Math.max(minX + 6, Math.min(maxX - 6, pillX - dir * speed * 24));
      adminQualityGooEl.setAttribute("cx", blobX.toFixed(1));
      adminQualityGooEl.setAttribute("cy", String(GOO_CY));
      adminQualityGooEl.setAttribute("rx", (speed * 16).toFixed(1));
      adminQualityGooEl.setAttribute("ry", (speed * GOO_TRACK * 0.8).toFixed(1));
    }
    if (adminQualityValEl) {
      adminQualityValEl.setAttribute("x", pillX.toFixed(1));
      adminQualityValEl.setAttribute("y", String(GOO_CY + 0.5));
      const shownQual = Math.round(_pctToQuality(qualityPosPct));
      adminQualityValEl.textContent =
        currentQualityAuto && qualityShapeT > 0.55
          ? t("auto_title_auto", "auto").toLowerCase()
          : `${shownQual}%`;
    }
  }

  function _stepQualitySpring(now) {
    qualityRafId = 0;
    const reduced =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const targetShape = currentQualityAuto ? 1 : 0;
    if (reduced) {
      qualityPosPct = qualityTargetPct;
      qualityVel = 0;
      qualityShapeT = targetShape;
      _renderQualityGooFrame();
      return;
    }
    const ts = typeof now === "number" ? now : performance.now();
    const dt = Math.min(0.033, Math.max(0.001, (ts - (qualityLastTs || ts)) / 1000));
    qualityLastTs = ts;

    qualityVel += ((qualityTargetPct - qualityPosPct) * GOO_STIFF - qualityVel * GOO_DAMPING) * dt;
    qualityPosPct += qualityVel * dt;
    if (qualityPosPct < 0) {
      qualityPosPct = 0;
      qualityVel = Math.max(0, -qualityVel * 0.25);
    }
    if (qualityPosPct > 100) {
      qualityPosPct = 100;
      qualityVel = Math.min(0, -qualityVel * 0.25);
    }

    qualityShapeT += (targetShape - qualityShapeT) * (1 - Math.exp(-dt * 12));
    _renderQualityGooFrame();

    const settled =
      !qualityDragActive &&
      Math.abs(qualityTargetPct - qualityPosPct) < 0.06 &&
      Math.abs(qualityVel) < 0.08 &&
      Math.abs(targetShape - qualityShapeT) < 0.006;
    if (settled) {
      qualityPosPct = qualityTargetPct;
      qualityVel = 0;
      qualityShapeT = targetShape;
      _renderQualityGooFrame();
      return;
    }
    if (typeof requestAnimationFrame === "function") {
      qualityRafId = requestAnimationFrame(_stepQualitySpring);
    }
  }

  function _animateQualityTo(pct, { immediate = false } = {}) {
    qualityTargetPct = Math.max(0, Math.min(100, pct));
    _syncQualitySvgViewport();
    if (immediate || typeof requestAnimationFrame !== "function") {
      qualityPosPct = qualityTargetPct;
      qualityVel = 0;
      qualityShapeT = currentQualityAuto ? 1 : 0;
      _renderQualityGooFrame();
      return;
    }
    if (!qualityRafId) {
      qualityLastTs = typeof performance !== "undefined" ? performance.now() : 0;
      qualityRafId = requestAnimationFrame(_stepQualitySpring);
    }
  }

  if (typeof ResizeObserver === "function" && adminQualityBarEl) {
    const _qRo = new ResizeObserver(() => {
      _syncQualitySvgViewport();
      _renderQualityGooFrame();
    });
    _qRo.observe(adminQualityBarEl);
  }

  function syncPreviewQualityUi(pq) {
    if (!pq) return;
    currentQualityAuto = Boolean(pq.auto);
    if (typeof pq.quality === "number") {
      currentQualityValue = pq.quality;
    }
    const displayVal = currentQualityAuto
      ? Number(pq.effective_quality || currentQualityValue || 75)
      : Number(currentQualityValue || 75);
    const labelText = currentQualityAuto
      ? t("auto_title_auto", "auto").toLowerCase()
      : `${Math.round(displayVal)}%`;
    if (adminQualityMorphEl) {
      adminQualityMorphEl.classList.toggle("is-auto", currentQualityAuto);
      adminQualityMorphEl.classList.toggle("is-manual", !currentQualityAuto);
    }
    if (adminQualityAutoBtn) {
      adminQualityAutoBtn.classList.toggle("visible", !currentQualityAuto);
      adminQualityAutoBtn.classList.toggle("is-visible", !currentQualityAuto);
      adminQualityAutoBtn.setAttribute("aria-pressed", String(currentQualityAuto));
    }
    if (adminQualityBarEl) {
      adminQualityBarEl.classList.toggle("is-auto", currentQualityAuto);
      adminQualityBarEl.classList.toggle("is-dragging", qualityDragActive);
      adminQualityBarEl.setAttribute("aria-valuenow", String(Math.round(displayVal)));
      adminQualityBarEl.setAttribute("aria-valuetext", labelText);
    }
    if (adminQualitySlider && !qualityDragActive && document.activeElement !== adminQualitySlider) {
      adminQualitySlider.value = String(Math.round(displayVal));
    }
    if (!qualityDragActive) {
      _animateQualityTo(_qualityToPct(displayVal));
    } else {
      _renderQualityGooFrame();
    }
  }

  function renderAdminState(data) {
    lastAdminStateData = data;
    if (data && data.client_ip) {
      myClientIp = String(data.client_ip);
    }
    if (adminSummaryEl) {
      adminSummaryEl.textContent = t("admin_console", "Admin Console");
    }
    if (adminAboutVersionEl) {
      adminAboutVersionEl.textContent = `Slider v${data.version_full || data.version || "?"}`;
    }
    if (adminAboutDetailsEl) {
      adminAboutDetailsEl.textContent = t(
        "about_tagline",
        "LAN Presentation & Desktop Remote Controller"
      );
    }
    renderAboutGrid(data);
    syncPreviewQualityUi(data.preview_quality);
    if (adminRawEl && (!adminRawWrapEl || adminRawWrapEl.open)) {
      adminRawEl.textContent = JSON.stringify(data, null, 2);
    }
    updateReportsAvailability(data);
    clientsMuted = Boolean(data.clients_muted);
    currentMode = data.mode || "";
    currentJoinPolicy = data.join_policy || "allow";
    currentLockIp = Boolean(data.lock_ip);
    modals.syncLockIp(currentLockIp);
    trustStoreEnabled = Boolean(data.trust_store_enabled);
    cachedTrustedDevices = Array.isArray(data.trusted_devices) ? data.trusted_devices : [];
    pendingTransferState = data.pending_transfer || null;
    syncModeSwitchUi(adminModeSwitchEl, data.available_modes, currentMode);
    syncJoinPolicyUi(adminJoinPolicyEl, currentJoinPolicy);
    if (adminRoomModeSeg) {
      const activeRoom = currentLockIp ? "single" : "multi";
      adminRoomModeSeg.querySelectorAll("[data-room-mode]").forEach((btn) => {
        const match = btn.getAttribute("data-room-mode") === activeRoom;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-pressed", String(match));
      });
    }
    if (adminJoinPolicyRow) {
      adminJoinPolicyRow.hidden = currentLockIp;
    }
    if (adminAutoTitleSeg) {
      const activeTitleMode = String(data.auto_title_mode || "auto").toLowerCase();
      adminAutoTitleSeg.querySelectorAll("[data-auto-title]").forEach((btn) => {
        const match = btn.getAttribute("data-auto-title") === activeTitleMode;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-pressed", String(match));
      });
      if (adminCustomTitleRow) {
        adminCustomTitleRow.hidden = activeTitleMode !== "custom";
      }
      if (
        adminCustomTitleInput &&
        data.title &&
        document.activeElement !== adminCustomTitleInput
      ) {
        adminCustomTitleInput.value = String(data.title);
      }
    }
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
    if (adminHandoffToggleBtn) {
      adminHandoffToggleBtn.hidden = currentLockIp;
    }
    if (adminPaintToggleBtn) {
      adminPaintToggleBtn.hidden = currentLockIp;
    }
    if (adminAudienceSubblock) {
      adminAudienceSubblock.hidden = currentLockIp;
    }
    if (adminMultiClientAccessSubblock) {
      adminMultiClientAccessSubblock.hidden = currentLockIp;
    }
    if (adminRotateKickToggle) {
      adminRotateKickToggle.hidden = currentLockIp;
    }
    if (adminRemoteToolsCard) {
      adminRemoteToolsCard.hidden = currentMode !== "remote" && currentMode !== "media";
    }
    if (adminClipboardToggleBtn) {
      adminClipboardToggleBtn.hidden = currentMode !== "remote";
    }
    if (adminHealthChartsEl && data.telemetry) {
      renderAdminHealthCharts(adminHealthChartsEl, data.telemetry);
    }
    const onWord = t("on", "On");
    const offWord = t("off", "Off");
    if (adminHandoffToggleBtn) {
      adminHandoffToggleBtn.textContent = `${t("stage_handoff_label", "Stage Handoff")}: ${currentHandoffEnabled ? onWord : offWord}`;
      adminHandoffToggleBtn.classList.toggle("primary", currentHandoffEnabled);
      adminHandoffToggleBtn.setAttribute("aria-pressed", String(currentHandoffEnabled));
    }
    if (adminAudioStreamToggleBtn) {
      const audioAvail = Boolean(data.remote_audio && data.remote_audio.available);
      adminAudioStreamToggleBtn.disabled = !audioAvail;
      adminAudioStreamToggleBtn.textContent = !audioAvail
        ? `${t("host_audio_stream_label", "Host Audio Stream")}: ${t("disabled", "Unavailable")}`
        : `${t("host_audio_stream_label", "Host Audio Stream")}: ${currentAudioStreamEnabled ? onWord : offWord}`;
      adminAudioStreamToggleBtn.classList.toggle("primary", currentAudioStreamEnabled && audioAvail);
      adminAudioStreamToggleBtn.setAttribute("aria-pressed", String(currentAudioStreamEnabled));
    }
    currentMdnsActive = Boolean(data.mdns && data.mdns.active);
    currentPrivacyAudio = Boolean(data.privacy_guard && data.privacy_guard.audio_muted);
    currentPrivacyDnd = Boolean(data.privacy_guard && data.privacy_guard.dnd_active);
    const secPin = data.security && data.security.pin ? data.security.pin : null;
    currentPinEnabled = Boolean(secPin && secPin.enabled);
    currentPinValue = currentPinEnabled && secPin && secPin.pin ? String(secPin.pin) : "";
    if (adminPinToggleBtn) {
      adminPinToggleBtn.textContent = currentPinEnabled
        ? `${t("join_pin_label", "Join PIN")}: ${currentPinValue || onWord}`
        : `${t("join_pin_label", "Join PIN")}: ${offWord}`;
      adminPinToggleBtn.classList.toggle("primary", currentPinEnabled);
      adminPinToggleBtn.setAttribute("aria-pressed", String(currentPinEnabled));
    }
    if (adminRehearsalToggleBtn) {
      adminRehearsalToggleBtn.textContent = `${t("rehearsal_label", "Rehearsal")}: ${currentRehearsalEnabled ? onWord : offWord}`;
      adminRehearsalToggleBtn.classList.toggle("primary", currentRehearsalEnabled);
      adminRehearsalToggleBtn.setAttribute("aria-pressed", String(currentRehearsalEnabled));
    }
    if (adminQaToggleBtn) {
      const openQ = data.qa ? Number(data.qa.open_count) || 0 : 0;
      const pendQ = data.qa ? Number(data.qa.pending_count) || 0 : 0;
      const countTxt = pendQ > 0 ? `${openQ} / ${pendQ}` : `${openQ}`;
      const qaLbl = t("live_qa", "Live Q&A");
      adminQaToggleBtn.textContent = currentQaEnabled
        ? openQ > 0 || pendQ > 0
          ? `${qaLbl}: ${onWord} (${countTxt})`
          : `${qaLbl}: ${onWord}`
        : `${qaLbl}: ${offWord}`;
      adminQaToggleBtn.classList.toggle("primary", currentQaEnabled);
      adminQaToggleBtn.setAttribute("aria-pressed", String(currentQaEnabled));
    }
    if (adminQaModToggleBtn) {
      adminQaModToggleBtn.hidden = !currentQaEnabled;
      adminQaModToggleBtn.disabled = !currentQaEnabled;
      adminQaModToggleBtn.textContent = `${t("qa_approval_label", "Q&A Approval")}: ${currentQaModEnabled ? onWord : offWord}`;
      adminQaModToggleBtn.classList.toggle("primary", currentQaModEnabled);
      adminQaModToggleBtn.setAttribute("aria-pressed", String(currentQaModEnabled));
    }
    if (adminPaintToggleBtn) {
      adminPaintToggleBtn.textContent = `${t("client_paint_label", "Client Paint")}: ${currentClientPaintEnabled ? onWord : offWord}`;
      adminPaintToggleBtn.classList.toggle("primary", currentClientPaintEnabled);
      adminPaintToggleBtn.setAttribute("aria-pressed", String(currentClientPaintEnabled));
    }
    if (adminClipboardToggleBtn) {
      adminClipboardToggleBtn.textContent = `${t("clipboard_sync_label", "Clipboard Sync")}: ${currentClipboardEnabled ? onWord : offWord}`;
      adminClipboardToggleBtn.classList.toggle("primary", currentClipboardEnabled);
      adminClipboardToggleBtn.setAttribute("aria-pressed", String(currentClipboardEnabled));
    }
    if (adminReactionsToggleBtn) {
      adminReactionsToggleBtn.textContent = `${t("reactions_label", "Reactions")}: ${currentReactionsEnabled ? onWord : offWord}`;
      adminReactionsToggleBtn.classList.toggle("primary", currentReactionsEnabled);
      adminReactionsToggleBtn.setAttribute("aria-pressed", String(currentReactionsEnabled));
    }
    if (adminMdnsToggleBtn) {
      const mHost = data.mdns && data.mdns.hostname ? data.mdns.hostname : "slider.local";
      adminMdnsToggleBtn.textContent = currentMdnsActive
        ? `${t("mdns_label", "mDNS")}: ${mHost}`
        : `${t("mdns_label", "mDNS")}: ${offWord}`;
      adminMdnsToggleBtn.classList.toggle("primary", currentMdnsActive);
      adminMdnsToggleBtn.setAttribute("aria-pressed", String(currentMdnsActive));
    }
    if (adminPrivacyAudioBtn) {
      adminPrivacyAudioBtn.textContent = currentPrivacyAudio
        ? t("host_audio_muted", "Host Audio: Muted")
        : t("mute_host_audio", "Mute Host Audio");
      adminPrivacyAudioBtn.classList.toggle("primary", currentPrivacyAudio);
      adminPrivacyAudioBtn.setAttribute("aria-pressed", String(currentPrivacyAudio));
    }
    if (adminPrivacyDndBtn) {
      adminPrivacyDndBtn.textContent = currentPrivacyDnd
        ? `${t("host_dnd", "Host DND")}: ${onWord}`
        : t("host_dnd", "Host DND");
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
      adminMuteAllBtn.textContent = clientsMuted
        ? t("unmute_all_clients", "Unmute All Clients")
        : t("mute_all_clients", "Mute All Clients");
      adminMuteAllBtn.setAttribute("aria-pressed", String(clientsMuted));
    }

    const sections = buildStatusSections(data, {
      clientsMuted,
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
      clientsTabBtn.textContent = `${t("admin_clients", "Clients")} (${remoteClientCount})`;
    }
    if (adminClientsHeadingEl) {
      adminClientsHeadingEl.textContent = `${t("admin_clients", "Clients")} (${cachedClients.length})`;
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
        if (resp.status === 503 && data && data.error_code === "server_standby") {
          if (typeof onServerStatus === "function") {
            onServerStatus({ status: "standby" });
          }
          return;
        }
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
          const errText = data.error || `HTTP ${resp.status}`;
          if (errText !== lastAdminHttpErr) {
            lastAdminHttpErr = errText;
            showToast(errText);
          }
        }
        return;
      }
      lastAdminHttpErr = "";
      if (adminConnDown) {
        adminConnDown = false;
        if (typeof onServerStatus === "function") {
          onServerStatus({ status: "running" });
        }
        showToast("Reconnected to server");
      }
      renderAdminState(data);
    } catch (_) {
      if (!adminStatusCardsEl.children.length) {
        adminStatusCardsEl.textContent = "Failed to fetch admin telemetry.";
      } else if (!adminConnDown) {
        adminConnDown = true;
        if (typeof onServerStatus === "function") {
          onServerStatus({ status: "stopped" });
        } else {
          showToast("Connection hiccup — retrying…");
        }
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
    const configTab = document.getElementById("admin-tab-config");
    if (configTab) {
      configTab.hidden = tabName !== "config";
    }
    document.getElementById("admin-tab-clients").hidden = tabName !== "clients";
    document.getElementById("admin-tab-logs").hidden = tabName !== "logs";
    const aboutTab = document.getElementById("admin-tab-about");
    if (aboutTab) {
      aboutTab.hidden = tabName !== "about";
    }
    if (tabName === "logs") {
      logPanel.onTabShown();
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
    titleEl.textContent = t("admin_console", "Admin Console");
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
      loadAdminState({ includeLogs: activeAdminTab === "logs" });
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

  function _resetQualityToAuto() {
    currentQualityAuto = true;
    const autoTarget = 75;
    syncPreviewQualityUi({ auto: true, quality: currentQualityValue, effective_quality: autoTarget });
    _animateQualityTo(_qualityToPct(autoTarget));
    postAdmin(
      "preview-quality",
      { auto: true, quality: currentQualityValue },
      "Preview quality set to Smart Auto",
      adminQualityAutoBtn
    );
  }

  if (adminQualityAutoBtn) {
    adminQualityAutoBtn.addEventListener("click", _resetQualityToAuto);
  }

  function _commitManualQuality(rawVal, { snap = true, immediatePost = false } = {}) {
    const clamped = Math.max(QUALITY_MIN, Math.min(QUALITY_MAX, Number(rawVal) || 75));
    const snapped = snap ? Math.round(clamped / 5) * 5 : Math.round(clamped);
    currentQualityValue = snapped;
    currentQualityAuto = false;
    if (adminQualitySlider) {
      adminQualitySlider.value = String(snapped);
    }
    syncPreviewQualityUi({ auto: false, quality: snapped, effective_quality: snapped });
    _animateQualityTo(_qualityToPct(clamped));
    clearTimeout(qualityDebounceTimer);
    if (immediatePost) {
      _animateQualityTo(_qualityToPct(snapped));
      postAdmin("preview-quality", { auto: false, quality: snapped }, "");
    } else {
      qualityDebounceTimer = setTimeout(() => {
        postAdmin("preview-quality", { auto: false, quality: snapped }, "");
      }, 160);
    }
  }

  if (adminQualityBarEl) {
    const _clientXToQuality = (clientX) => {
      const rect = adminQualityBarEl.getBoundingClientRect();
      const pad = GOO_PAD_X;
      const span = Math.max(1, rect.width - pad * 2);
      const frac = Math.max(0, Math.min(1, (clientX - rect.left - pad) / span));
      return QUALITY_MIN + frac * QUALITY_SPAN;
    };
    adminQualityBarEl.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 && ev.pointerType === "mouse") return;
      ev.preventDefault();
      qualityDragActive = true;
      adminQualityBarEl.classList.add("is-dragging");
      if (typeof adminQualityBarEl.setPointerCapture === "function") {
        try {
          adminQualityBarEl.setPointerCapture(ev.pointerId);
        } catch (_) {}
      }
      _commitManualQuality(_clientXToQuality(ev.clientX), { snap: false, immediatePost: false });
    });
    adminQualityBarEl.addEventListener("pointermove", (ev) => {
      if (!qualityDragActive) return;
      ev.preventDefault();
      _commitManualQuality(_clientXToQuality(ev.clientX), { snap: false, immediatePost: false });
    });
    const _endQualityDrag = (ev) => {
      if (!qualityDragActive) return;
      qualityDragActive = false;
      adminQualityBarEl.classList.remove("is-dragging");
      if (ev && ev.type === "pointercancel") {
        syncPreviewQualityUi({
          auto: currentQualityAuto,
          quality: currentQualityValue,
          effective_quality: currentQualityValue,
        });
        return;
      }
      if (ev && typeof ev.clientX === "number") {
        _commitManualQuality(_clientXToQuality(ev.clientX), { snap: true, immediatePost: true });
      }
    };
    adminQualityBarEl.addEventListener("pointerup", _endQualityDrag);
    adminQualityBarEl.addEventListener("pointercancel", _endQualityDrag);
    adminQualityBarEl.addEventListener("keydown", (ev) => {
      const base = currentQualityAuto ? 75 : currentQualityValue;
      const step = ev.shiftKey ? 10 : 5;
      if (ev.key === "ArrowRight" || ev.key === "ArrowUp") {
        ev.preventDefault();
        _commitManualQuality(base + step, { snap: true, immediatePost: true });
      } else if (ev.key === "ArrowLeft" || ev.key === "ArrowDown") {
        ev.preventDefault();
        _commitManualQuality(base - step, { snap: true, immediatePost: true });
      } else if (ev.key === "Home") {
        ev.preventDefault();
        _commitManualQuality(QUALITY_MIN, { snap: true, immediatePost: true });
      } else if (ev.key === "End") {
        ev.preventDefault();
        _commitManualQuality(QUALITY_MAX, { snap: true, immediatePost: true });
      } else if (ev.key === "r" || ev.key === "R") {
        ev.preventDefault();
        _resetQualityToAuto();
      }
    });
  }

  if (adminQualitySlider) {
    adminQualitySlider.addEventListener("input", () => {
      const val = Number.parseInt(adminQualitySlider.value, 10) || 75;
      _commitManualQuality(val, { snap: true, immediatePost: false });
    });
  }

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
  if (adminClientSearchModeEl) {
    adminClientSearchModeEl.querySelectorAll("[data-search-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = normalizeSearchMode(btn.getAttribute("data-search-mode"));
        if (nextMode === clientSearchMode) {
          return;
        }
        clientSearchMode = nextMode;
        syncClientSearchModeButtons();
        refreshClientsView();
      });
    });
  }
  if (typeof window !== "undefined") {
    window.addEventListener("slider:searchmodechange", (ev) => {
      const nextMode = normalizeSearchMode(ev && ev.detail ? ev.detail.mode : loadDefaultSearchMode());
      if (nextMode !== clientSearchMode) {
        clientSearchMode = nextMode;
        syncClientSearchModeButtons();
        refreshClientsView();
      }
    });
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
        { action: next ? "enable" : "disable" },
        next ? "Rehearsal armed — configure target & press Start when ready" : "Rehearsal disabled",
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
        next ? "Host audio streaming enabled" : "Host audio streaming disabled",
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

  if (adminRoomModeSeg) {
    adminRoomModeSeg.querySelectorAll("[data-room-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.getAttribute("data-room-mode");
        const wantLock = mode === "single";
        if (wantLock === currentLockIp) {
          return;
        }
        postAdmin(
          "ip-lock",
          { lock_ip: wantLock },
          wantLock ? "Single-Client mode enabled" : "Multi-Client mode enabled",
          btn
        );
      });
    });
  }

  if (adminResetAdminBtn) {
    adminResetAdminBtn.addEventListener("click", async () => {
      const ok = await modals.confirmAction({
        title: "Reset claimed Admin?",
        message: "Clear the current Admin claim so the next Admin QR scan can claim Admin rights.",
        confirmLabel: "Reset Admin",
        danger: true,
        triggerEl: adminResetAdminBtn,
      });
      if (!ok) return;
      postAdmin("reset-admin", {}, "Admin claim reset", adminResetAdminBtn);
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
      adminReportRedactBtn.textContent = `${t("redact_ip_mac", "Redact IP/MAC")}: ${reportRedactPii ? t("on", "On") : t("off", "Off")}`;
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
      const typed = adminPinInput ? adminPinInput.value.trim() : "";
      if (typed && (typed.length < 4 || typed.length > 8)) {
        showToast("Join PIN must be 4 to 8 characters");
        return;
      }
      if (currentPinEnabled && typed && typed !== currentPinValue) {
        postAdmin(
          "security/pin",
          { enabled: true, pin: typed },
          `Join PIN updated to ${typed}`,
          adminPinToggleBtn
        );
        if (adminPinInput) adminPinInput.value = "";
        return;
      }
      const next = !currentPinEnabled;
      const body = next && typed ? { enabled: true, pin: typed } : { enabled: next };
      postAdmin(
        "security/pin",
        body,
        next ? "Join PIN enabled (Admin stays unlocked)" : "Join PIN disabled",
        adminPinToggleBtn
      );
      if (next && adminPinInput) {
        adminPinInput.value = "";
      }
    });
  }

  function syncRotateKickUi() {
    if (adminRotateKickToggle) {
      adminRotateKickToggle.setAttribute("aria-pressed", String(rotateKickGuests));
      adminRotateKickToggle.classList.toggle("danger", rotateKickGuests);
      adminRotateKickToggle.title =
        "Disconnects all connected non-admin clients immediately on token rotate instead of granting a 60s grace window.";
      adminRotateKickToggle.textContent = `${t("disconnect_on_rotate", "Disconnect on rotate")}: ${rotateKickGuests ? t("on", "On") : t("off", "Off")}`;
    }
    if (adminRotateTokenBtn) {
      adminRotateTokenBtn.textContent = rotateKickGuests
        ? `${t("rotate_token", "Rotate Token")} (${t("action_disconnect", "Disconnect")})`
        : `${t("rotate_token", "Rotate Token")} (60s)`;
    }
  }
  syncRotateKickUi();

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
        title: kick ? "Rotate token and disconnect clients?" : "Rotate session token?",
        message: kick
          ? "Generate a brand-new URL token and disconnect every non-admin client (co-presenters, moderators, and viewers) right now. Active admins stay connected; others must scan the new QR."
          : "Generate a brand-new URL token for the next talk. Existing devices keep working for a 60s grace window.",
        confirmLabel: kick ? "Rotate & Disconnect" : "Rotate Token",
        danger: kick,
        triggerEl: adminRotateTokenBtn,
      });
      if (!ok) return;
      const res = await postAdmin(
        "security/rotate-token",
        { grace_seconds: kick ? 0 : 60, kick_guests: kick },
        kick ? "Token rotated — non-admin clients disconnected" : "Token rotated (60s grace window)",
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

  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      syncRotateKickUi();
      syncReportExportLinks();
      adminClientSortDropdown.sync();
      if (checkAdminRoute() && titleEl) {
        titleEl.textContent = t("admin_console", "Admin Console");
      }
      if (lastAdminStateData && isCurrentAdmin) {
        lastStatusLayoutKey = "";
        lastTrustedSig = "";
        lastPendingQaSig = "";
        renderAdminState(lastAdminStateData);
      }
    });
  }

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
    confirmAction: modals.confirmAction,
    closeConfirmModal: modals.closeConfirmModal,
    renderAdminRoute,
    stopPolling,
    isModalOpen: modals.isModalOpen,
    transferModalElement: modals.transferModalElement,
    inviteModalElement: modals.inviteModalElement,
    confirmModalElement: modals.confirmModalElement,
    refreshIfOpen() {
      if (checkAdminRoute() && isCurrentAdmin) {
        return loadAdminState({ includeLogs: activeAdminTab === "logs" });
      }
      return Promise.resolve();
    },
  };
}
