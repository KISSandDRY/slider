// Stateful paginated Logs tab controller for Admin Console

import {
  MAX_WEB_LOG_WINDOW,
  appendLogsIncremental,
  prependLogsWithAnchor,
  renderFilteredLogs,
} from "./admin_logs.js";
import { bindSearchClear, enhanceSelectDropdown } from "./dom_utils.js";
import { t } from "./i18n.js";
import { loadDefaultSearchMode, normalizeSearchMode, saveDefaultSearchMode } from "./search_utils.js";

export function createAdminLogPanelController({
  basePath,
  showToast,
  onAuthRevoked,
  confirmAction,
}) {
  const adminLogLevelEl = document.getElementById("admin-log-level");
  const adminLogLevelDropdown = enhanceSelectDropdown(adminLogLevelEl);
  const adminLogSearchEl = document.getElementById("admin-log-search");
  const adminLogSearchClearBtn = document.getElementById("admin-log-search-clear");
  const adminLogSearchModeEl = document.getElementById("admin-log-search-mode");
  const adminLogsWrapBtn = document.getElementById("admin-logs-wrap-btn");
  const adminLogsFollowBtn = document.getElementById("admin-logs-follow-btn");
  const adminLogsLockSvg = document.getElementById("admin-logs-lock-svg");
  const adminLogsExportBtn = document.getElementById("admin-logs-export-btn");
  const adminLogsClearBtn = document.getElementById("admin-logs-clear-btn");
  const adminLogsCountEl = document.getElementById("admin-logs-count");
  const adminLogsTopBtn = document.getElementById("admin-logs-top-btn");
  const adminLogsLiveBtn = document.getElementById("admin-logs-live-btn");
  const adminLogsFeedEl = document.getElementById("admin-logs-feed");

  let lastLogSeq = 0;
  let loadedOnce = false;
  let logGeneration = -1;
  let logTotalCount = 0;
  let logHasOlder = false;
  let logHasNewer = false;
  let logLoading = false;
  let logRequestSeq = 0;
  let logAbortController = null;
  let suppressLogScroll = false;
  let logSearchPending = false;
  let logSearchDebounce = null;
  let cachedLogs = [];
  let wrapLines = true;
  let lockToLatest = true;
  let searchMode = loadDefaultSearchMode();

  function syncSearchModeButtons() {
    if (!adminLogSearchModeEl) {
      return;
    }
    adminLogSearchModeEl.querySelectorAll("[data-search-mode]").forEach((btn) => {
      const active = btn.getAttribute("data-search-mode") === searchMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }
  syncSearchModeButtons();

  function findTopVisibleAnchor() {
    if (!adminLogsFeedEl || !adminLogsFeedEl.children || adminLogsFeedEl.children.length === 0) {
      return null;
    }
    const scrollTop = adminLogsFeedEl.scrollTop || 0;
    for (const child of Array.from(adminLogsFeedEl.children)) {
      const top = Number(child.offsetTop) || 0;
      const height = Number(child.offsetHeight) || 0;
      if (top + height >= scrollTop) {
        return {
          seq: child.dataset ? child.dataset.seq : null,
          delta: scrollTop - top,
        };
      }
    }
    return null;
  }

  function restoreVisibleAnchor(anchor) {
    if (!anchor || !anchor.seq || !adminLogsFeedEl) {
      return;
    }
    const target = Array.from(adminLogsFeedEl.children).find(
      (child) => child.dataset && String(child.dataset.seq) === String(anchor.seq)
    );
    if (target) {
      adminLogsFeedEl.scrollTop = Math.max(0, (Number(target.offsetTop) || 0) + (anchor.delta || 0));
    }
  }

  function toggleWrapLines() {
    const anchor = findTopVisibleAnchor();
    const wasAtBottom =
      adminLogsFeedEl &&
      adminLogsFeedEl.scrollHeight - adminLogsFeedEl.scrollTop - adminLogsFeedEl.clientHeight < 24;
    wrapLines = !wrapLines;
    withSuppressedLogScroll(() => {
      syncLogModeButtons();
      if (lockToLatest && wasAtBottom && adminLogsFeedEl) {
        adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
      } else {
        restoreVisibleAnchor(anchor);
      }
    });
  }

  function exportLogsFile() {
    const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
    const q = encodeURIComponent((adminLogSearchEl.value || "").trim());
    const link = document.createElement("a");
    link.href = `${basePath}/api/admin/logs/export?level=${level}&q=${q}&search_mode=${encodeURIComponent(searchMode)}`;
    link.download = `slider-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  async function requestClearLogs(triggerEl = null) {
    const ok = await confirmAction({
      title: "Clear buffered logs?",
      message: "Remove all buffered server log lines from this session.",
      confirmLabel: "Clear Logs",
      danger: true,
      triggerEl,
    });
    if (!ok) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/logs/clear`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      lastLogSeq = 0;
      cachedLogs = [];
      logTotalCount = 0;
      logHasOlder = false;
      logHasNewer = false;
      refreshLogsView();
      showToast("Logs cleared");
    } catch (_) {
      showToast("Failed to clear logs");
    }
  }

  function syncLogModeButtons() {
    if (adminLogsWrapBtn) {
      const wrapTip = wrapLines ? t("wrap_lines", "Wrap: On") : t("wrap_off", "Wrap: Off");
      adminLogsWrapBtn.classList.toggle("primary", wrapLines);
      adminLogsWrapBtn.setAttribute("aria-pressed", String(wrapLines));
      adminLogsWrapBtn.setAttribute("aria-label", wrapTip);
      adminLogsWrapBtn.title = wrapTip;
      if (!adminLogsWrapBtn.querySelector || !adminLogsWrapBtn.querySelector("svg")) {
        adminLogsWrapBtn.textContent = wrapTip;
      }
    }
    if (adminLogsFollowBtn) {
      const stateWord = lockToLatest ? t("on", "On") : t("off", "Off");
      const tip = `${t("lock_latest", "Lock Latest")}: ${stateWord}`;
      adminLogsFollowBtn.classList.toggle("primary", lockToLatest);
      adminLogsFollowBtn.setAttribute("aria-pressed", String(lockToLatest));
      adminLogsFollowBtn.setAttribute("aria-label", tip);
      adminLogsFollowBtn.title = tip;
      if (adminLogsLockSvg) {
        const shackle = adminLogsLockSvg.querySelector("path");
        if (shackle) {
          shackle.setAttribute(
            "d",
            lockToLatest ? "M8 11V7a4 4 0 0 1 8 0v4" : "M8 11V7a4 4 0 0 1 7.6-1.6"
          );
        }
      } else {
        adminLogsFollowBtn.textContent = tip;
      }
    }
    if (adminLogsFeedEl && adminLogsFeedEl.classList) {
      adminLogsFeedEl.classList.toggle("is-nowrap", !wrapLines);
    }
  }

  function updateLogsMetaBar() {
    if (adminLogsCountEl) {
      const shown = cachedLogs.length;
      const total = Math.max(shown, logTotalCount);
      const qActive = Boolean((adminLogSearchEl.value || "").trim());
      if (total === 0 && shown === 0) {
        adminLogsCountEl.textContent = "0 logs";
      } else if (qActive) {
        adminLogsCountEl.textContent = `Showing ${shown} matches (${total} total logs)`;
      } else if (logHasNewer) {
        adminLogsCountEl.textContent = `History window: ${shown} of ${total} logs`;
      } else {
        adminLogsCountEl.textContent = `Showing ${shown} of ${total} logs`;
      }
    }
    if (adminLogsTopBtn) {
      adminLogsTopBtn.hidden = !logHasOlder;
      adminLogsTopBtn.disabled = logLoading;
    }
    if (adminLogsLiveBtn) {
      adminLogsLiveBtn.hidden = !logHasNewer;
      adminLogsLiveBtn.disabled = logLoading;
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

  function scrollFeedToBottom() {
    if (!adminLogsFeedEl) {
      return;
    }
    const snapBottom = () => {
      if (!adminLogsFeedEl) return;
      adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
    };
    withSuppressedLogScroll(() => {
      snapBottom();
      if (typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => {
          withSuppressedLogScroll(snapBottom);
        });
      }
    });
  }

  function refreshLogsView({ forceBottom = false } = {}) {
    renderFilteredLogs({
      feedEl: adminLogsFeedEl,
      searchEl: adminLogSearchEl,
      logs: cachedLogs,
      autoScroll: lockToLatest,
      forceScrollBottom: forceBottom && lockToLatest,
      fuzzy: searchMode === "fuzzy",
    });
    if (forceBottom && lockToLatest) {
      scrollFeedToBottom();
    }
    updateLogsMetaBar();
  }

  function applyBeforePage(entries, data) {
    logHasOlder = Boolean(data.has_older);
    if (entries.length === 0) {
      updateLogsMetaBar();
      return;
    }
    const oldestSeq = cachedLogs.length ? Number(cachedLogs[0].seq || 0) : Infinity;
    const older = entries.filter((e) => Number(e.seq || 0) < oldestSeq);
    if (older.length > 0) {
      cachedLogs = [...older, ...cachedLogs];
      if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
        cachedLogs = cachedLogs.slice(0, MAX_WEB_LOG_WINDOW);
        logHasNewer = true;
      }
      withSuppressedLogScroll(() => {
        if (!(adminLogSearchEl.value || "").trim()) {
          const trimmed = prependLogsWithAnchor({
            feedEl: adminLogsFeedEl,
            olderEntries: older,
            maxDomNodes: MAX_WEB_LOG_WINDOW,
          });
          if (trimmed > 0) {
            logHasNewer = true;
          }
        } else {
          refreshLogsView();
        }
      });
    }
    updateLogsMetaBar();
  }

  function applyAfterPage(entries, data) {
    logHasNewer = Boolean(data.has_newer);
    if (entries.length === 0) {
      updateLogsMetaBar();
      return;
    }
    const newestSeq = cachedLogs.length ? Number(cachedLogs[cachedLogs.length - 1].seq || 0) : 0;
    const newer = entries.filter((e) => Number(e.seq || 0) > newestSeq);
    if (newer.length > 0) {
      cachedLogs.push(...newer);
      if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
        cachedLogs = cachedLogs.slice(-MAX_WEB_LOG_WINDOW);
        logHasOlder = true;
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
            logHasOlder = true;
          }
        } else {
          refreshLogsView();
        }
        adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
      });
    }
    updateLogsMetaBar();
  }

  function applyLiveAppend(entries) {
    if (entries.length > 0) {
      const prevMaxSeq = cachedLogs.length ? Number(cachedLogs[cachedLogs.length - 1].seq || 0) : 0;
      const fresh = entries.filter((e) => Number(e.seq || 0) > prevMaxSeq);
      if (fresh.length > 0) {
        cachedLogs.push(...fresh);
        if (cachedLogs.length > MAX_WEB_LOG_WINDOW) {
          cachedLogs = cachedLogs.slice(-MAX_WEB_LOG_WINDOW);
          logHasOlder = true;
        }
        withSuppressedLogScroll(() => {
          if (!(adminLogSearchEl.value || "").trim()) {
            appendLogsIncremental({
              feedEl: adminLogsFeedEl,
              newEntries: fresh,
              maxDomNodes: MAX_WEB_LOG_WINDOW,
              autoScroll: lockToLatest,
            });
          } else {
            refreshLogsView();
          }
        });
      }
    }
    updateLogsMetaBar();
  }

  async function load({ reset = false, before = 0, after = 0, fromStart = false } = {}) {
    const isLivePoll = !reset && !fromStart && before === 0 && after === 0;
    if (isLivePoll && (logLoading || logHasNewer || logSearchPending)) {
      return;
    }
    if (logLoading && (before > 0 || after > 0)) {
      return;
    }
    if (reset || fromStart) {
      clearTimeout(logSearchDebounce);
      logSearchPending = false;
      if (logAbortController) {
        logAbortController.abort();
      }
      lastLogSeq = 0;
      cachedLogs = [];
      logHasOlder = false;
      logHasNewer = false;
    }
    const reqSeq = ++logRequestSeq;
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    logAbortController = controller;
    logLoading = true;
    updateLogsMetaBar();
    try {
      const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
      const queryText = encodeURIComponent((adminLogSearchEl.value || "").trim());
      const useFromStart = fromStart || after > 0;
      const sinceParam = after > 0 ? after : reset || fromStart || before > 0 ? 0 : lastLogSeq;
      const url =
        `${basePath}/api/admin/logs?since=${sinceParam}&before=${before}` +
        `&from_start=${useFromStart ? "1" : "0"}&level=${level}&q=${queryText}` +
        `&search_mode=${encodeURIComponent(searchMode)}&limit=250`;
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
          if (onAuthRevoked) {
            onAuthRevoked();
          }
          showToast(data.error || "Admin session expired");
          return;
        }
        if (reset || fromStart) {
          adminLogsFeedEl.textContent = data.error || `HTTP ${resp.status}`;
        }
        return;
      }

      const gen = typeof data.generation === "number" ? data.generation : logGeneration;
      if (!reset && !fromStart && logGeneration >= 0 && gen !== logGeneration) {
        logGeneration = gen;
        logLoading = false;
        return await load({ reset: true });
      }
      logGeneration = gen;
      loadedOnce = true;
      if (typeof data.latest_seq === "number") {
        lastLogSeq = Math.max(lastLogSeq, data.latest_seq);
      }
      if (typeof data.total_count === "number") {
        logTotalCount = data.total_count;
      }

      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (before > 0) {
        applyBeforePage(entries, data);
      } else if (after > 0) {
        applyAfterPage(entries, data);
      } else if (fromStart) {
        cachedLogs = entries;
        logHasOlder = Boolean(data.has_older);
        logHasNewer = Boolean(data.has_newer);
        withSuppressedLogScroll(() => {
          refreshLogsView();
          adminLogsFeedEl.scrollTop = 0;
        });
      } else if (reset) {
        cachedLogs = entries.slice(-MAX_WEB_LOG_WINDOW);
        logHasOlder = Boolean(data.has_older);
        logHasNewer = false;
        refreshLogsView({ forceBottom: true });
      } else {
        applyLiveAppend(entries);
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
        logLoading = false;
        if (logAbortController === controller) {
          logAbortController = null;
        }
        updateLogsMetaBar();
      }
    }
  }

  adminLogLevelEl.addEventListener("change", () => load({ reset: true }));
  bindSearchClear(adminLogSearchEl, adminLogSearchClearBtn, () => {
    clearTimeout(logSearchDebounce);
    logSearchPending = false;
    load({ reset: true });
  });
  adminLogSearchEl.addEventListener("input", () => {
    logSearchPending = true;
    refreshLogsView();
    clearTimeout(logSearchDebounce);
    logSearchDebounce = setTimeout(() => {
      logSearchPending = false;
      load({ reset: true });
    }, 200);
  });
  if (adminLogsExportBtn) {
    adminLogsExportBtn.addEventListener("click", exportLogsFile);
  }
  if (adminLogsTopBtn) {
    adminLogsTopBtn.addEventListener("click", () => load({ fromStart: true }));
  }
  if (adminLogsWrapBtn) {
    adminLogsWrapBtn.addEventListener("click", toggleWrapLines);
  }
  if (adminLogsFollowBtn) {
    adminLogsFollowBtn.addEventListener("click", () => {
      lockToLatest = !lockToLatest;
      syncLogModeButtons();
      if (lockToLatest && adminLogsFeedEl) {
        if (logHasNewer) {
          load({ reset: true });
        } else {
          withSuppressedLogScroll(() => {
            adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
          });
        }
      }
    });
  }
  syncLogModeButtons();
  if (adminLogsLiveBtn) {
    adminLogsLiveBtn.addEventListener("click", () => {
      lockToLatest = true;
      syncLogModeButtons();
      load({ reset: true });
    });
  }
  if (adminLogsFeedEl) {
    adminLogsFeedEl.addEventListener(
      "scroll",
      () => {
        if (suppressLogScroll || logSearchPending || logLoading) {
          return;
        }
        const distFromBottom =
          adminLogsFeedEl.scrollHeight - adminLogsFeedEl.scrollTop - adminLogsFeedEl.clientHeight;
        const atBottom = distFromBottom < 28;
        if (!atBottom && lockToLatest) {
          lockToLatest = false;
          syncLogModeButtons();
        }
        if (adminLogsFeedEl.scrollTop <= 96 && logHasOlder && cachedLogs.length > 0) {
          load({ before: Number(cachedLogs[0].seq || 0) });
        } else if (distFromBottom <= 96 && logHasNewer && cachedLogs.length > 0) {
          load({ after: Number(cachedLogs[cachedLogs.length - 1].seq || 0) });
        }
      },
      { passive: true }
    );
  }
  if (adminLogsClearBtn) {
    adminLogsClearBtn.addEventListener("click", () => requestClearLogs(adminLogsClearBtn));
  }

  function resetSession() {
    clearTimeout(logSearchDebounce);
    logSearchDebounce = null;
    logSearchPending = false;
    logRequestSeq += 1;
    if (logAbortController) {
      logAbortController.abort();
      logAbortController = null;
    }
    logLoading = false;
    loadedOnce = false;
    lastLogSeq = 0;
    logGeneration = -1;
    logTotalCount = 0;
    logHasOlder = false;
    logHasNewer = false;
    lockToLatest = true;
    cachedLogs = [];
    syncLogModeButtons();
    if (adminLogLevelEl) {
      adminLogLevelDropdown.sync();
    }
    if (adminLogsFeedEl) {
      adminLogsFeedEl.replaceChildren();
    }
    updateLogsMetaBar();
  }

  if (adminLogSearchModeEl) {
    adminLogSearchModeEl.querySelectorAll("[data-search-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = normalizeSearchMode(btn.getAttribute("data-search-mode"));
        if (nextMode === searchMode) {
          return;
        }
        searchMode = saveDefaultSearchMode(nextMode);
        syncSearchModeButtons();
        if (typeof window !== "undefined") {
          window.dispatchEvent(new CustomEvent("slider:searchmodechange", { detail: { mode: searchMode } }));
        }
        refreshLogsView();
        load({ reset: true });
      });
    });
  }

  if (typeof window !== "undefined") {
    window.addEventListener("slider:searchmodechange", (ev) => {
      const nextMode = normalizeSearchMode(ev && ev.detail ? ev.detail.mode : loadDefaultSearchMode());
      if (nextMode !== searchMode) {
        searchMode = nextMode;
        syncSearchModeButtons();
        refreshLogsView();
        if (loadedOnce) {
          load({ reset: true });
        }
      }
    });
    window.addEventListener("slider:localechange", () => {
      syncLogModeButtons();
      updateLogsMetaBar();
    });
  }

  function onTabShown() {
    syncLogModeButtons();
    if (lockToLatest && !logHasNewer) {
      scrollFeedToBottom();
    }
  }

  return {
    load,
    onTabShown,
    resetSession,
    hasLoadedOnce: () => loadedOnce,
  };
}
