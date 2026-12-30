// Unified Slides/Notes modal drawer, slide grid, jump controls, and X/Y touch swipe gestures

import {
  bindTablistKeyboard,
  copyTextWithFallback,
  enhanceSelectDropdown,
  isModalVisible,
  safeStorageGet,
  safeStorageSet,
  syncRovingTabindex,
} from "./dom_utils.js";
import { t } from "./i18n.js";

const NOTES_FONT_KEY = "slider_notes_font_rem";
const NOTES_OLED_KEY = "slider_notes_oled";
const DRAWER_PANE_KEY = "slider_drawer_pane";
const VIEWER_NOTES_PREFIX = "slider_viewer_notes_v1:";

export function formatSessionElapsed(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const mins = Math.floor(s / 60);
  const secs = s % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function filterViewerNotes(notes, { scope = "presentation", slideNum = 1, query = "" } = {}) {
  const list = Array.isArray(notes) ? notes : [];
  const q = String(query || "").trim().toLowerCase();
  return list.filter((item) => {
    if (!item || typeof item !== "object") {
      return false;
    }
    if (!q && scope === "slide" && Number(item.slide) !== Number(slideNum)) {
      return false;
    }
    if (!q) {
      return true;
    }
    const hay = [
      String(item.text || ""),
      ...(Array.isArray(item.tags) ? item.tags.map(String) : []),
      `slide ${item.slide || 1}`,
      `#${item.slide || 1}`,
      String(item.elapsed || ""),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
}

export function formatViewerNotesMarkdown(notes, deckTitle = "Presentation Notes") {
  const list = Array.isArray(notes) ? notes : [];
  const lines = [`# ${deckTitle || "Presentation Notes"}`, ""];
  list.forEach((n) => {
    const tags = Array.isArray(n.tags) && n.tags.length > 0 ? ` [${n.tags.join(", ")}]` : "";
    const scopeLbl = n.scope === "slide" ? `Slide ${n.slide || 1}` : `General (Slide ${n.slide || 1})`;
    lines.push(`- **${scopeLbl} · ${n.elapsed || "00:00"}**${tags}: ${String(n.text || "").trim()}`);
  });
  return `${lines.join("\n")}\n`;
}

export function extractNoteCues(text) {
  if (!text) {
    return [];
  }
  const lines = String(text).split(/\r?\n/);
  const cues = [];
  const cueRe = /^(?:#{1,3}\s+(.+)|\[([^\]]{2,36})\]|(?:CUE|DEMO|Q&A|SECTION|PAUSE)\s*:\s*(.+))$/i;
  lines.forEach((rawLine, idx) => {
    const line = rawLine.trim();
    const m = cueRe.exec(line);
    if (m) {
      const label = (m[1] || m[2] || m[3] || "").trim().slice(0, 28);
      if (label) {
        cues.push({ label, lineIndex: idx });
      }
    }
  });
  return cues;
}

export function extractSlideNotes(state) {
  if (!state) {
    return "";
  }
  if (typeof state.current_notes === "string" && state.current_notes) {
    return state.current_notes.trim();
  }
  if (Array.isArray(state.slides)) {
    const curNum = state.current_slide || 1;
    const slideObj = state.slides.find((s) => s.number === curNum);
    if (slideObj && typeof slideObj.notes === "string") {
      return slideObj.notes.trim();
    }
  }
  return "";
}

export function createPresenterDrawerController({
  basePath,
  openModal,
  closeModal,
  haptic,
  onJumpToSlide,
  onUpdateSlideSettings,
  onOpened,
}) {
  const slidesModal = document.getElementById("slides-modal");
  const slidesDrawerTabs = document.getElementById("slides-drawer-tabs");
  const slidesPagerTrack = document.getElementById("slides-pager-track");
  const drawerPaneSlides = document.getElementById("drawer-pane-slides");
  const drawerPaneNotes = document.getElementById("drawer-pane-notes");
  const drawerPaneViewerNotes = document.getElementById("drawer-pane-viewer-notes");
  const viewerNotesDot = document.getElementById("viewer-notes-dot");
  const vnScopeSeg = document.getElementById("vn-scope-seg");
  const vnScopePresBtn = document.getElementById("vn-scope-pres");
  const vnScopeSlideBtn = document.getElementById("vn-scope-slide");
  const vnExportBtn = document.getElementById("vn-export-btn");
  const vnSearchInput = document.getElementById("vn-search-input");
  const vnInput = document.getElementById("vn-input");
  const vnTagChips = document.getElementById("vn-tag-chips");
  const vnStampPreview = document.getElementById("vn-stamp-preview");
  const vnAddBtn = document.getElementById("vn-add-btn");
  const vnNotesList = document.getElementById("vn-notes-list");
  const notesTabDot = document.getElementById("notes-tab-dot");
  const notesSlideBadge = document.getElementById("notes-slide-badge");
  const speakerNotesBody = document.getElementById("speaker-notes-body");
  const stageNotesBadge = document.getElementById("stage-notes-badge");
  const stageNotesBody = document.getElementById("stage-notes-body");
  const notesCueChips = document.getElementById("notes-cue-chips");
  const stageNotesCues = document.getElementById("stage-notes-cues");
  const slidesGrid = document.getElementById("slides-grid");
  const jumpInput = document.getElementById("jump-input");
  const jumpGoBtn = document.getElementById("jump-go-btn");
  const jumpModeSelect = document.getElementById("jump-mode-select");
  const deckOpenHintEl = document.getElementById("deck-open-hint");
  const jumpModeDropdown = enhanceSelectDropdown(jumpModeSelect);

  const initialPane = safeStorageGet(
    typeof sessionStorage !== "undefined" ? sessionStorage : null,
    DRAWER_PANE_KEY
  );
  let activeDrawerPane =
    initialPane === "notes" || initialPane === "viewer-notes" ? initialPane : "slides";
  let lastDeckId = 0;
  let lastDeckName = "";
  let lastNoteKey = "";
  let lastStageNoteKey = "";
  let notesFontRem = 0.98;
  let notesOled = false;

  // Viewer personal notes state (strictly isolated from host Speaker Notes)
  const viewerSessionStartedAt = Date.now();
  let vnScope = "presentation"; // "presentation" | "slide"
  let vnActiveSlide = 1;
  let vnSelectedTags = new Set();
  let vnSearchQuery = "";
  let vnNotes = [];
  let vnStorageKey = "";

  function isViewerRoleActive() {
    return Boolean(
      typeof document !== "undefined" &&
        document.body &&
        document.body.classList &&
        document.body.classList.contains("is-viewer-role")
    );
  }

  function resolveViewerStorageKey() {
    const deckPart = lastDeckName || (lastDeckId ? `deck_${lastDeckId}` : "session");
    return `${VIEWER_NOTES_PREFIX}${deckPart}`;
  }

  function persistViewerNotes() {
    if (!vnStorageKey) {
      vnStorageKey = resolveViewerStorageKey();
    }
    const store = typeof localStorage !== "undefined" ? localStorage : null;
    const payload = {
      notes: vnNotes.slice(0, 250),
      draft: vnInput ? String(vnInput.value || "") : "",
    };
    safeStorageSet(store, vnStorageKey, JSON.stringify(payload));
  }

  function loadViewerNotesForDeck() {
    const nextKey = resolveViewerStorageKey();
    if (nextKey === vnStorageKey) {
      return;
    }
    vnStorageKey = nextKey;
    vnNotes = [];
    const store = typeof localStorage !== "undefined" ? localStorage : null;
    const raw = safeStorageGet(store, vnStorageKey, "");
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && Array.isArray(parsed.notes)) {
          vnNotes = parsed.notes;
        }
        if (vnInput && typeof parsed.draft === "string") {
          vnInput.value = parsed.draft;
        }
      } catch (_) {}
    } else if (vnInput) {
      vnInput.value = "";
    }
    renderViewerNotes();
  }

  function syncViewerStampPreview() {
    const elapsed = formatSessionElapsed((Date.now() - viewerSessionStartedAt) / 1000);
    if (vnStampPreview) {
      vnStampPreview.textContent = `Slide ${vnActiveSlide} · ${elapsed}`;
    }
    if (vnScopeSlideBtn) {
      const slideCount = vnNotes.filter((n) => Number(n.slide) === Number(vnActiveSlide)).length;
      vnScopeSlideBtn.textContent =
        slideCount > 0 ? `Slide ${vnActiveSlide} (${slideCount})` : `Slide ${vnActiveSlide}`;
    }
    if (vnScopePresBtn) {
      vnScopePresBtn.textContent =
        vnNotes.length > 0
          ? `${t("vn_presentation", "Presentation")} (${vnNotes.length})`
          : t("vn_presentation", "Presentation");
    }
    if (viewerNotesDot) {
      viewerNotesDot.hidden = vnNotes.length === 0;
    }
  }

  function setViewerScope(nextScope) {
    vnScope = nextScope === "slide" ? "slide" : "presentation";
    if (vnScopePresBtn) {
      const act = vnScope === "presentation";
      vnScopePresBtn.classList.toggle("active", act);
      vnScopePresBtn.setAttribute("aria-selected", String(act));
    }
    if (vnScopeSlideBtn) {
      const act = vnScope === "slide";
      vnScopeSlideBtn.classList.toggle("active", act);
      vnScopeSlideBtn.setAttribute("aria-selected", String(act));
    }
    renderViewerNotes();
  }

  function jumpViewerToSlideCard(slideNum) {
    const targetNum = Math.max(1, Number(slideNum) || 1);
    vnActiveSlide = targetNum;
    syncViewerStampPreview();
    setDrawerPane("slides");
    if (!slidesGrid) {
      return;
    }
    const cards = Array.from(slidesGrid.children || []);
    const targetCard = cards.find((c) => {
      const numNode = c.querySelector ? c.querySelector(".slide-num") : null;
      return numNode && numNode.textContent === `#${targetNum}`;
    });
    if (targetCard) {
      if (typeof targetCard.scrollIntoView === "function") {
        targetCard.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      targetCard.classList.add("is-jump-flash");
      setTimeout(() => targetCard.classList.remove("is-jump-flash"), 900);
    }
  }

  function renderViewerNotes() {
    syncViewerStampPreview();
    if (!vnNotesList) {
      return;
    }
    const filtered = filterViewerNotes(vnNotes, {
      scope: vnScope,
      slideNum: vnActiveSlide,
      query: vnSearchQuery,
    });
    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "vn-empty";
      empty.textContent = vnSearchQuery
        ? t("vn_no_matches", "No personal notes match your search.")
        : vnScope === "slide"
          ? t("vn_empty_slide", `No notes on Slide ${vnActiveSlide} yet.`)
          : t("vn_empty_pres", "No personal notes yet — add one above (auto-saved locally).");
      vnNotesList.replaceChildren(empty);
      return;
    }
    const frag = document.createDocumentFragment();
    filtered.forEach((note) => {
      const card = document.createElement("article");
      card.className = "vn-card";

      const head = document.createElement("div");
      head.className = "vn-card-head";

      const slideBtn = document.createElement("button");
      slideBtn.type = "button";
      slideBtn.className = "vn-slide-jump";
      slideBtn.textContent = `Slide ${note.slide || 1}`;
      slideBtn.title = "Jump to slide in All Slides";
      slideBtn.addEventListener("click", () => {
        haptic();
        jumpViewerToSlideCard(note.slide || 1);
      });
      head.appendChild(slideBtn);

      if (note.scope === "presentation") {
        const sc = document.createElement("span");
        sc.className = "vn-scope-badge";
        sc.textContent = t("vn_general", "General");
        head.appendChild(sc);
      }

      const timeEl = document.createElement("span");
      timeEl.className = "vn-time";
      timeEl.textContent = note.wallTime ? `${note.elapsed || "00:00"} · ${note.wallTime}` : note.elapsed || "00:00";
      head.appendChild(timeEl);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "vn-del-btn";
      delBtn.setAttribute("aria-label", "Delete note");
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", () => {
        haptic();
        vnNotes = vnNotes.filter((item) => item.id !== note.id);
        persistViewerNotes();
        renderViewerNotes();
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const body = document.createElement("div");
      body.className = "vn-card-body";
      body.textContent = String(note.text || "");
      card.appendChild(body);

      if (Array.isArray(note.tags) && note.tags.length > 0) {
        const tagsRow = document.createElement("div");
        tagsRow.className = "vn-card-tags";
        note.tags.forEach((tagText) => {
          const pill = document.createElement("span");
          pill.className = "vn-card-tag";
          pill.textContent = `#${tagText}`;
          tagsRow.appendChild(pill);
        });
        card.appendChild(tagsRow);
      }
      frag.appendChild(card);
    });
    vnNotesList.replaceChildren(frag);
  }

  function addViewerNote() {
    if (!vnInput) {
      return;
    }
    const text = String(vnInput.value || "").trim();
    if (!text) {
      return;
    }
    haptic();
    const now = new Date();
    const wallTime = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
    const entry = {
      id: `vn_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
      scope: vnScope,
      slide: vnActiveSlide,
      elapsed: formatSessionElapsed((Date.now() - viewerSessionStartedAt) / 1000),
      wallTime,
      tags: Array.from(vnSelectedTags),
      text,
      createdAt: Date.now(),
    };
    vnNotes.unshift(entry);
    vnInput.value = "";
    vnSelectedTags.clear();
    if (vnTagChips) {
      vnTagChips.querySelectorAll("[data-vn-tag]").forEach((chip) => {
        chip.classList.remove("active");
        chip.setAttribute("aria-pressed", "false");
      });
    }
    persistViewerNotes();
    renderViewerNotes();
  }

  if (vnScopeSeg) {
    vnScopeSeg.querySelectorAll("[data-vn-scope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic();
        setViewerScope(btn.getAttribute("data-vn-scope"));
      });
    });
  }
  if (vnTagChips) {
    vnTagChips.querySelectorAll("[data-vn-tag]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const tag = chip.getAttribute("data-vn-tag");
        if (!tag) return;
        if (vnSelectedTags.has(tag)) {
          vnSelectedTags.delete(tag);
        } else {
          vnSelectedTags.add(tag);
        }
        const active = vnSelectedTags.has(tag);
        chip.classList.toggle("active", active);
        chip.setAttribute("aria-pressed", String(active));
      });
    });
  }
  if (vnInput) {
    vnInput.addEventListener("input", () => {
      persistViewerNotes();
    });
    vnInput.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        addViewerNote();
      }
    });
  }
  if (vnAddBtn) {
    vnAddBtn.addEventListener("click", addViewerNote);
  }
  if (vnSearchInput) {
    vnSearchInput.addEventListener("input", () => {
      vnSearchQuery = String(vnSearchInput.value || "");
      renderViewerNotes();
    });
  }
  let vnExportRestoreTimer = null;
  if (vnExportBtn) {
    vnExportBtn.addEventListener("click", async () => {
      haptic();
      const md = formatViewerNotesMarkdown(vnNotes, lastDeckName || "Presentation Notes");
      await copyTextWithFallback(md);
      clearTimeout(vnExportRestoreTimer);
      vnExportBtn.textContent = t("copied", "Copied");
      vnExportRestoreTimer = setTimeout(() => {
        vnExportRestoreTimer = null;
        vnExportBtn.textContent = t("vn_copy_md", "Copy .md");
      }, 1400);
    });
  }

  function applyNotesReadability({ persist = false } = {}) {
    const clamped = Math.max(0.78, Math.min(1.75, Number(notesFontRem) || 0.98));
    notesFontRem = Number(clamped.toFixed(2));
    if (typeof document !== "undefined" && document.documentElement) {
      document.documentElement.style.setProperty("--notes-font-size", `${notesFontRem}rem`);
    }
    if (typeof document !== "undefined" && document.body) {
      document.body.classList.toggle("is-oled", notesOled);
      document.body.classList.toggle("is-notes-oled", notesOled);
    }
    ["notes-oled-btn", "stage-notes-oled-btn", "settings-notes-oled"].forEach((id) => {
      const btn = document.getElementById(id);
      if (btn) {
        btn.classList.toggle("primary", notesOled);
        btn.setAttribute("aria-pressed", String(notesOled));
        if (id === "settings-notes-oled") {
          btn.textContent = notesOled ? t("on", "On") : t("off", "Off");
        }
      }
    });
    if (persist) {
      const store = typeof localStorage !== "undefined" ? localStorage : null;
      safeStorageSet(store, NOTES_FONT_KEY, String(notesFontRem));
      safeStorageSet(store, NOTES_OLED_KEY, notesOled ? "1" : "0");
    }
  }

  function renderNoteCues(containerEl, bodyEl, text) {
    if (!containerEl || !bodyEl) {
      return;
    }
    const cues = extractNoteCues(text);
    containerEl.hidden = cues.length === 0;
    if (cues.length === 0) {
      containerEl.replaceChildren();
      return;
    }
    const linesCount = Math.max(1, String(text).split(/\r?\n/).length);
    const frag = document.createDocumentFragment();
    cues.slice(0, 8).forEach((cue) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "notes-cue-chip";
      chip.textContent = cue.label;
      chip.addEventListener("click", () => {
        const ratio = cue.lineIndex / linesCount;
        const maxScroll = Math.max(0, (bodyEl.scrollHeight || 0) - (bodyEl.clientHeight || 0));
        bodyEl.scrollTop = Math.round(maxScroll * ratio);
      });
      frag.appendChild(chip);
    });
    containerEl.replaceChildren(frag);
  }

  const savedFont = safeStorageGet(typeof localStorage !== "undefined" ? localStorage : null, NOTES_FONT_KEY);
  const savedOled = safeStorageGet(typeof localStorage !== "undefined" ? localStorage : null, NOTES_OLED_KEY);
  if (savedFont) {
    notesFontRem = Number.parseFloat(savedFont) || 0.98;
  }
  notesOled = savedOled === "1";
  applyNotesReadability({ persist: false });

  ["notes-font-dec", "stage-notes-font-dec", "settings-notes-dec"].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) {
      btn.addEventListener("click", () => {
        notesFontRem -= 0.12;
        applyNotesReadability({ persist: true });
      });
    }
  });
  ["notes-font-inc", "stage-notes-font-inc", "settings-notes-inc"].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) {
      btn.addEventListener("click", () => {
        notesFontRem += 0.12;
        applyNotesReadability({ persist: true });
      });
    }
  });
  ["notes-oled-btn", "stage-notes-oled-btn", "settings-notes-oled"].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) {
      btn.addEventListener("click", () => {
        notesOled = !notesOled;
        applyNotesReadability({ persist: true });
      });
    }
  });
  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      applyNotesReadability({ persist: false });
    });
  }

  function isModeratorRoleActive() {
    return Boolean(
      typeof document !== "undefined" &&
        document.body &&
        document.body.classList &&
        document.body.classList.contains("is-moderator-role")
    );
  }

  function resolveActiveNotesPane() {
    return isViewerRoleActive() ? "viewer-notes" : "notes";
  }

  function setDrawerPane(pane) {
    const isViewer = isViewerRoleActive();
    const isMod = isModeratorRoleActive();
    if (!isMod && (pane === "notes" || pane === "viewer-notes")) {
      activeDrawerPane = isViewer ? "viewer-notes" : "notes";
    } else {
      activeDrawerPane = "slides";
    }
    const onSecondary = activeDrawerPane !== "slides";
    safeStorageSet(
      typeof sessionStorage !== "undefined" ? sessionStorage : null,
      DRAWER_PANE_KEY,
      activeDrawerPane
    );
    if (slidesModal) {
      slidesModal.setAttribute(
        "aria-labelledby",
        activeDrawerPane === "viewer-notes"
          ? "drawer-tab-viewer-notes"
          : activeDrawerPane === "notes"
            ? "drawer-tab-notes"
            : "drawer-tab-slides"
      );
    }
    if (slidesDrawerTabs) {
      const tabBtns = Array.from(slidesDrawerTabs.querySelectorAll("[data-drawer-pane]"));
      let activeBtn = null;
      tabBtns.forEach((btn) => {
        const selected = btn.getAttribute("data-drawer-pane") === activeDrawerPane;
        btn.classList.toggle("active", selected);
        btn.setAttribute("aria-selected", String(selected));
        if (selected) {
          activeBtn = btn;
        }
      });
      syncRovingTabindex(tabBtns, activeBtn);
    }
    if (slidesPagerTrack) {
      slidesPagerTrack.style.transition = "";
      slidesPagerTrack.style.transform = onSecondary ? "translateX(-50%)" : "translateX(0%)";
    }
    if (drawerPaneSlides) {
      drawerPaneSlides.inert = activeDrawerPane !== "slides";
    }
    if (drawerPaneNotes) {
      drawerPaneNotes.inert = activeDrawerPane !== "notes";
    }
    if (drawerPaneViewerNotes) {
      drawerPaneViewerNotes.inert = activeDrawerPane !== "viewer-notes";
    }
    if (activeDrawerPane === "viewer-notes") {
      loadViewerNotesForDeck();
      renderViewerNotes();
    }
  }

  function syncNotesUi(state) {
    const trimmed = extractSlideNotes(state);
    const hasNotes = Boolean(trimmed);
    const cur = state && state.current_slide ? state.current_slide : 1;
    const tot = state ? state.total_slides : null;
    const badgeText = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;
    const compactBadgeText = tot ? `${cur} / ${tot}` : `#${cur}`;
    const bodyText = hasNotes ? trimmed : "No speaker notes on this slide.";
    const noteKey = state ? `${state.deck_id || 0}:${cur}` : "";
    if (notesSlideBadge) {
      notesSlideBadge.textContent = compactBadgeText;
      notesSlideBadge.title = badgeText;
    }
    if (speakerNotesBody) {
      if (noteKey !== lastNoteKey) {
        lastNoteKey = noteKey;
        speakerNotesBody.scrollTop = 0;
      }
      speakerNotesBody.textContent = bodyText;
      speakerNotesBody.classList.toggle("is-empty", !hasNotes);
      renderNoteCues(notesCueChips, speakerNotesBody, hasNotes ? trimmed : "");
    }
    if (stageNotesBadge) {
      stageNotesBadge.textContent = badgeText;
    }
    if (stageNotesBody) {
      if (noteKey !== lastStageNoteKey) {
        lastStageNoteKey = noteKey;
        stageNotesBody.scrollTop = 0;
      }
      stageNotesBody.textContent = bodyText;
      stageNotesBody.classList.toggle("is-empty", !hasNotes);
      renderNoteCues(stageNotesCues, stageNotesBody, hasNotes ? trimmed : "");
    }
    if (notesTabDot) {
      notesTabDot.hidden = !hasNotes;
    }
    if (state && state.current_slide) {
      vnActiveSlide = Number(state.current_slide) || 1;
      if (state.deck_name) {
        lastDeckName = String(state.deck_name);
      }
      if (isViewerRoleActive()) {
        loadViewerNotesForDeck();
        renderViewerNotes();
      }
    }
  }

  function renderSlidesGrid(state) {
    const slides = Array.isArray(state.slides) ? state.slides : [];
    const cur = state.current_slide || 1;
    const deckId = state.deck_id || 0;
    const deckName = state.deck_name || "";
    const thumbsReady = Boolean(state.thumbs_ready);
    const thumbsLoading = Boolean(state.thumbs_loading);
    const isDeckOpenOnly = state.presentation_phase === "deck_open";
    const viewerMode = isViewerRoleActive();
    const disableCard = isDeckOpenOnly && !viewerMode;
    const deckSig =
      `${deckId}|${deckName}|${thumbsReady ? 1 : 0}|${thumbsLoading ? 1 : 0}|${disableCard ? 1 : 0}|` +
      slides
        .map(
          (s) =>
            `${s.number}:${s.has_thumbnail ? 1 : 0}:${s.changed ? 1 : 0}:${s.added ? 1 : 0}:${s.title || ""}`
        )
        .join("|");

    if (slidesGrid.dataset.deckSig === deckSig && slidesGrid.children.length === slides.length) {
      Array.from(slidesGrid.children).forEach((card, idx) => {
        const num = slides[idx] ? slides[idx].number : idx + 1;
        const isCurrent = num === cur;
        card.classList.toggle("current", isCurrent);
        card.classList.toggle("is-editor-disabled", disableCard);
        card.disabled = disableCard;
        if (isCurrent) {
          card.setAttribute("aria-current", "true");
        } else if (typeof card.removeAttribute === "function") {
          card.removeAttribute("aria-current");
        }
      });
      return;
    }

    slidesGrid.dataset.deckSig = deckSig;
    const deckQuery = deckId ? `?d=${encodeURIComponent(deckId)}` : "";
    const frag = document.createDocumentFragment();
    slides.forEach((slide, idx) => {
      const card = document.createElement("button");
      card.type = "button";
      const isCurrent = slide.number === cur;
      const diffCls = slide.added ? " is-added" : slide.changed ? " is-changed" : "";
      card.className = `slide-card${isCurrent ? " current" : ""}${disableCard ? " is-editor-disabled" : ""}${diffCls}`;
      card.disabled = disableCard;
      if (disableCard) {
        card.title = "Start slideshow on host to jump slides";
      }
      if (isCurrent) {
        card.setAttribute("aria-current", "true");
      }
      card.style.setProperty("--stagger", String(Math.min(idx, 11)));
      if (slide.added || slide.changed) {
        const diffPill = document.createElement("span");
        diffPill.className = `slide-card-diff${slide.added ? " is-added" : ""}`;
        diffPill.textContent = slide.added ? "New" : "Updated";
        card.appendChild(diffPill);
      }

      const hasThumb = Boolean(slide.has_thumbnail || (thumbsReady && deckId));
      if (hasThumb || thumbsLoading) {
        const wrap = document.createElement("div");
        wrap.className = "slide-thumb-wrap is-loading";
        if (hasThumb) {
          const img = document.createElement("img");
          img.className = "slide-thumb";
          img.loading = "lazy";
          img.decoding = "async";
          img.alt = `Slide ${slide.number}`;
          img.addEventListener("load", () => {
            wrap.classList.remove("is-loading");
            wrap.classList.add("is-loaded");
          });
          img.addEventListener("error", () => {
            wrap.classList.remove("is-loading");
            wrap.hidden = true;
          });
          img.src = `${basePath}/api/slides/${slide.number}/thumb${deckQuery}`;
          if (img.complete && img.naturalWidth > 0) {
            wrap.classList.remove("is-loading");
            wrap.classList.add("is-loaded");
          }
          wrap.appendChild(img);
        }
        card.appendChild(wrap);
      }

      const num = document.createElement("div");
      num.className = "slide-num";
      num.textContent = `#${slide.number}`;
      card.appendChild(num);

      const title = document.createElement("div");
      title.className = "slide-title";
      title.textContent = slide.title || `Slide ${slide.number}`;
      card.appendChild(title);

      card.addEventListener("click", async () => {
        if (isViewerRoleActive()) {
          haptic();
          vnActiveSlide = slide.number;
          setViewerScope("slide");
          setDrawerPane("viewer-notes");
          return;
        }
        if (card.disabled) {
          return;
        }
        const ok = await onJumpToSlide(slide.number, jumpModeSelect.value);
        if (ok !== false) {
          closeModal(slidesModal);
        }
      });
      frag.appendChild(card);
    });
    slidesGrid.replaceChildren(frag);
  }

  function resetDeckIfChanged(deckId, deckName) {
    const nextId = deckId || 0;
    const nextName = deckName !== undefined ? deckName || "" : slidesGrid.dataset.deckName || "";
    if (nextId !== lastDeckId || (deckName !== undefined && nextName !== (slidesGrid.dataset.deckName || ""))) {
      lastDeckId = nextId;
      lastDeckName = nextName;
      slidesGrid.dataset.deckName = nextName;
      slidesGrid.dataset.deckSig = "";
      slidesGrid.replaceChildren();
      if (isViewerRoleActive()) {
        loadViewerNotesForDeck();
      }
    }
  }

  function syncSlideControls(state) {
    const cur = state.current_slide || 1;
    const isDeckOpenOnly = state.presentation_phase === "deck_open";
    if (deckOpenHintEl) {
      deckOpenHintEl.hidden = !isDeckOpenOnly;
    }
    if (jumpInput) {
      jumpInput.disabled = isDeckOpenOnly;
      if (document.activeElement !== jumpInput) {
        jumpInput.value = String(cur);
      }
    }
    if (jumpGoBtn) {
      jumpGoBtn.disabled = isDeckOpenOnly;
    }
    if (jumpInput) {
      jumpInput.disabled = isDeckOpenOnly;
    }
    if (jumpGoBtn) {
      jumpGoBtn.disabled = isDeckOpenOnly;
    }
    if (jumpModeSelect && state.jump_mode) {
      jumpModeSelect.value = state.jump_mode;
      jumpModeDropdown.sync();
    }
    if (!slidesModal.hidden) {
      syncNotesUi(state);
      renderSlidesGrid(state);
    }
  }

  function open(triggerEl, latestState, pane = null) {
    const targetPane =
      pane === "slides" || pane === "notes" || pane === "viewer-notes" ? pane : activeDrawerPane;
    setDrawerPane(targetPane);
    syncNotesUi(latestState);
    openModal(slidesModal, triggerEl);
    if (
      slidesGrid &&
      typeof slidesGrid.querySelector === "function" &&
      slidesGrid.querySelector(".slide-thumb-wrap[hidden]")
    ) {
      slidesGrid.dataset.deckSig = "";
    }
    if (latestState) {
      const doRender = () => {
        renderSlidesGrid(latestState);
        syncNotesUi(latestState);
      };
      if (typeof requestAnimationFrame === "function") {
        requestAnimationFrame(doRender);
      } else {
        doRender();
      }
    }
    if (onOpened) {
      onOpened();
    }
  }

  function closeIfOpen() {
    if (isModalVisible(slidesModal)) {
      closeModal(slidesModal);
    }
  }

  if (slidesDrawerTabs) {
    const drawerTabBtns = Array.from(slidesDrawerTabs.querySelectorAll("[data-drawer-pane]"));
    drawerTabBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const pane = btn.getAttribute("data-drawer-pane");
        if (pane && pane !== activeDrawerPane) {
          haptic();
          setDrawerPane(pane);
        }
      });
    });
    bindTablistKeyboard(drawerTabBtns, (targetBtn) => {
      const pane = targetBtn.getAttribute("data-drawer-pane");
      if (pane) {
        haptic();
        setDrawerPane(pane);
      }
    });
  }

  const slidesSheet = slidesModal.querySelector(".modal-sheet");
  let startX = null;
  let startY = null;
  let dragAxis = null;
  let allowVerticalDrag = false;
  let activePointerId = null;
  let activeTouchId = null;
  let suppressClickUntil = 0;

  const isDrawerControlTarget = (target) => {
    if (!target || typeof target.closest !== "function") {
      return false;
    }
    return Boolean(
      target.closest(
        "input, select, textarea, .modal-close, .jump-bar button, .drawer-tabs button, .notes-cue-chip, .vn-composer button, .vn-toolbar button, .vn-card button"
      )
    );
  };

  const resetDrawerGestures = ({ restorePane = false } = {}) => {
    startX = null;
    startY = null;
    dragAxis = null;
    allowVerticalDrag = false;
    activePointerId = null;
    activeTouchId = null;
    if (slidesSheet) {
      slidesSheet.style.transform = "";
      slidesSheet.style.transition = "";
    }
    if (restorePane) {
      setDrawerPane(activeDrawerPane);
    }
  };

  const beginDrawerDrag = (clientX, clientY, target, { allowHorizontal = true } = {}) => {
    startX = clientX;
    startY = clientY;
    dragAxis = null;
    const activeScroll =
      activeDrawerPane === "slides"
        ? slidesGrid
        : activeDrawerPane === "viewer-notes"
          ? vnNotesList
          : speakerNotesBody;
    allowVerticalDrag =
      !activeScroll ||
      (target && !activeScroll.contains(target)) ||
      activeScroll.scrollTop <= 1;
    return allowHorizontal;
  };

  const moveDrawerDrag = (clientX, clientY, e, { allowHorizontal = true } = {}) => {
    if (startX === null || startY === null) {
      return;
    }
    const dx = clientX - startX;
    const dy = clientY - startY;
    if (dragAxis === null && Math.hypot(dx, dy) >= 8) {
      if (allowHorizontal && !isModeratorRoleActive() && Math.abs(dx) > Math.abs(dy) * 1.15) {
        dragAxis = "x";
      } else if (dy > 0 && allowVerticalDrag) {
        dragAxis = "y";
      } else {
        dragAxis = "scroll";
      }
    }

    if (dragAxis === "x" && slidesPagerTrack) {
      if (e.cancelable) e.preventDefault();
      const onSecondary = activeDrawerPane !== "slides";
      const atSlidesEdge = !onSecondary && dx > 0;
      const atNotesEdge = onSecondary && dx < 0;
      const effectiveDx = atSlidesEdge || atNotesEdge ? dx * 0.18 : dx;
      const basePct = onSecondary ? -50 : 0;
      slidesPagerTrack.style.transition = "none";
      slidesPagerTrack.style.transform = `translateX(calc(${basePct}% + ${effectiveDx}px))`;
    } else if (dragAxis === "y" && dy > 8) {
      if (e.cancelable) e.preventDefault();
      if (slidesSheet) {
        slidesSheet.style.transition = "none";
        slidesSheet.style.transform = `translateY(${Math.min(dy * 0.55, 160)}px)`;
      }
    }
  };

  const endDrawerDrag = (clientX, clientY) => {
    if (startX === null || startY === null) {
      return;
    }
    const dx = clientX - startX;
    const dy = clientY - startY;
    const axis = dragAxis;

    if (axis === "x") {
      suppressClickUntil = Date.now() + 250;
      startX = null;
      startY = null;
      dragAxis = null;
      activePointerId = null;
      activeTouchId = null;
      const onSecondary = activeDrawerPane !== "slides";
      if (!onSecondary && dx < -44) {
        haptic();
        setDrawerPane(resolveActiveNotesPane());
      } else if (onSecondary && dx > 44) {
        haptic();
        setDrawerPane("slides");
      } else {
        setDrawerPane(activeDrawerPane);
      }
      return;
    }

    const shouldClose = axis === "y" && allowVerticalDrag && dy > 55 && dy > Math.abs(dx) * 1.15;
    if (shouldClose) {
      suppressClickUntil = Date.now() + 250;
      startX = null;
      startY = null;
      dragAxis = null;
      allowVerticalDrag = false;
      activePointerId = null;
      activeTouchId = null;
      haptic();
      closeModal(slidesModal, { fromDrag: true });
    } else {
      resetDrawerGestures({ restorePane: axis === "x" });
    }
  };

  // Suppress accidental slide-card tap click right after a swipe gesture
  slidesModal.addEventListener(
    "click",
    (e) => {
      if (Date.now() < suppressClickUntil) {
        e.preventDefault();
        e.stopPropagation();
      }
    },
    true
  );

  // Full-sheet touch swipe anywhere in All Slides / Notes (including over .slide-card buttons)
  slidesModal.addEventListener(
    "touchstart",
    (e) => {
      if (!e.touches || e.touches.length !== 1 || activeTouchId !== null) {
        return;
      }
      const target = e.target;
      if (isDrawerControlTarget(target)) {
        return;
      }
      const touch = e.touches[0];
      activeTouchId = touch.identifier;
      beginDrawerDrag(touch.clientX, touch.clientY, target, { allowHorizontal: true });
    },
    { passive: true }
  );

  slidesModal.addEventListener(
    "touchmove",
    (e) => {
      if (activeTouchId === null || !e.touches) {
        return;
      }
      const touch = Array.from(e.touches).find((t) => t.identifier === activeTouchId);
      if (!touch) {
        return;
      }
      moveDrawerDrag(touch.clientX, touch.clientY, e, { allowHorizontal: true });
    },
    { passive: false }
  );

  slidesModal.addEventListener(
    "touchend",
    (e) => {
      if (activeTouchId === null || !e.changedTouches) {
        return;
      }
      const touch = Array.from(e.changedTouches).find((t) => t.identifier === activeTouchId);
      if (!touch) {
        return;
      }
      endDrawerDrag(touch.clientX, touch.clientY);
    },
    { passive: true }
  );

  slidesModal.addEventListener("touchcancel", resetDrawerGestures, { passive: true });

  // Desktop mouse drag on the drawer handle / header
  slidesModal.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "mouse" || e.button !== 0 || activePointerId !== null) {
      return;
    }
    const target = e.target;
    if (isDrawerControlTarget(target)) {
      return;
    }
    if (!target || typeof target.closest !== "function" || !target.closest(".drawer-handle, .modal-header")) {
      return;
    }
    activePointerId = e.pointerId;
    beginDrawerDrag(e.clientX, e.clientY, target, { allowHorizontal: false });
    if (typeof slidesModal.setPointerCapture === "function") {
      try {
        slidesModal.setPointerCapture(e.pointerId);
      } catch (_) {}
    }
  });

  slidesModal.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || e.pointerId !== activePointerId) {
      return;
    }
    moveDrawerDrag(e.clientX, e.clientY, e, { allowHorizontal: false });
  });

  slidesModal.addEventListener("pointerup", (e) => {
    if (e.pointerType !== "mouse" || e.pointerId !== activePointerId) {
      return;
    }
    if (typeof slidesModal.releasePointerCapture === "function") {
      try {
        slidesModal.releasePointerCapture(e.pointerId);
      } catch (_) {}
    }
    endDrawerDrag(e.clientX, e.clientY);
  });

  slidesModal.addEventListener("pointercancel", (e) => {
    if (e.pointerType === "mouse" && e.pointerId === activePointerId) {
      resetDrawerGestures();
    }
  });

  async function submitJumpInput() {
    if (!jumpInput) {
      return;
    }
    const ok = await onJumpToSlide(jumpInput.value, jumpModeSelect ? jumpModeSelect.value : undefined);
    if (ok !== false) {
      closeIfOpen();
    }
  }

  if (jumpGoBtn) {
    jumpGoBtn.addEventListener("click", submitJumpInput);
  }
  if (jumpInput) {
    jumpInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitJumpInput();
      }
    });
  }
  if (jumpModeSelect) {
    jumpModeSelect.addEventListener("change", () => {
      onUpdateSlideSettings({ jump_mode: jumpModeSelect.value });
    });
  }

  if (typeof window !== "undefined") {
    window.addEventListener("slider:localechange", () => {
      applyNotesReadability({ persist: false });
    });
  }

  return {
    setDrawerPane,
    syncNotesUi,
    resetDeckIfChanged,
    syncSlideControls,
    open,
    closeIfOpen,
    getJumpMode: () => jumpModeSelect.value,
  };
}
