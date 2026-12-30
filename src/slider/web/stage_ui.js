// Theme/i18n settings, Deep-Link Views (Q&A, Confidence Monitor, Captions/Notes),
// Stage Handoff & Queue, Ephemeral Quick Reactions, and LAN Diagnostics / Telemetry.

import { el, enhanceSelectDropdown, safeStorageGet, safeStorageSet, syncPreviewSurfaceBar } from "./dom_utils.js";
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
  onNetworkStats,
  getMyClientIp = () => "",
  getIsAdmin = () => false,
  getRehearsalLive = () => null,
}) {
  const checkAdminRoute = typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);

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

  const handoffGroupEl = document.getElementById("settings-handoff-group");
  const handoffStatusEl = document.getElementById("settings-handoff-status");
  const handoffReqBtn = document.getElementById("settings-handoff-req-btn");
  const handoffCancelBtn = document.getElementById("settings-handoff-cancel-btn");
  const handoffQueueEl = document.getElementById("settings-handoff-queue");
  const remoteAudioBtn = document.getElementById("remote-audio-btn");

  const netSummaryEl = document.getElementById("settings-net-summary");
  const netDotEl = document.getElementById("settings-net-dot");
  const testConnBtn = document.getElementById("settings-test-conn-btn");
  const testConnResultEl = document.getElementById("settings-test-conn-result");
  const telemetryPreEl = document.getElementById("settings-telemetry-pre");
  let lastConnTestResult = null;

  let activeView = detectDeepLinkView(
    typeof window !== "undefined" && window.location ? window.location.pathname : "",
    typeof window !== "undefined" && window.location ? window.location.search : ""
  );
  let lastRttMs = null;
  let lastTransport = "ws";
  let reactionsEnabled = false;
  let reactionsAllowedInMode = false;
  let remoteAudioAllowed = false;
  let remoteAudioActive = false;
  let userMutedRemoteAudio = false;
  let audioUnlockCleanup = null;
  let audioAbort = null;
  let audioCtx = null;
  let audioAnalyser = null;
  const audioChangeListeners = [];
  let isHostClient = false;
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
      const inShow = state.presentation_phase !== "deck_open" && state.in_slideshow !== false;
      const hasCur = Boolean(inShow && (state.preview_available || (state.deck_id && state.thumbs_ready)));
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

  function clearAudioUnlockListener() {
    if (typeof audioUnlockCleanup === "function") {
      audioUnlockCleanup();
      audioUnlockCleanup = null;
    }
  }

  function armAutoplayUnlock(ctx) {
    clearAudioUnlockListener();
    if (!ctx || ctx.state !== "suspended" || typeof document === "undefined") {
      return;
    }
    if (remoteAudioBtn) {
      remoteAudioBtn.textContent = "Audio: Tap to unmute";
    }
    const onGesture = () => {
      clearAudioUnlockListener();
      if (!remoteAudioActive || audioCtx !== ctx) {
        return;
      }
      if (typeof ctx.resume === "function") {
        ctx
          .resume()
          .then(() => {
            if (remoteAudioActive && remoteAudioBtn && audioCtx === ctx) {
              remoteAudioBtn.textContent = "Audio: On";
            }
          })
          .catch(() => {});
      }
    };
    document.addEventListener("pointerdown", onGesture, { capture: true, once: true });
    document.addEventListener("keydown", onGesture, { capture: true, once: true });
    audioUnlockCleanup = () => {
      document.removeEventListener("pointerdown", onGesture, { capture: true });
      document.removeEventListener("keydown", onGesture, { capture: true });
    };
  }

  function notifyAudioStateChange() {
    const info = {
      allowed: remoteAudioAllowed,
      active: remoteAudioActive,
      analyser: audioAnalyser,
    };
    for (const cb of audioChangeListeners) {
      try {
        cb(info);
      } catch (_) {}
    }
  }

  function stopRemoteAudio() {
    remoteAudioActive = false;
    audioAnalyser = null;
    clearAudioUnlockListener();
    if (audioAbort) {
      audioAbort.abort();
      audioAbort = null;
    }
    if (audioCtx && typeof audioCtx.close === "function") {
      try {
        audioCtx.close();
      } catch (_) {}
      audioCtx = null;
    }
    if (remoteAudioBtn) {
      remoteAudioBtn.classList.remove("primary", "active");
      remoteAudioBtn.setAttribute("aria-pressed", "false");
      remoteAudioBtn.textContent = "Audio: Off";
    }
    notifyAudioStateChange();
  }

  async function startRemoteAudio({ auto = false } = {}) {
    if (!remoteAudioAllowed || isHostClient) {
      return;
    }
    const AudioCtx =
      typeof window !== "undefined" ? window.AudioContext || window.webkitAudioContext : null;
    if (!AudioCtx) {
      if (!auto) {
        showToast("WebAudio unavailable in this browser");
      }
      return;
    }
    stopRemoteAudio();
    remoteAudioActive = true;
    if (remoteAudioBtn) {
      remoteAudioBtn.classList.add("primary", "active");
      remoteAudioBtn.setAttribute("aria-pressed", "true");
      remoteAudioBtn.textContent = "Audio: On";
    }
    const ctrl = new AbortController();
    audioAbort = ctrl;
    // Use native device sample rate so Android/iOS/desktop WebAudio never throws NotSupportedError;
    // AudioContext automatically resamples 24kHz PCM buffers cleanly.
    const ctx = new AudioCtx();
    audioCtx = ctx;
    if (typeof ctx.createAnalyser === "function") {
      const an = ctx.createAnalyser();
      an.fftSize = 128;
      an.smoothingTimeConstant = 0.86;
      an.connect(ctx.destination);
      audioAnalyser = an;
    } else {
      audioAnalyser = null;
    }
    notifyAudioStateChange();
    if (ctx.state === "suspended" && typeof ctx.resume === "function") {
      ctx
        .resume()
        .then(() => {
          if (ctx.state === "suspended" && remoteAudioActive && audioCtx === ctx) {
            armAutoplayUnlock(ctx);
          }
        })
        .catch(() => {
          if (remoteAudioActive && audioCtx === ctx) {
            armAutoplayUnlock(ctx);
          }
        });
    }
    let nextPlayAt = ctx.currentTime + 0.08;
    let leftover = new Uint8Array(0);
    try {
      const resp = await fetch(`${basePath}/api/audio/stream`, {
        signal: ctrl.signal,
        cache: "no-store",
      });
      if (!resp.ok || !resp.body) {
        const err = await resp.json().catch(() => ({}));
        if (!auto) {
          showToast(err.error || "Host audio stream unavailable");
        }
        stopRemoteAudio();
        return;
      }
      if (ctx.state === "suspended" && typeof ctx.resume === "function") {
        await ctx.resume().catch(() => {});
        if (ctx.state === "suspended" && remoteAudioActive && audioCtx === ctx) {
          armAutoplayUnlock(ctx);
        }
      }
      const reader = resp.body.getReader();
      while (remoteAudioActive) {
        const { done, value } = await reader.read();
        if (done || !value || !remoteAudioActive) {
          break;
        }
        const merged = new Uint8Array(leftover.length + value.length);
        merged.set(leftover, 0);
        merged.set(value, leftover.length);
        const usable = merged.length - (merged.length % 2);
        leftover = merged.subarray(usable);
        if (usable <= 0) {
          continue;
        }
        const sampleCount = usable / 2;
        const view = new DataView(merged.buffer, merged.byteOffset, usable);
        const buf = ctx.createBuffer(1, sampleCount, 24000);
        const chan = buf.getChannelData(0);
        for (let i = 0; i < sampleCount; i += 1) {
          chan[i] = view.getInt16(i * 2, true) / 32768;
        }
        const nowT = ctx.currentTime;
        if (nextPlayAt < nowT || nextPlayAt > nowT + 0.35) {
          nextPlayAt = nowT + 0.06;
        }
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.connect(audioAnalyser || ctx.destination);
        src.start(nextPlayAt);
        nextPlayAt += buf.duration;
      }
    } catch (err) {
      if (err && err.name !== "AbortError") {
        showToast("Audio stream disconnected");
      }
    } finally {
      if (audioAbort === ctrl) {
        stopRemoteAudio();
      }
    }
  }

  function syncRemoteAudioUi(audioInfo, allowAudioInMode) {
    const enabled = Boolean(
      audioInfo && audioInfo.enabled && audioInfo.available && allowAudioInMode && !isHostClient
    );
    remoteAudioAllowed = enabled;
    if (remoteAudioBtn) {
      remoteAudioBtn.hidden = !enabled;
    }
    syncPreviewSurfaceBar();
    if (!enabled) {
      if (remoteAudioActive) {
        stopRemoteAudio();
      }
      userMutedRemoteAudio = false;
      notifyAudioStateChange();
      return;
    }
    if (!remoteAudioActive && !userMutedRemoteAudio) {
      startRemoteAudio({ auto: true });
    } else {
      notifyAudioStateChange();
    }
  }

  if (remoteAudioBtn) {
    remoteAudioBtn.addEventListener("click", () => {
      haptic();
      if (remoteAudioActive && audioCtx && audioCtx.state === "suspended") {
        if (typeof audioCtx.resume === "function") {
          audioCtx
            .resume()
            .then(() => {
              clearAudioUnlockListener();
              if (remoteAudioActive && remoteAudioBtn) {
                remoteAudioBtn.textContent = "Audio: On";
              }
            })
            .catch(() => {});
        }
        return;
      }
      if (remoteAudioActive) {
        userMutedRemoteAudio = true;
        stopRemoteAudio();
      } else {
        userMutedRemoteAudio = false;
        startRemoteAudio({ auto: false });
      }
    });
  }

  function renderHandoff(handoff) {
    latestHandoff = handoff;
    if (!handoff) return;
    const myIp = getMyClientIp();
    const isAdmin = getIsAdmin();
    const handoffEnabled = handoff.enabled === true;
    const peerCount = typeof handoff.peer_count === "number" ? handoff.peer_count : 2;
    const queue = Array.isArray(handoff.queue) ? handoff.queue : [];
    const inQueue = Boolean(myIp && queue.some((q) => q.ip === myIp));
    const isActive = Boolean(myIp && handoff.active_ip === myIp);
    const activeLabel = handoff.active_name || "Any presenter";
    const nextLabel = handoff.next_name || "";
    const hasPeers = peerCount > 1;

    if (handoffGroupEl) {
      handoffGroupEl.hidden = !handoffEnabled || (!isAdmin && !hasPeers);
    }

    if (handoffPill) {
      const showPill =
        handoffEnabled &&
        !checkAdminRoute() &&
        (queue.length > 0 || Boolean(nextLabel) || Boolean(handoff.active_ip));
      handoffPill.hidden = !showPill;
      if (handoffPillText) {
        handoffPillText.textContent = queue.length > 0 ? `Stage (${queue.length})` : "Stage";
      }
    }
    if (confidenceNextSpeaker) {
      confidenceNextSpeaker.hidden = !handoffEnabled || !nextLabel;
      confidenceNextSpeaker.textContent = nextLabel ? `${t("next_speaker", "Next Speaker")}: ${nextLabel}` : "";
    }
    if (handoffBanner && handoffBannerText && handoffBannerActions) {
      const showBanner = handoffEnabled && !checkAdminRoute() && (Boolean(nextLabel) || queue.length > 0);
      handoffBanner.hidden = !showBanner;
      if (showBanner) {
        handoffBannerText.textContent = nextLabel
          ? `On stage: ${activeLabel} • ${t("next_speaker", "Next Speaker")}: ${nextLabel}`
          : `On stage: ${activeLabel} • ${queue.length} waiting`;
        handoffBannerActions.replaceChildren();
        const nextReq = queue.find((q) => q.ip !== myIp);
        if ((isAdmin || isActive) && nextReq) {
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
    if (handoffReqBtn) handoffReqBtn.hidden = !handoffEnabled || isHostClient || !hasPeers || inQueue || isActive;
    if (handoffCancelBtn) handoffCancelBtn.hidden = !handoffEnabled || !inQueue;
    if (handoffQueueEl) {
      const frag = document.createDocumentFragment();
      for (const entry of queue) {
        const row = el("div", { className: "handoff-queue-row" }, el("span", { text: entry.name }));
        if ((isAdmin || isActive) && entry.ip !== myIp) {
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
    const showReactions = !checkAdminRoute() && reactionsEnabled && (reactionsAllowedInMode || activeView === "qa");
    reactionsBar.hidden = !showReactions;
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
    const labelMap = { ws: "WebSocket", sse: "SSE", poll: t("diag_polling", "Polling") };
    const tLabel = labelMap[lastTransport] || "LAN";
    const rttTxt = lastRttMs !== null ? ` · ${lastRttMs} ms` : "";
    if (netSummaryEl) {
      netSummaryEl.textContent = `${tLabel}${rttTxt}`;
    }
    if (netDotEl) {
      netDotEl.className = `lan-diag-dot is-${lastTransport}`;
    }
    if (typeof onNetworkStats === "function") {
      onNetworkStats({ rttMs: lastRttMs, transport: lastTransport });
    }
  }

  function renderConnTestCard(result) {
    if (!testConnResultEl) return;
    if (!result) {
      testConnResultEl.hidden = true;
      return;
    }
    testConnResultEl.hidden = false;
    if (result.testing) {
      testConnResultEl.className = "lan-diag-card is-testing";
      testConnResultEl.replaceChildren(
        el("span", { text: t("diag_running_probes", "Running 4× LAN latency & throughput probes…") })
      );
      return;
    }
    if (result.error) {
      testConnResultEl.className = "lan-diag-card is-error";
      testConnResultEl.replaceChildren(
        el("span", { text: `${t("diag_test_failed", "Test failed")}: ${result.error}` })
      );
      return;
    }
    testConnResultEl.className = "lan-diag-card";
    const verdictKeyMap = {
      excellent: ["diag_excellent", "Excellent", ""],
      good: ["diag_good", "Good", "is-good"],
      fair: ["diag_fair", "Fair", "is-fair"],
      degraded: ["diag_degraded", "Degraded", "is-degraded"],
    };
    const [vKey, vFallback, vCls] = verdictKeyMap[result.verdictKey] || verdictKeyMap.good;
    const head = el(
      "div",
      { className: "lan-diag-head" },
      el("span", { className: `lan-diag-verdict${vCls ? ` ${vCls}` : ""}`, text: t(vKey, vFallback) }),
      el("span", {
        className: "lan-diag-probes",
        text: `${t("diag_probes", "Probes")}: ${result.okCount}/${result.totalProbes} · ${result.transport.toUpperCase()} v${result.protoVer}`,
      })
    );
    const makeTile = (label, value, sub) =>
      el(
        "div",
        { className: "lan-diag-tile" },
        el("span", { className: "lan-diag-tile-k", text: label }),
        el("span", { className: "lan-diag-tile-v", text: value }),
        sub ? el("span", { className: "lan-diag-tile-sub", text: sub }) : null
      );
    const transportName =
      result.transport === "ws"
        ? "WebSocket"
        : result.transport === "sse"
          ? "SSE"
          : t("diag_polling", "Polling");
    const grid = el(
      "div",
      { className: "lan-diag-grid" },
      makeTile(
        t("diag_latency", "Latency"),
        `${result.avgMs} ms`,
        `${t("diag_min_max", "min")} ${result.minMs} / ${result.maxMs} ms`
      ),
      makeTile(
        t("diag_jitter", "Jitter"),
        `±${result.jitterMs} ms`,
        result.jitterMs <= 15
          ? t("diag_stable", "Stable link")
          : t("diag_variable", "Variable link")
      ),
      makeTile(
        t("diag_throughput", "Throughput"),
        `${result.mbps} Mbps`,
        t("diag_payload_probe", "24 KB LAN probe")
      ),
      makeTile(
        t("diag_transport", "Transport"),
        transportName,
        `${t("diag_protocol", "Protocol")} v${result.protoVer}`
      )
    );
    testConnResultEl.replaceChildren(head, grid);
  }

  let connTestCooldownUntil = 0;
  let connTestCooldownTimer = null;

  function startConnTestCooldown(seconds = 5) {
    const secs = Math.max(2, Math.ceil(Number(seconds) || 5));
    connTestCooldownUntil = Date.now() + secs * 1000;
    if (connTestCooldownTimer) {
      clearInterval(connTestCooldownTimer);
    }
    const tick = () => {
      if (!testConnBtn) return;
      const rem = Math.ceil((connTestCooldownUntil - Date.now()) / 1000);
      if (rem <= 0) {
        clearInterval(connTestCooldownTimer);
        connTestCooldownTimer = null;
        testConnBtn.disabled = false;
        testConnBtn.textContent = t("test_connection", "Test Connection");
      } else {
        testConnBtn.disabled = true;
        testConnBtn.textContent = `${t("test_connection", "Test Connection")} (${rem}s)`;
      }
    };
    tick();
    connTestCooldownTimer = setInterval(tick, 500);
  }

  async function runConnectionTest() {
    if (!testConnBtn) return;
    if (Date.now() < connTestCooldownUntil) {
      return;
    }
    testConnBtn.disabled = true;
    testConnBtn.textContent = t("diag_testing", "Testing…");
    lastConnTestResult = { testing: true };
    renderConnTestCard(lastConnTestResult);
    let cooldownS = 5;
    try {
      const rtts = [];
      let protoVer = 2;
      let okCount = 0;
      const totalProbes = 4;
      for (let i = 0; i < totalProbes; i += 1) {
        const t0 = performance.now();
        const r = await fetch(`${basePath}/api/ping`, { cache: "no-store" });
        if (r.status === 429) {
          const errData = await r.json().catch(() => ({}));
          cooldownS = Number(errData.retry_after_s) || 5;
          throw new Error(errData.error || `Rate limited — retry in ${cooldownS}s`);
        }
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const pData = await r.json().catch(() => ({}));
        if (pData && pData.protocol_version) {
          protoVer = pData.protocol_version;
        }
        rtts.push(performance.now() - t0);
        okCount += 1;
      }
      const minMs = Math.round(Math.min(...rtts));
      const maxMs = Math.round(Math.max(...rtts));
      const avgMs = Math.round(rtts.reduce((a, b) => a + b, 0) / rtts.length);
      const diffs = rtts.slice(1).map((v, idx) => Math.abs(v - rtts[idx]));
      const jitterMs = diffs.length
        ? Math.round(diffs.reduce((a, b) => a + b, 0) / diffs.length)
        : 0;
      const tBw = performance.now();
      const bwResp = await fetch(`${basePath}/api/ping?bytes=24576`, { cache: "no-store" });
      if (bwResp.status === 429) {
        const errData = await bwResp.json().catch(() => ({}));
        cooldownS = Number(errData.retry_after_s) || 5;
        throw new Error(errData.error || `Rate limited — retry in ${cooldownS}s`);
      }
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
      const verdictKey =
        avgMs <= 40 && jitterMs <= 15
          ? "excellent"
          : avgMs <= 120
            ? "good"
            : avgMs <= 250
              ? "fair"
              : "degraded";
      lastConnTestResult = {
        verdictKey,
        avgMs,
        minMs,
        maxMs,
        jitterMs,
        mbps,
        okCount,
        totalProbes,
        transport: lastTransport,
        protoVer,
      };
      renderConnTestCard(lastConnTestResult);
    } catch (err) {
      lastConnTestResult = {
        error: (err && err.message) || t("server_unreachable", "Server unreachable"),
      };
      renderConnTestCard(lastConnTestResult);
    } finally {
      startConnTestCooldown(cooldownS);
    }
  }

  if (testConnBtn) {
    testConnBtn.addEventListener("click", runConnectionTest);
  }
  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      updateNetworkIndicator();
      if (lastConnTestResult) renderConnTestCard(lastConnTestResult);
      if (latestHandoff) renderHandoff(latestHandoff);
      if (latestState) renderConfidenceAndCaptions(latestState);
      if (remoteAudioBtn) {
        remoteAudioBtn.textContent = remoteAudioActive
          ? `${t("audio_label", "Audio")}: ${t("on", "On")}`
          : `${t("audio_label", "Audio")}: ${t("off", "Off")}`;
      }
    });
  }

  let allowAudioInMode = false;

  return {
    applyConfig(config) {
      if (config && config.reactions_enabled !== undefined) {
        reactionsEnabled = Boolean(config.reactions_enabled);
      }
      isHostClient = Boolean(config && config.is_host_client);
      reactionsAllowedInMode = Boolean(config && config.presentation_hud && !config.pointer_mode);
      allowAudioInMode = Boolean(config && (config.pointer_mode || config.mode === "media"));
      syncRemoteAudioUi(config && config.remote_audio, allowAudioInMode);
      applyViewMode(activeView);
      renderReactions(null);
      if (latestHandoff) {
        renderHandoff(latestHandoff);
      } else if (handoffGroupEl && config && config.stage_handoff_enabled === false) {
        handoffGroupEl.hidden = true;
      }
      updateNetworkIndicator();
    },
    syncFromState(state) {
      if (!state || typeof state !== "object") {
        return;
      }
      const isPartialAudioOnly =
        state.mode === undefined &&
        state.pointer_mode === undefined &&
        state.current_slide === undefined &&
        state.remote_audio !== undefined;
      if (state.mode !== undefined || state.pointer_mode !== undefined) {
        allowAudioInMode = Boolean(state.pointer_mode || state.mode === "media");
      }
      latestState = latestState ? { ...latestState, ...state } : { ...state };
      if (state.reactions) renderReactions(state.reactions);
      if (state.stage_handoff) renderHandoff(state.stage_handoff);
      if (state.remote_audio) {
        syncRemoteAudioUi(state.remote_audio, allowAudioInMode);
      }
      if (!isPartialAudioOnly) {
        renderConfidenceAndCaptions(latestState);
      }
    },
    renderReactions,
    renderHandoff,
    updateNetworkIndicator,
    applyViewMode,
    getActiveView: () => activeView,
    getAudioAnalyser: () => audioAnalyser,
    isRemoteAudioActive: () => remoteAudioActive,
    isRemoteAudioAllowed: () => remoteAudioAllowed,
    toggleRemoteAudio() {
      if (!remoteAudioAllowed) return false;
      if (remoteAudioActive) {
        userMutedRemoteAudio = true;
        stopRemoteAudio();
      } else {
        userMutedRemoteAudio = false;
        startRemoteAudio({ auto: false });
      }
      return remoteAudioActive;
    },
    onAudioStateChange(cb) {
      if (typeof cb === "function") {
        audioChangeListeners.push(cb);
      }
    },
    hideForAdmin() {
      stopRemoteAudio();
      applyViewMode(activeView);
      if (handoffPill) handoffPill.hidden = true;
      if (handoffBanner) handoffBanner.hidden = true;
      if (reactionsBar) reactionsBar.hidden = true;
    },
  };
}
