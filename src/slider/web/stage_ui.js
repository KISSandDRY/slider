// Theme/i18n settings, Deep-Link Views (Q&A, Confidence Monitor, Captions/Notes),
// Stage Handoff & Queue, Ephemeral Quick Reactions, and LAN Diagnostics / Telemetry.

import { el, enhanceSelectDropdown, safeStorageGet, safeStorageSet } from "./dom_utils.js";
import { getLocale, initI18n, setLocale, t } from "./i18n.js";
import { formatDuration } from "./presenter_qa_rehearsal.js";

const THEME_KEY = "slider_theme";
const DEEP_LINK_VIEWS = new Set(["presenter", "qa", "confidence", "captions"]);

export function detectDeepLinkView(pathname, search = "") {
  const cleanPath = String(pathname || "").replace(/\/+$/, "");
  if (/\/qa$/.test(cleanPath)) return "qa";
  if (/\/confidence$/.test(cleanPath)) return "confidence";
  if (/\/captions$/.test(cleanPath)) return "captions";
  try {
    const params = new URLSearchParams(search || "");
    const v = (params.get("view") || "").trim().toLowerCase();
    if (DEEP_LINK_VIEWS.has(v)) return v;
  } catch (_) {}
  return "presenter";
}

export function applyColorTheme(choice) {
  const norm = choice === "light" || choice === "system" ? choice : "dark";
  safeStorageSet(typeof localStorage !== "undefined" ? localStorage : null, THEME_KEY, norm);
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.dataset.theme = norm;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      const isLight =
        norm === "light" ||
        (norm === "system" &&
          typeof window !== "undefined" &&
          typeof window.matchMedia === "function" &&
          window.matchMedia("(prefers-color-scheme: light)").matches);
      meta.setAttribute("content", isLight ? "#f4f6fa" : "#0f1115");
    }
  }
  return norm;
}

export function createStageUiController({
  basePath,
  isAdminRoute = () => false,
  isWsOpen = () => false,
  hasEventSource = () => false,
  showToast,
  haptic,
  openSettings,
  openQaInline,
  getMyClientIp = () => "",
  getIsAdmin = () => false,
  getRehearsalLive = () => null,
}) {
  const checkAdminRoute = typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);

  const netPill = document.getElementById("net-pill");
  const netPillText = document.getElementById("net-pill-text");
  const handoffPill = document.getElementById("handoff-pill");
  const handoffPillText = document.getElementById("handoff-pill-text");
  const handoffBanner = document.getElementById("handoff-banner");
  const handoffBannerText = document.getElementById("handoff-banner-text");
  const handoffBannerActions = document.getElementById("handoff-banner-actions");
  const reactionsBar = document.getElementById("reactions-bar");

  const confidenceView = document.getElementById("confidence-view");
  const confidenceClock = document.getElementById("confidence-clock");
  const confidenceClockBadge = document.getElementById("confidence-clock-badge");
  const confidenceNextSpeaker = document.getElementById("confidence-next-speaker");
  const confidenceSlideBadge = document.getElementById("confidence-slide-badge");
  const confidenceNextBadge = document.getElementById("confidence-next-badge");
  const confidenceCurImg = document.getElementById("confidence-cur-img");
  const confidenceCurEmpty = document.getElementById("confidence-cur-empty");
  const confidenceNextImg = document.getElementById("confidence-next-img");
  const confidenceNextEmpty = document.getElementById("confidence-next-empty");
  const confidenceNotesBody = document.getElementById("confidence-notes-body");

  const captionsView = document.getElementById("captions-view");
  const captionsSlideBadge = document.getElementById("captions-slide-badge");
  const captionsNotesBody = document.getElementById("captions-notes-body");
  const captionsFontDec = document.getElementById("captions-font-dec");
  const captionsFontInc = document.getElementById("captions-font-inc");
  const captionsOledBtn = document.getElementById("captions-oled-btn");

  const themeSeg = document.getElementById("settings-theme-seg");
  const langSelect = document.getElementById("settings-lang-select");
  const langDropdown = enhanceSelectDropdown(langSelect);

  const handoffStatusEl = document.getElementById("settings-handoff-status");
  const handoffReqBtn = document.getElementById("settings-handoff-req-btn");
  const handoffCancelBtn = document.getElementById("settings-handoff-cancel-btn");
  const handoffQueueEl = document.getElementById("settings-handoff-queue");

  const netSummaryEl = document.getElementById("settings-net-summary");
  const testConnBtn = document.getElementById("settings-test-conn-btn");
  const testConnResultEl = document.getElementById("settings-test-conn-result");
  const telemetryPreEl = document.getElementById("settings-telemetry-pre");

  let activeView = detectDeepLinkView(
    typeof window !== "undefined" && window.location ? window.location.pathname : "",
    typeof window !== "undefined" && window.location ? window.location.search : ""
  );
  let lastRttMs = null;
  let lastTransport = "ws";
  let reactionsEnabled = true;
  let latestHandoff = null;
  let latestState = null;
  let captionsFontPx = 22;
  let captionsOled = false;
  let confidenceTickTimer = null;

  // Initialize Theme & i18n cleanly at startup.
  const savedTheme = safeStorageGet(typeof localStorage !== "undefined" ? localStorage : null, THEME_KEY) || "dark";
  applyColorTheme(savedTheme);
  initI18n();

  function syncThemeButtons(choice) {
    if (!themeSeg) return;
    for (const btn of themeSeg.querySelectorAll("[data-theme-choice]")) {
      const active = btn.getAttribute("data-theme-choice") === choice;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }
  syncThemeButtons(savedTheme);
  if (langSelect) {
    langSelect.value = getLocale();
    langDropdown.sync();
  }

  if (themeSeg) {
    themeSeg.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-theme-choice]") : null;
      if (!btn) return;
      const choice = applyColorTheme(btn.getAttribute("data-theme-choice"));
      syncThemeButtons(choice);
    });
  }
  if (langSelect) {
    langSelect.addEventListener("change", () => {
      setLocale(langSelect.value);
    });
  }

  function applyViewMode(viewName) {
    activeView = DEEP_LINK_VIEWS.has(viewName) ? viewName : "presenter";
    const isAdmin = checkAdminRoute();
    document.body.classList.remove("view-qa", "view-confidence", "view-captions");
    if (!isAdmin && activeView !== "presenter") {
      document.body.classList.add(`view-${activeView}`);
    }
    if (confidenceView) {
      confidenceView.hidden = isAdmin || activeView !== "confidence";
    }
    if (captionsView) {
      captionsView.hidden = isAdmin || activeView !== "captions";
    }
    if (!isAdmin && activeView === "qa" && openQaInline) {
      openQaInline();
    }
    if (!isAdmin && activeView === "confidence") {
      if (!confidenceTickTimer) {
        confidenceTickTimer = setInterval(renderConfidenceClock, 1000);
      }
      renderConfidenceClock();
    } else if (confidenceTickTimer) {
      clearInterval(confidenceTickTimer);
      confidenceTickTimer = null;
    }
  }

  function renderConfidenceClock() {
    if (!confidenceClock || !confidenceView || confidenceView.hidden) return;
    const reh = getRehearsalLive();
    if (!reh || !reh.state) {
      confidenceClock.textContent = "00:00";
      confidenceClock.className = "confidence-clock";
      if (confidenceClockBadge) confidenceClockBadge.hidden = true;
      return;
    }
    const { state, elapsed } = reh;
    const targetS = typeof state.target_s === "number" ? state.target_s : null;
    const isOver = Boolean(targetS !== null && elapsed.total > targetS);
    const wrapWindow = Number(state.wrap_up_seconds) || 60;
    const isWrap = Boolean(targetS !== null && (isOver || targetS - elapsed.total <= wrapWindow));
    if (targetS !== null) {
      const rem = targetS - elapsed.total;
      confidenceClock.textContent =
        rem >= 0 ? formatDuration(rem) : `+${formatDuration(Math.abs(rem))}`;
    } else {
      confidenceClock.textContent = formatDuration(elapsed.total);
    }
    confidenceClock.className = `confidence-clock${isOver ? " is-overtime" : isWrap ? " is-wrapup" : ""}`;
    if (confidenceClockBadge) {
      confidenceClockBadge.hidden = !(isOver || isWrap);
      confidenceClockBadge.className = `confidence-clock-badge${isOver ? " is-overtime" : ""}`;
      confidenceClockBadge.textContent = isOver ? t("overtime", "Overtime") : t("wrap_up", "Wrap up soon!");
    }
  }

  function renderConfidenceAndCaptions(state) {
    if (!state) return;
    const cur = state.current_slide || 1;
    const total = state.total_slides || null;
    const slideTxt = total ? `Slide ${cur} / ${total}` : `Slide ${cur}`;
    const notesText = String(state.current_notes || "").trim();
    if (confidenceSlideBadge) confidenceSlideBadge.textContent = slideTxt;
    if (captionsSlideBadge) captionsSlideBadge.textContent = slideTxt;
    if (confidenceNotesBody) {
      confidenceNotesBody.textContent = notesText || "No speaker notes on this slide.";
      confidenceNotesBody.classList.toggle("is-empty", !notesText);
    }
    if (captionsNotesBody) {
      captionsNotesBody.textContent = notesText || "No speaker notes on this slide.";
      captionsNotesBody.classList.toggle("is-empty", !notesText);
    }
    if (confidenceCurImg) {
      const hasCur = Boolean(state.preview_available || (state.deck_id && state.thumbs_ready));
      confidenceCurImg.hidden = !hasCur;
      if (confidenceCurEmpty) confidenceCurEmpty.hidden = hasCur;
      if (hasCur) {
        const src =
          state.preview_source === "deck" && state.thumbs_ready && state.deck_id
            ? `${basePath}/api/slides/${cur}/thumb?d=${state.deck_id}`
            : `${basePath}/api/preview?v=${state.preview_version || 0}`;
        if (confidenceCurImg.getAttribute("src") !== src) {
          confidenceCurImg.src = src;
        }
      }
    }
    if (confidenceNextImg && confidenceNextEmpty) {
      const nextNum = cur + 1;
      const hasNext = Boolean(state.deck_id && state.thumbs_ready && total && nextNum <= total);
      if (confidenceNextBadge) {
        confidenceNextBadge.textContent = hasNext ? `Slide ${nextNum}` : "End";
      }
      confidenceNextImg.hidden = !hasNext;
      confidenceNextEmpty.hidden = hasNext;
      if (hasNext) {
        const nextSrc = `${basePath}/api/slides/${nextNum}/thumb?d=${state.deck_id}`;
        if (confidenceNextImg.getAttribute("src") !== nextSrc) {
          confidenceNextImg.src = nextSrc;
        }
      }
    }
    renderConfidenceClock();
  }

  if (captionsFontDec && captionsNotesBody) {
    captionsFontDec.addEventListener("click", () => {
      captionsFontPx = Math.max(14, captionsFontPx - 2);
      captionsNotesBody.style.fontSize = `${captionsFontPx}px`;
    });
  }
  if (captionsFontInc && captionsNotesBody) {
    captionsFontInc.addEventListener("click", () => {
      captionsFontPx = Math.min(40, captionsFontPx + 2);
      captionsNotesBody.style.fontSize = `${captionsFontPx}px`;
    });
  }
  if (captionsOledBtn && captionsNotesBody) {
    captionsOledBtn.addEventListener("click", () => {
      captionsOled = !captionsOled;
      captionsOledBtn.classList.toggle("primary", captionsOled);
      captionsOledBtn.setAttribute("aria-pressed", String(captionsOled));
      captionsNotesBody.classList.toggle("is-oled", captionsOled);
    });
  }

  function renderHandoff(handoff) {
    latestHandoff = handoff;
    if (!handoff) return;
    const myIp = getMyClientIp();
    const isAdmin = getIsAdmin();
    const queue = Array.isArray(handoff.queue) ? handoff.queue : [];
    const inQueue = Boolean(myIp && queue.some((q) => q.ip === myIp));
    const isActive = Boolean(myIp && handoff.active_ip === myIp);
    const activeLabel = handoff.active_name || "Host";
    const nextLabel = handoff.next_name || "";

    if (handoffPill) {
      const showPill = !checkAdminRoute() && (queue.length > 0 || Boolean(nextLabel) || Boolean(handoff.active_ip));
      handoffPill.hidden = !showPill;
      if (handoffPillText) {
        handoffPillText.textContent = queue.length > 0 ? `Stage (${queue.length})` : "Stage";
      }
    }
    if (confidenceNextSpeaker) {
      confidenceNextSpeaker.hidden = !nextLabel;
      confidenceNextSpeaker.textContent = nextLabel ? `${t("next_speaker", "Next Speaker")}: ${nextLabel}` : "";
    }
    if (handoffBanner && handoffBannerText && handoffBannerActions) {
      const showBanner = !checkAdminRoute() && (Boolean(nextLabel) || queue.length > 0);
      handoffBanner.hidden = !showBanner;
      if (showBanner) {
        handoffBannerText.textContent = nextLabel
          ? `On stage: ${activeLabel} • ${t("next_speaker", "Next Speaker")}: ${nextLabel}`
          : `On stage: ${activeLabel} • ${queue.length} waiting`;
        handoffBannerActions.replaceChildren();
        if ((isAdmin || isActive) && queue.length > 0) {
          const nextReq = queue[0];
          const passBtn = el("button", {
            type: "button",
            className: "mini-btn primary",
            text: `${t("pass_control", "Pass Control")} → ${nextReq.name}`,
          });
          passBtn.addEventListener("click", () => postHandoff("pass", { ip: nextReq.ip }));
          handoffBannerActions.appendChild(passBtn);
        }
      }
    }
    if (handoffStatusEl) {
      handoffStatusEl.textContent = nextLabel
        ? `On stage: ${activeLabel} • Next: ${nextLabel}`
        : `On stage: ${activeLabel}`;
    }
    if (handoffReqBtn) handoffReqBtn.hidden = inQueue || isActive;
    if (handoffCancelBtn) handoffCancelBtn.hidden = !inQueue;
    if (handoffQueueEl) {
      const frag = document.createDocumentFragment();
      for (const entry of queue) {
        const row = el("div", { className: "handoff-queue-row" }, el("span", { text: entry.name }));
        if (isAdmin || isActive) {
          const btn = el("button", {
            type: "button",
            className: "mini-btn primary",
            text: t("pass_control", "Pass Control"),
          });
          btn.addEventListener("click", () => postHandoff("pass", { ip: entry.ip }));
          row.appendChild(btn);
        }
        frag.appendChild(row);
      }
      handoffQueueEl.replaceChildren(frag);
    }
  }

  async function postHandoff(action, payload = {}) {
    try {
      const resp = await fetch(`${basePath}/api/handoff/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      renderHandoff(data);
    } catch (_) {
      showToast("Stage handoff request failed");
    }
  }

  if (handoffPill && openSettings) {
    handoffPill.addEventListener("click", () => {
      haptic();
      openSettings(handoffPill);
    });
  }
  if (handoffReqBtn) {
    handoffReqBtn.addEventListener("click", () => postHandoff("request"));
  }
  if (handoffCancelBtn) {
    handoffCancelBtn.addEventListener("click", () => postHandoff("cancel"));
  }

  function renderReactions(snap) {
    if (!reactionsBar) return;
    if (snap && snap.enabled !== undefined) {
      reactionsEnabled = Boolean(snap.enabled);
    }
    reactionsBar.hidden = checkAdminRoute() || !reactionsEnabled;
    const counts = (snap && snap.counts) || {};
    for (const btn of reactionsBar.querySelectorAll("[data-reaction]")) {
      const kind = btn.getAttribute("data-reaction");
      const val = Number(counts[kind]) || 0;
      const countEl = btn.querySelector("[data-reaction-count]");
      if (countEl) countEl.textContent = String(val);
      btn.classList.toggle("has-pulses", val > 0);
    }
  }

  if (reactionsBar) {
    reactionsBar.addEventListener("click", async (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-reaction]") : null;
      if (!btn) return;
      haptic();
      const kind = btn.getAttribute("data-reaction");
      try {
        const resp = await fetch(`${basePath}/api/reactions`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          showToast(data.error || `HTTP ${resp.status}`);
          return;
        }
        renderReactions(data);
      } catch (_) {}
    });
  }

  function updateNetworkIndicator({ rttMs = lastRttMs, transport = null } = {}) {
    if (typeof rttMs === "number" && Number.isFinite(rttMs)) {
      lastRttMs = Math.round(rttMs);
    }
    if (transport) {
      lastTransport = transport;
    } else if (isWsOpen()) {
      lastTransport = "ws";
    } else if (hasEventSource()) {
      lastTransport = "sse";
    } else {
      lastTransport = "poll";
    }
    const labelMap = { ws: "WS", sse: "SSE", poll: "Poll" };
    const tLabel = labelMap[lastTransport] || "LAN";
    const rttTxt = lastRttMs !== null ? ` · ${lastRttMs}ms` : "";
    if (netPill && netPillText) {
      netPill.hidden = checkAdminRoute();
      netPillText.textContent = `${tLabel}${rttTxt}`;
      netPill.classList.toggle("is-fallback", lastTransport !== "ws");
    }
    if (netSummaryEl) {
      netSummaryEl.textContent = `Transport: ${tLabel}${rttTxt}`;
    }
  }

  if (netPill && openSettings) {
    netPill.addEventListener("click", () => {
      haptic();
      openSettings(netPill);
    });
  }

  async function runConnectionTest() {
    if (!testConnBtn) return;
    testConnBtn.disabled = true;
    if (testConnResultEl) {
      testConnResultEl.hidden = false;
      testConnResultEl.textContent = "Testing LAN latency & throughput…";
    }
    try {
      const rtts = [];
      for (let i = 0; i < 3; i += 1) {
        const t0 = performance.now();
        const r = await fetch(`${basePath}/api/ping`, { cache: "no-store" });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        await r.json();
        rtts.push(performance.now() - t0);
      }
      const avgMs = Math.round(rtts.reduce((a, b) => a + b, 0) / rtts.length);
      const tBw = performance.now();
      const bwResp = await fetch(`${basePath}/api/ping?bytes=16384`, { cache: "no-store" });
      const bwText = await bwResp.text();
      const bwSec = Math.max(0.001, (performance.now() - tBw) / 1000);
      const mbps = (((bwText.length * 8) / bwSec) / 1_000_000).toFixed(1);
      updateNetworkIndicator({ rttMs: avgMs });
      const telResp = await fetch(`${basePath}/api/telemetry`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rtt_ms: avgMs, transport: lastTransport }),
      });
      const telData = await telResp.json().catch(() => ({}));
      if (telemetryPreEl && telData.telemetry) {
        telemetryPreEl.textContent = JSON.stringify(telData.telemetry, null, 2);
      }
      const verdict = avgMs <= 60 ? "Excellent" : avgMs <= 180 ? "Good" : "High latency";
      if (testConnResultEl) {
        testConnResultEl.textContent = `${verdict} • Avg RTT: ${avgMs}ms • ~${mbps} Mbps • Transport: ${lastTransport.toUpperCase()}`;
      }
    } catch (err) {
      if (testConnResultEl) {
        testConnResultEl.textContent = `Test failed: ${(err && err.message) || "Server unreachable"}`;
      }
    } finally {
      testConnBtn.disabled = false;
    }
  }

  if (testConnBtn) {
    testConnBtn.addEventListener("click", runConnectionTest);
  }

  return {
    applyConfig(config) {
      if (config && config.reactions_enabled !== undefined) {
        reactionsEnabled = Boolean(config.reactions_enabled);
      }
      applyViewMode(activeView);
      renderReactions(null);
      updateNetworkIndicator();
    },
    syncFromState(state) {
      latestState = state;
      if (state.reactions) renderReactions(state.reactions);
      if (state.stage_handoff) renderHandoff(state.stage_handoff);
      renderConfidenceAndCaptions(state);
    },
    renderReactions,
    renderHandoff,
    updateNetworkIndicator,
    applyViewMode,
    getActiveView: () => activeView,
    hideForAdmin() {
      applyViewMode(activeView);
      if (netPill) netPill.hidden = true;
      if (handoffPill) handoffPill.hidden = true;
      if (handoffBanner) handoffBanner.hidden = true;
      if (reactionsBar) reactionsBar.hidden = true;
    },
  };
}
