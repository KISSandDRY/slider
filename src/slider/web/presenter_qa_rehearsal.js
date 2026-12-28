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

export function formatPaceSummary(rehearsal) {
  if (!rehearsal || !rehearsal.enabled) {
    return { text: "Idle", status: "idle" };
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

  const qaOpenBtn = document.getElementById("qa-open-btn");
  const qaBadgeEl = document.getElementById("qa-badge");
  const qaModal = document.getElementById("qa-modal");
  const qaForm = document.getElementById("qa-form");
  const qaTextInput = document.getElementById("qa-text-input");
  const qaIdentityPill = document.getElementById("qa-identity-pill");
  const qaCharCount = document.getElementById("qa-char-count");
  const qaSortSeg = document.getElementById("qa-sort-seg");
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
  let isAdmin = false;
  let isModerator = false;
  let qaSortMode = "votes";
  let qaActiveTag = "";
  let presentationHud = false;
  let tickTimer = null;
  let lastRehearsalBarsSig = "";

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
    const pace = formatPaceSummary(rehearsalState);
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
    const pace = formatPaceSummary(rehearsalState);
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

    const slideWarnS =
      typeof rehearsalState.slide_warn_seconds === "number" ? rehearsalState.slide_warn_seconds : null;
    const slideWarnLabel =
      slideWarnS !== null && elapsed.slide >= slideWarnS
        ? `${formatDuration(elapsed.slide)} ⚠`
        : formatDuration(elapsed.slide);
    const slowest = rehearsalState.slowest_slide;
    const cards = [
      ["Elapsed", formatDuration(elapsed.total)],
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
    rehearsalState = snap;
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
    const items = Array.isArray(qaState.items) ? qaState.items : [];
    if (items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "preview-empty";
      empty.textContent = "No questions yet. Ask something below!";
      qaListEl.replaceChildren(empty);
      return;
    }

    const firstOpenApproved = items.find((it) => it && it.status === "approved" && !it.answered) || null;
    const frag = document.createDocumentFragment();
    items.forEach((item) => {
      const isPending = item.status === "pending";
      const isDeclined = item.status === "declined";
      const card = document.createElement("div");
      card.className = `qa-card${item.starred ? " is-starred" : ""}${item.answered ? " is-answered" : ""}${isPending ? " is-pending" : ""}${isDeclined ? " is-declined" : ""}`;

      const body = document.createElement("div");
      body.className = "qa-card-body";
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

      const meta = document.createElement("div");
      meta.className = "qa-card-meta";
      const author = item.author ? item.author : "Audience";
      const tags = [author];
      if (item.slide_num) tags.push(`Slide #${item.slide_num}`);
      if (item.merged_count > 0) tags.push(`+${item.merged_count} merged`);
      if (isPending) tags.push("Awaiting approval");
      if (isDeclined) tags.push("Declined");
      if (item.starred) tags.push("★ Featured");
      if (item.answered) tags.push("✓ Answered");
      meta.textContent = tags.join(" • ");
      body.appendChild(meta);
      card.appendChild(body);

      const actions = document.createElement("div");
      actions.className = "qa-card-actions";
      if (!isPending && !isDeclined) {
        const upBtn = document.createElement("button");
        upBtn.type = "button";
        upBtn.className = `mini-btn qa-upvote-btn${item.upvoted ? " active" : ""}`;
        upBtn.setAttribute("aria-pressed", String(Boolean(item.upvoted)));
        upBtn.setAttribute(
          "aria-label",
          `${item.upvoted ? "Remove upvote" : "Upvote question"} (${item.upvotes || 0})`
        );
        upBtn.textContent = `▲ ${item.upvotes || 0}`;
        upBtn.addEventListener("click", () => {
          haptic();
          postQaRequest("/api/qa/upvote", { id: item.id }, { personal: true });
        });
        actions.appendChild(upBtn);
      }

      if (canModerateQa()) {
        if (isPending || isDeclined) {
          const approveBtn = document.createElement("button");
          approveBtn.type = "button";
          approveBtn.className = "mini-btn qa-mod-btn primary";
          approveBtn.title = "Approve question";
          approveBtn.setAttribute("aria-label", "Approve question");
          approveBtn.textContent = "Approve";
          approveBtn.addEventListener("click", () =>
            postQaRequest("/api/admin/qa/update", { id: item.id, action: "approve" })
          );
          actions.appendChild(approveBtn);
        }
        if (isPending) {
          const declineBtn = document.createElement("button");
          declineBtn.type = "button";
          declineBtn.className = "mini-btn qa-mod-btn danger-outline";
          declineBtn.title = "Decline question";
          declineBtn.setAttribute("aria-label", "Decline question");
          declineBtn.textContent = "Decline";
          declineBtn.addEventListener("click", () =>
            postQaRequest("/api/admin/qa/update", { id: item.id, action: "decline" })
          );
          actions.appendChild(declineBtn);
        } else if (!isDeclined) {
          const starBtn = document.createElement("button");
          starBtn.type = "button";
          starBtn.className = `mini-btn qa-mod-btn${item.starred ? " active" : ""}`;
          starBtn.title = item.starred ? "Unstar" : "Star question";
          starBtn.setAttribute("aria-label", item.starred ? "Unstar question" : "Star question");
          starBtn.setAttribute("aria-pressed", String(Boolean(item.starred)));
          starBtn.textContent = "★";
          starBtn.addEventListener("click", () =>
            postQaRequest("/api/admin/qa/update", {
              id: item.id,
              action: item.starred ? "unstar" : "star",
            })
          );
          actions.appendChild(starBtn);

          const ansBtn = document.createElement("button");
          ansBtn.type = "button";
          ansBtn.className = `mini-btn qa-mod-btn${item.answered ? " active" : ""}`;
          ansBtn.title = item.answered ? "Reopen" : "Mark answered";
          ansBtn.setAttribute("aria-label", item.answered ? "Reopen question" : "Mark question answered");
          ansBtn.setAttribute("aria-pressed", String(Boolean(item.answered)));
          ansBtn.textContent = "✓";
          ansBtn.addEventListener("click", () =>
            postQaRequest("/api/admin/qa/update", {
              id: item.id,
              action: item.answered ? "reopen" : "answer",
            })
          );
          actions.appendChild(ansBtn);

          if (!item.answered && item.slide_num) {
            const jumpBtn = document.createElement("button");
            jumpBtn.type = "button";
            jumpBtn.className = "mini-btn qa-mod-btn";
            jumpBtn.title = `Mark answered and jump to slide ${item.slide_num}`;
            jumpBtn.textContent = `✓→#${item.slide_num}`;
            jumpBtn.addEventListener("click", () =>
              postQaRequest("/api/admin/qa/update", {
                id: item.id,
                action: "answer",
                jump_slide: true,
              })
            );
            actions.appendChild(jumpBtn);
          }

          if (!item.answered && firstOpenApproved && firstOpenApproved.id !== item.id) {
            const mergeBtn = document.createElement("button");
            mergeBtn.type = "button";
            mergeBtn.className = "mini-btn qa-mod-btn";
            mergeBtn.title = "Merge duplicate into top question";
            mergeBtn.textContent = "Merge";
            mergeBtn.addEventListener("click", () =>
              postQaRequest("/api/admin/qa/merge", {
                source_id: item.id,
                target_id: firstOpenApproved.id,
              })
            );
            actions.appendChild(mergeBtn);
          }
        }

        const dropBtn = document.createElement("button");
        dropBtn.type = "button";
        dropBtn.className = "mini-btn qa-mod-btn danger-outline";
        dropBtn.title = "Dismiss question";
        dropBtn.setAttribute("aria-label", "Dismiss question");
        dropBtn.textContent = "✕";
        dropBtn.addEventListener("click", () =>
          postQaRequest("/api/admin/qa/update", { id: item.id, action: "dismiss" })
        );
        actions.appendChild(dropBtn);
      }

      card.appendChild(actions);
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
      for (const item of rawItems) {
        if (item && item.id && item.upvoted) {
          upvotedIds.add(item.id);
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
        return { ...item, upvoted: Boolean(item.upvoted || upvotedIds.has(item.id)) };
      });
      for (const existingId of Array.from(upvotedIds)) {
        if (!liveIds.has(existingId)) {
          upvotedIds.delete(existingId);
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
