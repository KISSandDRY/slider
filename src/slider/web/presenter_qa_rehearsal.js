// Opt-in Rehearsal pacing analytics modal and Live Audience Q&A inbox controller

import { el, isModalVisible, safeStorageGet, safeStorageSet } from "./dom_utils.js";
import { t } from "./i18n.js";

const REHEARSAL_TARGET_KEY = "slider_rehearsal_target_min";
const MAX_QA_LEN = 1024;

export function formatDuration(rawSeconds) {
  const secs = Math.max(0, Math.floor(Number(rawSeconds) || 0));
  const hrs = Math.floor(secs / 3600);
  const mins = Math.floor((secs % 3600) / 60);
  const rem = secs % 60;
  const mm = String(mins).padStart(2, "0");
  const ss = String(rem).padStart(2, "0");
  return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`;
}

export function formatPaceSummary(rehearsal, liveTotalSeconds = null) {
  if (!rehearsal || !rehearsal.enabled) {
    return { text: "Idle", status: "idle" };
  }
  if (rehearsal.paused) {
    return { text: "Paused", status: "idle" };
  }
  if (rehearsal.running === false) {
    return { text: "Ready", status: "idle" };
  }
  const hasLive = typeof liveTotalSeconds === "number" && Number.isFinite(liveTotalSeconds);
  const targetS = typeof rehearsal.target_s === "number" ? rehearsal.target_s : null;
  const totalSlides = Number(rehearsal.total_slides) || 0;
  const curSlide = Math.max(1, Number(rehearsal.current_slide) || 1);

  if (hasLive && targetS !== null && targetS > 0) {
    if (totalSlides >= 2) {
      const progress = Math.min(1, Math.max(0, (curSlide - 1) / totalSlides));
      const expectedElapsed = progress * targetS;
      const delta = liveTotalSeconds - expectedElapsed;
      const tolerance = Math.max(15, targetS * 0.05);
      const absText = formatDuration(Math.abs(delta));
      if (delta > tolerance) {
        return { text: `+${absText} behind`, status: "behind" };
      }
      if (delta < -tolerance) {
        return { text: `-${absText} ahead`, status: "ahead" };
      }
      return { text: "On pace", status: "on_track" };
    }
    if (liveTotalSeconds > targetS) {
      return { text: `+${formatDuration(liveTotalSeconds - targetS)} behind`, status: "behind" };
    }
  }

  const status = rehearsal.pace_status || "idle";
  const delta = typeof rehearsal.pace_delta_s === "number" ? rehearsal.pace_delta_s : null;
  if (delta === null) {
    if (rehearsal.paused) {
      return { text: "Paused", status: "idle" };
    }
    return { text: rehearsal.running ? "Tracking" : "Ready", status: "on_track" };
  }
  const absText = formatDuration(Math.abs(delta));
  if (status === "behind") {
    return { text: `+${absText} behind`, status: "behind" };
  }
  if (status === "ahead") {
    return { text: `-${absText} ahead`, status: "ahead" };
  }
  return { text: "On pace", status: "on_track" };
}

export function createQaRehearsalController({
  basePath,
  isAdminRoute = () => false,
  openModal,
  closeModal,
  showToast,
  haptic,
}) {
  const checkAdminRoute =
    typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);
  const rehearsalPill = document.getElementById("rehearsal-pill");
  const rehearsalPillText = document.getElementById("rehearsal-pill-text");
  const rehearsalModal = document.getElementById("rehearsal-modal");
  const rehearsalToggleBtn = document.getElementById("rehearsal-toggle-btn");
  const rehearsalResetBtn = document.getElementById("rehearsal-reset-btn");
  const rehearsalTargetInput = document.getElementById("rehearsal-target-input");
  const rehearsalWarnInput = document.getElementById("rehearsal-warn-input");
  const rehearsalTargetBtn = document.getElementById("rehearsal-target-btn");
  const rehearsalFreezeQaBtn = document.getElementById("rehearsal-freeze-qa-btn");
  const rehearsalWrapupBanner = document.getElementById("rehearsal-wrapup-banner");
  const rehearsalExportCsv = document.getElementById("rehearsal-export-csv");
  const rehearsalExportJson = document.getElementById("rehearsal-export-json");
  const rehearsalSummaryEl = document.getElementById("rehearsal-summary");
  const rehearsalBarsEl = document.getElementById("rehearsal-bars");
  const rehearsalHeroClockEl = document.getElementById("rehearsal-hero-clock");
  const rehearsalHeroTargetEl = document.getElementById("rehearsal-hero-target");
  const rehearsalHeroProgWrapEl = document.getElementById("rehearsal-hero-progress-wrap");
  const rehearsalHeroProgFillEl = document.getElementById("rehearsal-hero-progress-fill");

  const qaOpenBtn = document.getElementById("qa-open-btn");
  const qaBadgeEl = document.getElementById("qa-badge");
  const qaModal = document.getElementById("qa-modal");
  const qaForm = document.getElementById("qa-form");
  const qaTextInput = document.getElementById("qa-text-input");
  const qaIdentityPill = document.getElementById("qa-identity-pill");
  const qaCharCount = document.getElementById("qa-char-count");
  const qaSortSeg = document.getElementById("qa-sort-seg");
  const qaStatusFilterEl = document.getElementById("qa-status-filter");
  const qaAnonModBtn = document.getElementById("qa-anon-mod-btn");
  const qaTagBar = document.getElementById("qa-tag-bar");
  const qaParticipantsBar = document.getElementById("qa-participants-bar");
  const qaSubmitBtn = document.getElementById("qa-submit-btn");
  const qaListEl = document.getElementById("qa-list");
  const qaAdminBar = document.getElementById("qa-admin-bar");
  const qaClearAnsweredBtn = document.getElementById("qa-clear-answered-btn");

  let rehearsalState = null;
  let rehearsalSyncedAt = 0;
  let lastCommittedTarget = null;
  let myDisplayName = "";
  let qaState = { enabled: false, total: 0, open_count: 0, starred_count: 0, items: [] };
  const upvotedIds = new Set();
  const myQuestionIds = new Set();
  let isAdmin = false;
  let isModerator = false;
  let qaSortMode = "votes";
  let qaStatusFilter = "all";
  let qaActiveTag = "";
  let presentationHud = false;
  let tickTimer = null;
  let lastRehearsalBarsSig = "";

  const SVG_NS = "http://www.w3.org/2000/svg";
  function makeSvgIcon(paths, cls = "qa-btn-ico") {
    const createSvg =
      typeof document.createElementNS === "function"
        ? (tag) => document.createElementNS(SVG_NS, tag)
        : (tag) => document.createElement(tag);
    const svg = createSvg("svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", cls);
    for (const d of paths) {
      const p = createSvg("path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    }
    return svg;
  }

  const QA_ICONS = {
    upvote: ["M18 15l-6-6-6 6"],
    pin: ["M12 17v5", "M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16h14v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1h1V4H7v2h1a1 1 0 0 1 1 1z"],
    check: ["M20 6L9 17l-5-5"],
    jump: ["M5 12h14", "M13 5l7 7-7 7"],
    reopen: ["M3 12a9 9 0 1 0 3-6.7L3 8", "M3 3v5h5"],
    merge: ["M8 6v12", "M16 18a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", "M8 9a6 6 0 0 0 6 6h2"],
    trash: ["M3 6h18", "M8 6V4h8v2", "M19 6l-1 14H6L5 6"],
    close: ["M18 6L6 18", "M6 6l12 12"],
  };

  const canModerateQa = () => isAdmin || isModerator;

  function liveRehearsalElapsed() {
    if (!rehearsalState) {
      return { total: 0, slide: 0 };
    }
    const baseTotal = Number(rehearsalState.elapsed_s) || 0;
    const baseSlide = Number(rehearsalState.current_slide_elapsed_s) || 0;
    if (!rehearsalState.running || rehearsalState.paused || rehearsalState.qa_frozen) {
      return { total: baseTotal, slide: baseSlide };
    }
    const extra = Math.max(0, (Date.now() - rehearsalSyncedAt) / 1000);
    return { total: baseTotal + extra, slide: baseSlide + extra };
  }

  function updateRehearsalPill() {
    if (!rehearsalPill) {
      return;
    }
    const show = Boolean(!checkAdminRoute() && presentationHud && rehearsalState && rehearsalState.enabled);
    rehearsalPill.hidden = !show;
    if (!show) {
      return;
    }
    const elapsed = liveRehearsalElapsed();
    const targetS = typeof rehearsalState.target_s === "number" ? rehearsalState.target_s : null;
    const isOver = Boolean(targetS !== null && elapsed.total > targetS);
    const wrapWindow = Number(rehearsalState.wrap_up_seconds) || 60;
    const isWrap = Boolean(
      rehearsalState.running &&
        !rehearsalState.paused &&
        !rehearsalState.qa_frozen &&
        targetS !== null &&
        (isOver || targetS - elapsed.total <= wrapWindow)
    );
    if (rehearsalPillText) {
      if (isOver && targetS !== null) {
        rehearsalPillText.textContent = `+${formatDuration(elapsed.total - targetS)} OT`;
      } else {
        const targetTxt = targetS !== null ? ` / ${formatDuration(targetS)}` : "";
        rehearsalPillText.textContent = `${formatDuration(elapsed.total)}${targetTxt}`;
      }
      if (rehearsalState.qa_frozen) {
        rehearsalPillText.textContent += " ❄";
      }
    }
    const pace = formatPaceSummary(rehearsalState, elapsed.total);
    rehearsalPill.classList.remove(
      "pace-on_track",
      "pace-ahead",
      "pace-behind",
      "pace-idle",
      "is-wrapup",
      "is-overtime"
    );
    rehearsalPill.classList.add(`pace-${pace.status}`);
    if (isOver) {
      rehearsalPill.classList.add("is-overtime");
    } else if (isWrap) {
      rehearsalPill.classList.add("is-wrapup");
    }
    if (rehearsalWrapupBanner) {
      rehearsalWrapupBanner.hidden = !(isWrap || isOver);
      rehearsalWrapupBanner.textContent = isOver
        ? `${t("overtime", "Overtime")} +${formatDuration(elapsed.total - targetS)}`
        : t("wrap_up", "Wrap up soon!");
    }
  }

  function renderRehearsalModal({ tickOnly = false } = {}) {
    if (!rehearsalState || !rehearsalSummaryEl || !rehearsalBarsEl) {
      return;
    }
    const elapsed = liveRehearsalElapsed();
    const pace = formatPaceSummary(rehearsalState, elapsed.total);
    if (rehearsalToggleBtn) {
      if (rehearsalState.running && !rehearsalState.paused) {
        rehearsalToggleBtn.textContent = t("btn_pause", "Pause");
      } else if (rehearsalState.paused) {
        rehearsalToggleBtn.textContent = t("btn_resume", "Resume");
      } else {
        rehearsalToggleBtn.textContent = t("btn_start", "Start");
      }
    }
    if (!tickOnly) {
      if (rehearsalTargetInput && document.activeElement !== rehearsalTargetInput) {
        if (rehearsalState.target_minutes !== null && rehearsalState.target_minutes !== undefined) {
          rehearsalTargetInput.value = String(rehearsalState.target_minutes);
          lastCommittedTarget = rehearsalState.target_minutes;
          safeStorageSet(
            typeof localStorage !== "undefined" ? localStorage : null,
            REHEARSAL_TARGET_KEY,
            String(rehearsalState.target_minutes)
          );
        } else {
          const saved = safeStorageGet(
            typeof localStorage !== "undefined" ? localStorage : null,
            REHEARSAL_TARGET_KEY
          );
          rehearsalTargetInput.value = saved || "";
        }
      }
      if (rehearsalWarnInput && document.activeElement !== rehearsalWarnInput) {
        rehearsalWarnInput.value =
          rehearsalState.slide_warn_seconds !== null && rehearsalState.slide_warn_seconds !== undefined
            ? String(rehearsalState.slide_warn_seconds)
            : "";
      }
      if (rehearsalFreezeQaBtn) {
        const frz = Boolean(rehearsalState.freeze_during_qa);
        rehearsalFreezeQaBtn.textContent = `${t("freeze_in_qa", "Freeze in Q&A")}: ${frz ? t("on", "On") : t("off", "Off")}`;
        rehearsalFreezeQaBtn.classList.toggle("primary", frz);
        rehearsalFreezeQaBtn.setAttribute("aria-pressed", String(frz));
      }
      if (rehearsalExportCsv) {
        rehearsalExportCsv.href = `${basePath}/api/rehearsal/export?format=csv`;
      }
      if (rehearsalExportJson) {
        rehearsalExportJson.href = `${basePath}/api/rehearsal/export?format=json`;
      }
    }

    const targetS = typeof rehearsalState.target_s === "number" ? rehearsalState.target_s : null;
    const isOver = Boolean(targetS !== null && elapsed.total > targetS);
    if (rehearsalHeroClockEl) {
      rehearsalHeroClockEl.textContent = formatDuration(elapsed.total);
      rehearsalHeroClockEl.classList.toggle("is-overtime", isOver);
    }
    if (rehearsalHeroTargetEl) {
      if (targetS !== null && targetS > 0) {
        rehearsalHeroTargetEl.textContent = isOver
          ? `${t("overtime", "Overtime")} +${formatDuration(elapsed.total - targetS)} · Target ${formatDuration(targetS)}`
          : `Target ${formatDuration(targetS)} · ${pace.text}`;
      } else {
        rehearsalHeroTargetEl.textContent = pace.text;
      }
      rehearsalHeroTargetEl.classList.toggle("is-overtime", isOver);
    }
    if (rehearsalHeroProgWrapEl && rehearsalHeroProgFillEl) {
      const hasTarget = targetS !== null && targetS > 0;
      rehearsalHeroProgWrapEl.hidden = !hasTarget;
      if (hasTarget) {
        const pct = Math.min(100, Math.max(0, (elapsed.total / targetS) * 100));
        rehearsalHeroProgFillEl.style.width = `${pct.toFixed(1)}%`;
        rehearsalHeroProgFillEl.classList.toggle("is-overtime", isOver);
      }
    }

    const slideWarnS =
      typeof rehearsalState.slide_warn_seconds === "number" ? rehearsalState.slide_warn_seconds : null;
    const slideWarnLabel =
      slideWarnS !== null && elapsed.slide >= slideWarnS
        ? `${formatDuration(elapsed.slide)} ⚠`
        : formatDuration(elapsed.slide);
    const slowest = rehearsalState.slowest_slide;
    const cards = [
      ["This Slide", slideWarnLabel],
      ["Pace", pace.text],
      ["Avg / Slide", formatDuration(rehearsalState.avg_seconds_per_slide || 0)],
      [
        "Slowest",
        slowest ? `#${slowest.slide} (${formatDuration(slowest.seconds)})` : "—",
      ],
    ];
    const existingVals = rehearsalSummaryEl.querySelectorAll(".rehearsal-stat-v");
    if (existingVals.length === cards.length) {
      cards.forEach(([_label, val], idx) => {
        if (existingVals[idx].textContent !== val) {
          existingVals[idx].textContent = val;
        }
      });
    } else {
      const summaryFrag = document.createDocumentFragment();
      for (const [label, val] of cards) {
        summaryFrag.appendChild(
          el(
            "div",
            { className: "rehearsal-stat" },
            el("span", { className: "rehearsal-stat-k", text: label }),
            el("strong", { className: "rehearsal-stat-v", text: val })
          )
        );
      }
      rehearsalSummaryEl.replaceChildren(summaryFrag);
    }

    if (tickOnly && lastRehearsalBarsSig) {
      return;
    }

    const rows = Array.isArray(rehearsalState.slides) ? rehearsalState.slides : [];
    const barsSig = `${rehearsalState.current_slide || 0}|${rows
      .map((r) => `${r.slide}:${r.seconds}:${r.visits}:${r.title || ""}`)
      .join("|")}`;
    if (barsSig === lastRehearsalBarsSig && rehearsalBarsEl.children.length > 0) {
      return;
    }
    lastRehearsalBarsSig = barsSig;

    const maxSec = rows.reduce((acc, r) => Math.max(acc, Number(r.seconds) || 0), 1);
    if (rows.length === 0) {
      const empty = document.createElement("div");
      empty.className = "preview-empty";
      empty.textContent = "Advance slides while running to collect per-slide timing.";
      rehearsalBarsEl.replaceChildren(empty);
      return;
    }

    const barsFrag = document.createDocumentFragment();
    rows.forEach((row) => {
      const item = document.createElement("div");
      item.className = `rehearsal-row${row.slide === rehearsalState.current_slide ? " is-current" : ""}`;
      const meta = document.createElement("div");
      meta.className = "rehearsal-row-meta";
      const left = document.createElement("span");
      left.className = "rehearsal-row-label";
      left.textContent = row.title ? `#${row.slide} ${row.title}` : `Slide #${row.slide}`;
      const right = document.createElement("span");
      right.className = "rehearsal-row-time";
      right.textContent = `${formatDuration(row.seconds)} (${row.visits}x)`;
      meta.appendChild(left);
      meta.appendChild(right);

      const bar = document.createElement("progress");
      bar.className = "rehearsal-progress";
      bar.max = 100;
      bar.value = Math.min(100, Math.max(2, Math.round(((Number(row.seconds) || 0) / maxSec) * 100)));
      item.appendChild(meta);
      item.appendChild(bar);
      barsFrag.appendChild(item);
    });
    rehearsalBarsEl.replaceChildren(barsFrag);
  }

  function syncTicker() {
    const needsTick = Boolean(
      !checkAdminRoute() &&
        presentationHud &&
        rehearsalState &&
        rehearsalState.enabled &&
        rehearsalState.running &&
        !rehearsalState.paused
    );
    if (needsTick && tickTimer === null) {
      tickTimer = setInterval(() => {
        if (typeof document !== "undefined" && document.visibilityState === "hidden") {
          return;
        }
        updateRehearsalPill();
        if (isModalVisible(rehearsalModal)) {
          renderRehearsalModal({ tickOnly: true });
        }
      }, 1000);
    } else if (!needsTick && tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  function applyRehearsalState(snap) {
    if (!snap) {
      return;
    }
    const prevLive = liveRehearsalElapsed();
    const wasRunning = Boolean(
      rehearsalState && rehearsalState.running && !rehearsalState.paused && !rehearsalState.qa_frozen
    );
    const nowRunning = Boolean(snap.running && !snap.paused && !snap.qa_frozen);
    const incomingElapsed = Number(snap.elapsed_s) || 0;
    const isLikelyReset = incomingElapsed === 0 && !nowRunning;
    // Prevent brief SSE arrival jitter (<2.5s) from visibly snapping the running clock backward on slide changes
    if (
      wasRunning &&
      nowRunning &&
      !isLikelyReset &&
      incomingElapsed > 0 &&
      prevLive.total > incomingElapsed &&
      prevLive.total - incomingElapsed < 2.5
    ) {
      rehearsalState = { ...snap, elapsed_s: Number(prevLive.total.toFixed(1)) };
    } else {
      rehearsalState = snap;
    }
    rehearsalSyncedAt = Date.now();
    updateRehearsalPill();
    syncTicker();
    if (isModalVisible(rehearsalModal)) {
      renderRehearsalModal();
    }
  }

  async function postRehearsalAction(payload) {
    try {
      const resp = await fetch(`${basePath}/api/rehearsal`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      applyRehearsalState(data);
    } catch (_) {
      showToast("Rehearsal update failed");
    }
  }

  async function fetchRehearsal() {
    try {
      const resp = await fetch(`${basePath}/api/rehearsal`);
      if (resp.ok) {
        applyRehearsalState(await resp.json());
      }
    } catch (_) {}
  }

  function updateQaBadge() {
    if (!qaOpenBtn) {
      return;
    }
    const enabled = Boolean(!checkAdminRoute() && qaState && qaState.enabled);
    qaOpenBtn.hidden = !enabled;
    if (qaBadgeEl) {
      const count = qaState ? Number(qaState.open_count) || 0 : 0;
      qaBadgeEl.textContent = String(count);
      qaBadgeEl.hidden = count <= 0;
    }
    if (qaAdminBar) {
      qaAdminBar.hidden = !isAdmin;
    }
  }

  async function postQaRequest(path, payload, { personal = false } = {}) {
    try {
      const resp = await fetch(`${basePath}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return null;
      }
      if (data.qa) {
        applyQaState(data.qa, { personal });
      }
      return data;
    } catch (_) {
      showToast("Q&A request failed");
      return null;
    }
  }

  function updateQaCharCount() {
    if (!qaCharCount || !qaTextInput) {
      return;
    }
    const len = qaTextInput.value.length;
    qaCharCount.textContent = `${len} / ${MAX_QA_LEN}`;
    qaCharCount.classList.toggle("is-near-limit", len >= MAX_QA_LEN - 80);
  }

  function renderQaList() {
    if (!qaListEl) {
      return;
    }
    if (qaAdminBar) {
      qaAdminBar.hidden = !canModerateQa();
    }
    if (qaAnonModBtn) {
      qaAnonModBtn.hidden = !canModerateQa();
      const anonOn = Boolean(qaState.anonymous_to_moderators);
      qaAnonModBtn.textContent = anonOn ? "Anon to Mods: On" : "Anon to Mods: Off";
      qaAnonModBtn.classList.toggle("primary", anonOn);
      qaAnonModBtn.setAttribute("aria-pressed", String(anonOn));
    }
    if (qaStatusFilterEl) {
      qaStatusFilterEl.hidden = !canModerateQa();
      for (const chip of qaStatusFilterEl.querySelectorAll("[data-qa-status]")) {
        const active = chip.getAttribute("data-qa-status") === qaStatusFilter;
        chip.classList.toggle("active", active);
        chip.setAttribute("aria-pressed", String(active));
      }
    }
    if (qaTagBar) {
      const availTags = Array.isArray(qaState.available_tags) ? qaState.available_tags : [];
      qaTagBar.hidden = availTags.length === 0;
      if (availTags.length > 0) {
        const tFrag = document.createDocumentFragment();
        const allBtn = el("button", {
          type: "button",
          className: `filter-chip${qaActiveTag === "" ? " active" : ""}`,
          text: "All Topics",
        });
        allBtn.addEventListener("click", () => {
          qaActiveTag = "";
          fetchQa();
        });
        tFrag.appendChild(allBtn);
        for (const tag of availTags) {
          const btn = el("button", {
            type: "button",
            className: `filter-chip${qaActiveTag === tag ? " active" : ""}`,
            text: `#${tag}`,
          });
          btn.addEventListener("click", () => {
            qaActiveTag = qaActiveTag === tag ? "" : tag;
            fetchQa();
          });
          tFrag.appendChild(btn);
        }
        qaTagBar.replaceChildren(tFrag);
      }
    }
    if (qaParticipantsBar) {
      const participants = Array.isArray(qaState.participants) ? qaState.participants : [];
      qaParticipantsBar.hidden = participants.length === 0;
      if (participants.length > 0) {
        qaParticipantsBar.textContent = `Participants (${participants.length}): ${participants.slice(0, 8).join(", ")}${participants.length > 8 ? ` +${participants.length - 8}` : ""}`;
      }
    }
    const rawItems = Array.isArray(qaState.items) ? qaState.items : [];
    const items = rawItems.filter((item) => {
      if (!canModerateQa() || qaStatusFilter === "all") return true;
      if (qaStatusFilter === "pending") return item.status === "pending";
      if (qaStatusFilter === "pinned") return Boolean(item.starred && !item.answered);
      if (qaStatusFilter === "answered") return Boolean(item.answered);
      return true;
    });
    if (items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "preview-empty";
      empty.textContent =
        rawItems.length > 0
          ? "No questions match this filter."
          : "No questions yet. Ask something below!";
      qaListEl.replaceChildren(empty);
      return;
    }

    const firstOpenApproved = rawItems.find((it) => it && it.status === "approved" && !it.answered) || null;
    const frag = document.createDocumentFragment();
    items.forEach((item) => {
      const isPending = item.status === "pending";
      const isDeclined = item.status === "declined";
      const isMod = canModerateQa();
      const card = document.createElement("div");
      card.className = `qa-card${item.starred ? " is-starred" : ""}${item.answered ? " is-answered" : ""}${isPending ? " is-pending" : ""}${isDeclined ? " is-declined" : ""}`;

      const topLayout = document.createElement("div");
      topLayout.className = "qa-card-main";

      // Left column: borderless rounded vertical upvote pill (matches Qt GUI clarity)
      if (!isPending && !isDeclined) {
        const upBtn = document.createElement("button");
        upBtn.type = "button";
        upBtn.className = `qa-upvote-btn${item.upvoted ? " active" : ""}`;
        upBtn.setAttribute("aria-pressed", String(Boolean(item.upvoted)));
        upBtn.setAttribute(
          "aria-label",
          `${item.upvoted ? "Remove upvote" : "Upvote question"} (${item.upvotes || 0})`
        );
        upBtn.appendChild(makeSvgIcon(QA_ICONS.upvote, "qa-upvote-ico"));
        const countSpan = document.createElement("span");
        countSpan.className = "qa-upvote-count";
        countSpan.textContent = String(item.upvotes || 0);
        upBtn.appendChild(countSpan);
        upBtn.addEventListener("click", () => {
          haptic();
          postQaRequest("/api/qa/upvote", { id: item.id }, { personal: true });
        });
        topLayout.appendChild(upBtn);
      }

      const body = document.createElement("div");
      body.className = "qa-card-body";

      // Header row: avatar + author + slide chip + status badge + header-right Pin button
      const head = document.createElement("div");
      head.className = "qa-card-head";

      const authorName = item.author ? String(item.author) : "Audience";
      const avatar = document.createElement("span");
      avatar.className = "qa-avatar";
      avatar.setAttribute("aria-hidden", "true");
      avatar.textContent = (authorName.trim()[0] || "?").toUpperCase();
      head.appendChild(avatar);

      const authorEl = document.createElement("span");
      authorEl.className = "qa-author";
      authorEl.textContent = authorName;
      head.appendChild(authorEl);

      if (item.is_mine) {
        head.appendChild(el("span", { className: "qa-status-pill is-you", text: t("you", "You") }));
      }

      if (item.slide_num) {
        head.appendChild(
          el("span", { className: "qa-slide-chip", text: `Slide #${item.slide_num}` })
        );
      }
      if (item.merged_count > 0) {
        head.appendChild(
          el("span", { className: "qa-status-pill is-info", text: `+${item.merged_count} merged` })
        );
      }
      if (isPending) {
        head.appendChild(el("span", { className: "qa-status-pill is-pending", text: "Pending" }));
      } else if (isDeclined) {
        head.appendChild(el("span", { className: "qa-status-pill is-declined", text: "Declined" }));
      } else if (item.answered) {
        head.appendChild(el("span", { className: "qa-status-pill is-answered", text: "Answered" }));
      } else if (item.starred) {
        head.appendChild(el("span", { className: "qa-status-pill is-pinned", text: "Pinned" }));
      }

      if (isMod && !isPending && !isDeclined && !item.answered) {
        const pinBtn = document.createElement("button");
        pinBtn.type = "button";
        pinBtn.className = `qa-pin-btn${item.starred ? " active" : ""}`;
        pinBtn.title = item.starred ? "Unpin question" : "Pin question";
        pinBtn.setAttribute("aria-label", item.starred ? "Unpin question" : "Pin question");
        pinBtn.setAttribute("aria-pressed", String(Boolean(item.starred)));
        pinBtn.appendChild(makeSvgIcon(QA_ICONS.pin, "qa-btn-ico"));
        pinBtn.appendChild(el("span", { text: item.starred ? "Unpin" : "Pin" }));
        pinBtn.addEventListener("click", () =>
          postQaRequest("/api/admin/qa/update", {
            id: item.id,
            action: item.starred ? "unstar" : "star",
          })
        );
        head.appendChild(pinBtn);
      }
      body.appendChild(head);

      // Full-width readable question body
      const textEl = document.createElement("div");
      textEl.className = "qa-card-text rtl-auto";
      textEl.setAttribute("dir", "auto");
      textEl.textContent = item.text;
      body.appendChild(textEl);

      if (Array.isArray(item.tags) && item.tags.length > 0) {
        const tagWrap = document.createElement("div");
        tagWrap.className = "qa-card-tags";
        for (const tg of item.tags) {
          tagWrap.appendChild(el("span", { className: "qa-tag-pill", text: `#${tg}` }));
        }
        body.appendChild(tagWrap);
      }

      // Hairline divider + clear SVG icon+label moderation row
      if (isMod) {
        const divider = document.createElement("div");
        divider.className = "qa-card-divider";
        body.appendChild(divider);

        const actions = document.createElement("div");
        actions.className = "qa-card-actions";
        const addModBtn = (label, iconKey, cls, onClick, title = label) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = `mini-btn qa-mod-btn${cls ? ` ${cls}` : ""}`;
          b.title = title;
          b.setAttribute("aria-label", title);
          b.appendChild(makeSvgIcon(QA_ICONS[iconKey], "qa-btn-ico"));
          b.appendChild(el("span", { text: label }));
          b.addEventListener("click", onClick);
          actions.appendChild(b);
          return b;
        };

        if (isPending || isDeclined) {
          addModBtn("Approve", "check", "primary", () =>
            postQaRequest("/api/admin/qa/update", { id: item.id, action: "approve" })
          );
        }
        if (isPending) {
          addModBtn("Decline", "close", "danger-outline", () =>
            postQaRequest("/api/admin/qa/update", { id: item.id, action: "decline" })
          );
        } else if (!isDeclined) {
          if (item.answered) {
            addModBtn("Reopen", "reopen", "", () =>
              postQaRequest("/api/admin/qa/update", { id: item.id, action: "reopen" })
            );
          } else {
            addModBtn("Mark Answered", "check", "is-ok", () =>
              postQaRequest("/api/admin/qa/update", { id: item.id, action: "answer" })
            );
            if (item.slide_num) {
              addModBtn(
                `Jump #${item.slide_num}`,
                "jump",
                "",
                () =>
                  postQaRequest("/api/admin/qa/update", {
                    id: item.id,
                    action: "answer",
                    jump_slide: true,
                  }),
                `Mark answered and jump to slide ${item.slide_num}`
              );
            }
            if (firstOpenApproved && firstOpenApproved.id !== item.id) {
              addModBtn(
                "Merge",
                "merge",
                "",
                () =>
                  postQaRequest("/api/admin/qa/merge", {
                    source_id: item.id,
                    target_id: firstOpenApproved.id,
                  }),
                "Merge duplicate into top question"
              );
            }
          }
        }
        addModBtn("Dismiss", "trash", "danger-outline qa-dismiss-btn", () =>
          postQaRequest("/api/admin/qa/update", { id: item.id, action: "dismiss" })
        );
        body.appendChild(actions);
      } else if (item.is_mine) {
        const divider = document.createElement("div");
        divider.className = "qa-card-divider";
        body.appendChild(divider);

        const actions = document.createElement("div");
        actions.className = "qa-card-actions";
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "mini-btn qa-mod-btn danger-outline qa-dismiss-btn qa-delete-own-btn";
        delBtn.title = t("delete_my_question", "Delete your question");
        delBtn.setAttribute("aria-label", t("delete_my_question", "Delete your question"));
        delBtn.appendChild(makeSvgIcon(QA_ICONS.trash, "qa-btn-ico"));
        delBtn.appendChild(el("span", { text: t("btn_delete", "Delete") }));
        delBtn.addEventListener("click", async () => {
          haptic();
          const res = await postQaRequest("/api/qa/delete", { id: item.id }, { personal: true });
          if (res) {
            showToast(t("qa_deleted", "Question deleted"));
          }
        });
        actions.appendChild(delBtn);
        body.appendChild(actions);
      }

      topLayout.appendChild(body);
      card.appendChild(topLayout);
      frag.appendChild(card);
    });
    qaListEl.replaceChildren(frag);
  }

  function applyQaState(snap, { personal = false } = {}) {
    if (!snap) {
      return;
    }
    const rawItems = Array.isArray(snap.items) ? snap.items : [];
    if (personal) {
      upvotedIds.clear();
      myQuestionIds.clear();
      for (const item of rawItems) {
        if (item && item.id) {
          if (item.upvoted) {
            upvotedIds.add(item.id);
          }
          if (item.is_mine) {
            myQuestionIds.add(item.id);
          }
        }
      }
      qaState = snap;
    } else {
      const liveIds = new Set();
      const mergedItems = rawItems.map((item) => {
        if (!item || !item.id) {
          return item;
        }
        liveIds.add(item.id);
        return {
          ...item,
          upvoted: Boolean(item.upvoted || upvotedIds.has(item.id)),
          is_mine: Boolean(item.is_mine || myQuestionIds.has(item.id)),
        };
      });
      for (const existingId of Array.from(upvotedIds)) {
        if (!liveIds.has(existingId)) {
          upvotedIds.delete(existingId);
        }
      }
      for (const existingId of Array.from(myQuestionIds)) {
        if (!liveIds.has(existingId)) {
          myQuestionIds.delete(existingId);
        }
      }
      qaState = { ...snap, items: mergedItems };
    }
    updateQaBadge();
    if (isModalVisible(qaModal)) {
      renderQaList();
    }
  }

  function applyQaSummary(summary) {
    if (!summary) {
      return;
    }
    qaState = {
      ...qaState,
      enabled: Boolean(summary.enabled),
      open_count: Number(summary.open_count) || 0,
      starred_count: Number(summary.starred_count) || 0,
    };
    updateQaBadge();
  }

  async function fetchQa() {
    try {
      const qs = new URLSearchParams({ sort: qaSortMode });
      if (qaActiveTag) qs.set("tag", qaActiveTag);
      const resp = await fetch(`${basePath}/api/qa?${qs.toString()}`);
      if (resp.ok) {
        applyQaState(await resp.json(), { personal: true });
      }
    } catch (_) {}
  }

  if (qaSortSeg) {
    qaSortSeg.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-qa-sort]") : null;
      if (!btn) return;
      qaSortMode = btn.getAttribute("data-qa-sort") || "votes";
      for (const b of qaSortSeg.querySelectorAll("[data-qa-sort]")) {
        const active = b.getAttribute("data-qa-sort") === qaSortMode;
        b.classList.toggle("active", active);
        b.setAttribute("aria-pressed", String(active));
      }
      fetchQa();
    });
  }
  if (qaStatusFilterEl) {
    qaStatusFilterEl.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-qa-status]") : null;
      if (!btn) return;
      qaStatusFilter = btn.getAttribute("data-qa-status") || "all";
      renderQaList();
    });
  }
  if (qaAnonModBtn) {
    qaAnonModBtn.addEventListener("click", () => {
      postQaRequest("/api/admin/qa/anonymous", {
        enabled: !Boolean(qaState.anonymous_to_moderators),
      });
    });
  }
  if (rehearsalFreezeQaBtn) {
    rehearsalFreezeQaBtn.addEventListener("click", () => {
      const next = !(rehearsalState && rehearsalState.freeze_during_qa);
      postRehearsalAction({ action: "configure", freeze_during_qa: next });
    });
  }
  if (rehearsalWarnInput) {
    rehearsalWarnInput.addEventListener("change", () => {
      const raw = rehearsalWarnInput.value.trim();
      const val = raw === "" ? null : Number.parseFloat(raw);
      if (raw !== "" && (!Number.isFinite(val) || val < 10 || val > 3600)) {
        showToast("Slide warn must be 10..3600 seconds");
        return;
      }
      postRehearsalAction({ action: "configure", slide_warn_seconds: val });
    });
  }

  if (rehearsalPill) {
    rehearsalPill.addEventListener("click", () => {
      haptic();
      openModal(rehearsalModal, rehearsalPill);
      fetchRehearsal();
      renderRehearsalModal();
    });
  }
  async function commitRehearsalTarget({ quiet = false } = {}) {
    if (!rehearsalTargetInput) {
      return null;
    }
    const raw = rehearsalTargetInput.value.trim();
    const val = raw === "" ? null : Number.parseFloat(raw);
    if (raw !== "" && (!Number.isFinite(val) || val < 0.5 || val > 360)) {
      if (!quiet) {
        showToast("Enter target minutes between 0.5 and 360");
      }
      return undefined;
    }
    if (val === lastCommittedTarget && rehearsalState && rehearsalState.target_minutes === val) {
      return val;
    }
    lastCommittedTarget = val;
    safeStorageSet(
      typeof localStorage !== "undefined" ? localStorage : null,
      REHEARSAL_TARGET_KEY,
      val === null ? "" : String(val)
    );
    const res = await postRehearsalAction({ action: "configure", target_minutes: val });
    if (res && !quiet) {
      showToast(val === null ? "Target cleared" : `Target set to ${val} min`);
    }
    return val;
  }

  if (rehearsalToggleBtn) {
    rehearsalToggleBtn.addEventListener("click", async () => {
      haptic();
      const act =
        rehearsalState && rehearsalState.running && !rehearsalState.paused
          ? "pause"
          : rehearsalState && rehearsalState.paused
            ? "resume"
            : "start";
      const payload = { action: act };
      if (act === "start" && rehearsalTargetInput) {
        const raw = rehearsalTargetInput.value.trim();
        const val = raw === "" ? null : Number.parseFloat(raw);
        if (raw !== "" && Number.isFinite(val) && val >= 0.5 && val <= 360) {
          payload.target_minutes = val;
          lastCommittedTarget = val;
          safeStorageSet(
            typeof localStorage !== "undefined" ? localStorage : null,
            REHEARSAL_TARGET_KEY,
            String(val)
          );
        }
      }
      postRehearsalAction(payload);
    });
  }
  if (rehearsalResetBtn) {
    rehearsalResetBtn.addEventListener("click", () => {
      haptic();
      postRehearsalAction({ action: "reset" });
    });
  }
  if (rehearsalTargetBtn && rehearsalTargetInput) {
    rehearsalTargetBtn.addEventListener("click", () => {
      commitRehearsalTarget({ quiet: false });
    });
  }
  if (rehearsalTargetInput) {
    rehearsalTargetInput.addEventListener("change", () => {
      commitRehearsalTarget({ quiet: true });
    });
    rehearsalTargetInput.addEventListener("blur", () => {
      commitRehearsalTarget({ quiet: true });
    });
    rehearsalTargetInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        commitRehearsalTarget({ quiet: false });
      }
    });
  }
  if (qaOpenBtn) {
    qaOpenBtn.addEventListener("click", () => {
      haptic();
      openModal(qaModal, qaOpenBtn);
      fetchQa();
      renderQaList();
    });
  }
  if (qaTextInput) {
    qaTextInput.addEventListener("input", updateQaCharCount);
    updateQaCharCount();
  }
  if (qaForm && qaTextInput) {
    qaForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = qaTextInput.value.trim();
      if (!text) {
        return;
      }
      if (text.length > MAX_QA_LEN) {
        showToast(`Question cannot exceed ${MAX_QA_LEN} characters`);
        return;
      }
      if (qaSubmitBtn) {
        qaSubmitBtn.disabled = true;
      }
      try {
        const res = await postQaRequest("/api/qa/submit", { text }, { personal: true });
        if (res) {
          qaTextInput.value = "";
          updateQaCharCount();
          const pending = res.item && res.item.status === "pending";
          showToast(pending ? "Submitted for moderator approval" : "Question submitted");
        }
      } finally {
        if (qaSubmitBtn) {
          qaSubmitBtn.disabled = false;
        }
      }
    });
  }
  if (qaClearAnsweredBtn) {
    qaClearAnsweredBtn.addEventListener("click", () => {
      postQaRequest("/api/admin/qa/clear", { answered_only: true });
    });
  }

  return {
    applyConfig(config) {
      presentationHud = Boolean(config && config.presentation_hud);
      isAdmin = Boolean(config && config.is_admin);
      isModerator = Boolean(config && config.client_role === "moderator");
      myDisplayName = config && config.client_name ? String(config.client_name) : "";
      if (qaIdentityPill) {
        qaIdentityPill.hidden = !myDisplayName;
        qaIdentityPill.textContent = myDisplayName ? `As ${myDisplayName}` : "";
      }
      if (!presentationHud && isModalVisible(rehearsalModal)) {
        closeModal(rehearsalModal);
      }
      if (config && config.qa_enabled !== undefined) {
        applyQaSummary({
          enabled: Boolean(config.qa_enabled),
          open_count: qaState.open_count,
          starred_count: qaState.starred_count,
        });
      }
      if (config && config.rehearsal_mode && !rehearsalState) {
        fetchRehearsal();
      } else {
        updateRehearsalPill();
      }
      if (config && config.qa_enabled) {
        fetchQa();
      }
      syncTicker();
    },
    setAdminStatus(flag) {
      isAdmin = Boolean(flag);
      updateQaBadge();
      if (isModalVisible(qaModal)) {
        renderQaList();
      }
    },
    syncFromPresenterState(state) {
      if (!state) {
        return;
      }
      if (state.is_admin !== undefined) {
        isAdmin = Boolean(state.is_admin);
      }
      if (state.client_role !== undefined) {
        isModerator = state.client_role === "moderator";
      }
      if (state.rehearsal) {
        applyRehearsalState(state.rehearsal);
      }
      if (state.qa_summary) {
        applyQaSummary(state.qa_summary);
      }
    },
    openQaInline() {
      if (qaModal) {
        openModal(qaModal, qaOpenBtn);
        fetchQa();
        renderQaList();
      }
    },
    getRehearsalState: () => rehearsalState,
    liveRehearsalElapsed,
    applyRehearsalState,
    applyQaState,
    hideAll() {
      presentationHud = false;
      if (rehearsalPill) rehearsalPill.hidden = true;
      if (qaOpenBtn) qaOpenBtn.hidden = true;
      if (rehearsalModal && !rehearsalModal.hidden) closeModal(rehearsalModal);
      if (qaModal && !qaModal.hidden) closeModal(qaModal);
      clearInterval(tickTimer);
      tickTimer = null;
    },
    isModalOpen: () => isModalVisible(rehearsalModal) || isModalVisible(qaModal),
    modalElements: [rehearsalModal, qaModal],
  };
}
