// Unified Slides/Notes modal drawer, slide grid, jump controls, and X/Y touch swipe gestures

import {
  bindTablistKeyboard,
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
  let activeDrawerPane = initialPane === "notes" ? "notes" : "slides";
  let lastDeckId = 0;
  let lastNoteKey = "";
  let lastStageNoteKey = "";
  let notesFontRem = 0.98;
  let notesOled = false;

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

  function setDrawerPane(pane) {
    activeDrawerPane = pane === "notes" ? "notes" : "slides";
    safeStorageSet(
      typeof sessionStorage !== "undefined" ? sessionStorage : null,
      DRAWER_PANE_KEY,
      activeDrawerPane
    );
    if (slidesModal) {
      slidesModal.setAttribute(
        "aria-labelledby",
        activeDrawerPane === "notes" ? "drawer-tab-notes" : "drawer-tab-slides"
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
      slidesPagerTrack.style.transform =
        activeDrawerPane === "notes" ? "translateX(-50%)" : "translateX(0%)";
    }
    if (drawerPaneSlides) {
      drawerPaneSlides.inert = activeDrawerPane !== "slides";
    }
    if (drawerPaneNotes) {
      drawerPaneNotes.inert = activeDrawerPane !== "notes";
    }
  }

  function syncNotesUi(state) {
    const trimmed = extractSlideNotes(state);
    const hasNotes = Boolean(trimmed);
    const cur = state && state.current_slide ? state.current_slide : 1;
    const tot = state ? state.total_slides : null;
    const badgeText = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;
    const bodyText = hasNotes ? trimmed : "No speaker notes on this slide.";
    const noteKey = state ? `${state.deck_id || 0}:${cur}` : "";
    if (notesSlideBadge) {
      notesSlideBadge.textContent = badgeText;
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
  }

  function renderSlidesGrid(state) {
    const slides = Array.isArray(state.slides) ? state.slides : [];
    const cur = state.current_slide || 1;
    const deckId = state.deck_id || 0;
    const deckName = state.deck_name || "";
    const thumbsLoading = Boolean(state.thumbs_loading);
    const isDeckOpenOnly = state.presentation_phase === "deck_open";
    const deckSig =
      `${deckId}|${deckName}|${thumbsLoading ? 1 : 0}|${isDeckOpenOnly ? 1 : 0}|` +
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
        card.classList.toggle("is-editor-disabled", isDeckOpenOnly);
        card.disabled = isDeckOpenOnly;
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
      card.className = `slide-card${isCurrent ? " current" : ""}${isDeckOpenOnly ? " is-editor-disabled" : ""}${diffCls}`;
      card.disabled = isDeckOpenOnly;
      if (isDeckOpenOnly) {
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

      if (slide.has_thumbnail || thumbsLoading) {
        const wrap = document.createElement("div");
        wrap.className = "slide-thumb-wrap is-loading";
        if (slide.has_thumbnail) {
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
      slidesGrid.dataset.deckName = nextName;
      slidesGrid.dataset.deckSig = "";
      slidesGrid.replaceChildren();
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
    const targetPane = pane === "slides" || pane === "notes" ? pane : activeDrawerPane;
    setDrawerPane(targetPane);
    syncNotesUi(latestState);
    openModal(slidesModal, triggerEl);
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

  const resetDrawerGestures = () => {
    startX = null;
    startY = null;
    dragAxis = null;
    allowVerticalDrag = false;
    if (slidesSheet) {
      slidesSheet.style.transform = "";
      slidesSheet.style.transition = "";
    }
    setDrawerPane(activeDrawerPane);
  };

  slidesModal.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length !== 1) {
        return;
      }
      const target = e.target;
      if (target instanceof HTMLElement && target.closest("input, select")) {
        startX = null;
        startY = null;
        return;
      }
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
      dragAxis = null;
      const activeScroll = activeDrawerPane === "slides" ? slidesGrid : speakerNotesBody;
      allowVerticalDrag = !activeScroll || !activeScroll.contains(target) || activeScroll.scrollTop <= 1;
    },
    { passive: true }
  );

  slidesModal.addEventListener(
    "touchmove",
    (e) => {
      if (startX === null || startY === null || e.touches.length !== 1) {
        return;
      }
      const dx = e.touches[0].clientX - startX;
      const dy = e.touches[0].clientY - startY;
      if (dragAxis === null && Math.hypot(dx, dy) >= 8) {
        if (Math.abs(dx) > Math.abs(dy) * 1.15) {
          dragAxis = "x";
        } else if (dy > 0 && allowVerticalDrag) {
          dragAxis = "y";
        } else {
          dragAxis = "scroll";
        }
      }

      if (dragAxis === "x" && slidesPagerTrack) {
        e.preventDefault();
        const atSlidesEdge = activeDrawerPane === "slides" && dx > 0;
        const atNotesEdge = activeDrawerPane === "notes" && dx < 0;
        const effectiveDx = atSlidesEdge || atNotesEdge ? dx * 0.18 : dx;
        const basePct = activeDrawerPane === "notes" ? -50 : 0;
        slidesPagerTrack.style.transition = "none";
        slidesPagerTrack.style.transform = `translateX(calc(${basePct}% + ${effectiveDx}px))`;
      } else if (dragAxis === "y" && dy > 8) {
        e.preventDefault();
        if (slidesSheet) {
          slidesSheet.style.transition = "none";
          slidesSheet.style.transform = `translateY(${Math.min(dy * 0.55, 160)}px)`;
        }
      }
    },
    { passive: false }
  );

  slidesModal.addEventListener(
    "touchend",
    (e) => {
      if (startX === null || startY === null || e.changedTouches.length !== 1) {
        resetDrawerGestures();
        return;
      }
      const dx = e.changedTouches[0].clientX - startX;
      const dy = e.changedTouches[0].clientY - startY;
      const axis = dragAxis;

      if (axis === "x") {
        startX = null;
        startY = null;
        dragAxis = null;
        if (activeDrawerPane === "slides" && dx < -48) {
          haptic();
          setDrawerPane("notes");
        } else if (activeDrawerPane === "notes" && dx > 48) {
          haptic();
          setDrawerPane("slides");
        } else {
          setDrawerPane(activeDrawerPane);
        }
        return;
      }

      const shouldClose = axis === "y" && allowVerticalDrag && dy > 55 && dy > Math.abs(dx) * 1.2;
      if (shouldClose) {
        startX = null;
        startY = null;
        dragAxis = null;
        allowVerticalDrag = false;
        haptic();
        closeModal(slidesModal, { fromDrag: true });
      } else {
        resetDrawerGestures();
      }
    },
    { passive: true }
  );

  slidesModal.addEventListener("touchcancel", resetDrawerGestures);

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
