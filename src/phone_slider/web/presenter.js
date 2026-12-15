// Presentation HUD, speaker notes, rehearsal timer, live preview, SSE sync, and All Slides modal

const NOTES_OPEN_KEY = "phone_slider_notes_open";

const ICON_SPECS = {
  powerpoint: { color: "#d24726", label: "P" },
  impress: { color: "#e65100", label: "I" },
  onlyoffice: { color: "#ea580c", label: "O" },
  keynote: { color: "#0284c7", label: "K" },
  slides: { color: "#eab308", label: "S" },
  pdf: { color: "#dc2626", label: "PDF" },
  browser: { color: "#2563eb", label: "W" },
  terminal: { color: "#16a34a", label: ">_" },
  editor: { color: "#7c3aed", label: "{}" },
  window: { color: "#475569", label: "□" },
};

export function createPresenterController({
  basePath,
  openModal,
  closeModal,
  postJson,
  setStatus,
  showToast,
  haptic,
  onMutedChange,
  onPresentingChange,
  onAdminChange,
  onBlackChange,
  onTransferChange,
  onAdminStateChanged,
}) {
  const presenterBar = document.getElementById("presenter-bar");
  const windowIconEl = document.getElementById("window-icon");
  const windowTitleEl = document.getElementById("window-title");
  const windowAppEl = document.getElementById("window-app");
  const slideCounterEl = document.getElementById("slide-counter");
  const slidesOpenBtn = document.getElementById("slides-open-btn");
  const presenterTools = document.getElementById("presenter-tools");
  const notesToggleBtn = document.getElementById("notes-toggle-btn");
  const notesDot = document.getElementById("notes-dot");
  const speakerNotesCard = document.getElementById("speaker-notes-card");
  const timerToggleBtn = document.getElementById("timer-toggle-btn");
  const timerDisplay = document.getElementById("timer-display");
  const timerResetBtn = document.getElementById("timer-reset-btn");

  const previewToggleBtn = document.getElementById("preview-toggle-btn");
  const previewCard = document.getElementById("preview-card");
  const previewEmpty = document.getElementById("preview-empty");
  const previewBlack = document.getElementById("preview-black");
  const previewSpinner = document.getElementById("preview-spinner");
  const previewRefreshBtn = document.getElementById("preview-refresh-btn");

  const slidesModal = document.getElementById("slides-modal");
  const slidesGrid = document.getElementById("slides-grid");
  const jumpInput = document.getElementById("jump-input");
  const jumpGoBtn = document.getElementById("jump-go-btn");
  const totalInput = document.getElementById("total-input");
  const totalSaveBtn = document.getElementById("total-save-btn");
  const jumpModeSelect = document.getElementById("jump-mode-select");

  let previewImg = null;
  let eventSource = null;
  let fallbackPollTimer = null;
  let presentationHud = false;
  let pointerMode = false;
  let isPresenting = false;
  let isBlacked = false;
  let previewEnabled = false;
  let previewVisible = true;
  let lastPreviewVersion = -1;
  let lastPreviewKey = "";
  let lastDeckId = 0;
  let latestState = null;
  let activeBlobUrl = null;
  let notesOpen = false;
  let lastNoteKey = "";
  let timerRunning = false;
  let timerElapsedMs = 0;
  let timerStartedAt = 0;
  let timerTick = null;

  try {
    notesOpen = localStorage.getItem(NOTES_OPEN_KEY) === "1";
  } catch (_) {}

  const canShowPreview = () => previewEnabled && (pointerMode || (presentationHud && isPresenting));

  function revokeActiveBlob() {
    if (activeBlobUrl) {
      URL.revokeObjectURL(activeBlobUrl);
      activeBlobUrl = null;
    }
  }

  function formatTimer(totalSec) {
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    const mm = String(mins).padStart(2, "0");
    const ss = String(secs).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  function updateTimerUi() {
    if (!timerDisplay || !timerToggleBtn || !timerResetBtn) {
      return;
    }
    const elapsed = timerElapsedMs + (timerRunning ? Date.now() - timerStartedAt : 0);
    const secs = Math.max(0, Math.floor(elapsed / 1000));
    timerDisplay.textContent = formatTimer(secs);
    timerToggleBtn.classList.toggle("is-running", timerRunning);
    timerToggleBtn.setAttribute("aria-pressed", String(timerRunning));
    timerResetBtn.hidden = elapsed < 500 && !timerRunning;
  }

  function syncNotesAndTimerUi(state) {
    if (!presenterTools || !notesToggleBtn || !speakerNotesCard) {
      return;
    }
    const show = Boolean(presentationHud && !pointerMode && isPresenting);
    presenterTools.hidden = !show;
    if (!show) {
      return;
    }
    let notesText = "";
    if (state) {
      if (typeof state.current_notes === "string" && state.current_notes) {
        notesText = state.current_notes;
      } else if (Array.isArray(state.slides)) {
        const curNum = state.current_slide || 1;
        const slideObj = state.slides.find((s) => s.number === curNum);
        if (slideObj && typeof slideObj.notes === "string") {
          notesText = slideObj.notes;
        }
      }
    }
    const trimmed = notesText.trim();
    const hasNotes = Boolean(trimmed);
    const noteKey = state ? `${state.deck_id || 0}:${state.current_slide || 1}` : "";
    if (noteKey !== lastNoteKey) {
      lastNoteKey = noteKey;
      speakerNotesCard.scrollTop = 0;
    }
    speakerNotesCard.textContent = hasNotes ? trimmed : "No speaker notes on this slide.";
    speakerNotesCard.classList.toggle("is-empty", !hasNotes);
    if (notesDot) {
      notesDot.hidden = !hasNotes;
    }
    notesToggleBtn.setAttribute("aria-expanded", String(notesOpen));
    speakerNotesCard.hidden = !notesOpen;
    updateTimerUi();
  }

  function renderWindowIcon(iconKey) {
    const spec = ICON_SPECS[iconKey] || ICON_SPECS.window;
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");

    const rect = document.createElementNS(svgNS, "rect");
    rect.setAttribute("width", "24");
    rect.setAttribute("height", "24");
    rect.setAttribute("rx", "6");
    rect.setAttribute("fill", spec.color);
    svg.appendChild(rect);

    const text = document.createElementNS(svgNS, "text");
    text.setAttribute("x", "12");
    text.setAttribute("y", "16");
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("fill", "#ffffff");
    text.setAttribute("font-family", "sans-serif");
    text.setAttribute("font-weight", "700");
    text.setAttribute("font-size", spec.label.length > 2 ? "8.5" : "11");
    text.textContent = spec.label;
    svg.appendChild(text);

    windowIconEl.replaceChildren(svg);
  }

  function ensurePreviewImg() {
    if (previewImg) {
      return previewImg;
    }
    const img = document.createElement("img");
    img.id = "preview-img";
    img.className = "preview-img";
    img.alt = "Live slide preview";
    img.hidden = true;
    img.addEventListener("load", () => {
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    });
    img.addEventListener("error", () => {
      img.hidden = true;
      previewEmpty.hidden = false;
      previewCard.classList.remove("is-loading", "is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    });
    previewCard.insertBefore(img, previewEmpty);
    previewImg = img;
    return img;
  }

  function loadPreviewFrame(version, { force = false, deckSlide = null, deckId = 0 } = {}) {
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (isBlacked && !pointerMode && presentationHud) {
      return;
    }
    if (!force && deckSlide !== null) {
      const resolvedDeckId = deckId || 0;
      const key = `deck:${resolvedDeckId}:${deckSlide}`;
      if (key === lastPreviewKey) {
        return;
      }
      lastPreviewKey = key;
      const img = ensurePreviewImg();
      revokeActiveBlob();
      previewCard.classList.add("is-loading");
      if (previewSpinner) {
        previewSpinner.hidden = false;
      }
      const deckQuery = resolvedDeckId ? `?d=${encodeURIComponent(resolvedDeckId)}` : "";
      img.src = `${basePath}/api/slides/${deckSlide}/thumb${deckQuery}`;
      if (img.complete && img.naturalWidth > 0) {
        previewCard.classList.remove("is-loading");
        previewCard.classList.add("is-loaded");
        if (previewSpinner) {
          previewSpinner.hidden = true;
        }
      }
      return;
    }
    if (
      !force &&
      version !== undefined &&
      version <= lastPreviewVersion &&
      lastPreviewKey === `live:${lastPreviewVersion}`
    ) {
      return;
    }
    if (version !== undefined) {
      lastPreviewVersion = version;
    }
    lastPreviewKey = force ? `force:${Date.now()}` : `live:${lastPreviewVersion}`;
    previewCard.classList.add("is-loading");
    if (previewSpinner) {
      previewSpinner.hidden = false;
    }
    const qs = force ? `force=1&t=${Date.now()}` : `v=${lastPreviewVersion}`;
    const img = ensurePreviewImg();
    revokeActiveBlob();
    img.src = `${basePath}/api/preview?${qs}`;
    if (img.complete && img.naturalWidth > 0) {
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    }
  }

  function syncPreviewForState(state, { force = false } = {}) {
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (!state) {
      loadPreviewFrame(undefined, { force: force || lastPreviewVersion < 0 });
      return;
    }
    if (
      !force &&
      !pointerMode &&
      state.preview_source === "deck" &&
      state.thumbs_ready &&
      state.current_slide
    ) {
      loadPreviewFrame(state.preview_version, {
        deckSlide: state.current_slide,
        deckId: state.deck_id || 0,
      });
    } else if (force || state.preview_version !== undefined) {
      loadPreviewFrame(state.preview_version, { force });
    }
  }

  function updatePreviewVisibility() {
    const allowed = canShowPreview();
    const show = allowed && previewVisible;
    previewToggleBtn.hidden = !allowed;
    previewCard.hidden = !show;
    previewToggleBtn.classList.toggle("active", show);
    previewToggleBtn.setAttribute("aria-pressed", String(show));
    const showBlack = Boolean(show && isBlacked && presentationHud && !pointerMode);
    previewCard.classList.toggle("is-blacked", showBlack);
    if (previewBlack) {
      previewBlack.hidden = !showBlack;
    }
    if (!show) {
      lastPreviewKey = "";
      revokeActiveBlob();
      if (previewImg) {
        previewImg.hidden = true;
        previewImg.removeAttribute("src");
      }
      previewCard.classList.remove("is-loading", "is-loaded");
      return;
    }
    if (!showBlack) {
      syncPreviewForState(latestState, { force: !latestState && lastPreviewVersion < 0 });
    }
  }

  function handleBinaryPreview(buffer) {
    if (!(buffer instanceof ArrayBuffer) || buffer.byteLength <= 9) {
      return;
    }
    if (!canShowPreview() || !previewVisible || (isBlacked && !pointerMode && presentationHud)) {
      return;
    }
    const bytes = new Uint8Array(buffer);
    if (bytes[0] !== 0x50 || bytes[1] !== 0x53 || bytes[2] !== 0x46 || bytes[3] !== 0x31) {
      return;
    }
    const mimeCode = bytes[4];
    const mime = mimeCode === 1 ? "image/jpeg" : mimeCode === 2 ? "image/bmp" : "";
    if (!mime) {
      return;
    }
    const view = new DataView(buffer);
    const frameVer = view.getUint32(5, false);
    if (frameVer < lastPreviewVersion) {
      return;
    }
    lastPreviewVersion = frameVer;
    lastPreviewKey = `live:${frameVer}`;
    const blobUrl = URL.createObjectURL(new Blob([bytes.subarray(9)], { type: mime }));
    const img = ensurePreviewImg();
    const prevUrl = activeBlobUrl;
    activeBlobUrl = blobUrl;
    img.src = blobUrl;
    if (prevUrl && prevUrl !== blobUrl) {
      URL.revokeObjectURL(prevUrl);
    }
  }

  function renderSlidesGrid(state) {
    const slides = Array.isArray(state.slides) ? state.slides : [];
    const cur = state.current_slide || 1;
    const deckId = state.deck_id || 0;
    const deckName = state.deck_name || "";
    const thumbsLoading = Boolean(state.thumbs_loading);
    const deckSig =
      `${deckId}|${deckName}|${thumbsLoading ? 1 : 0}|` +
      slides.map((s) => `${s.number}:${s.has_thumbnail ? 1 : 0}:${s.title || ""}`).join("|");

    if (slidesGrid.dataset.deckSig === deckSig && slidesGrid.children.length === slides.length) {
      Array.from(slidesGrid.children).forEach((card, idx) => {
        const num = slides[idx] ? slides[idx].number : idx + 1;
        card.classList.toggle("current", num === cur);
      });
      return;
    }

    slidesGrid.dataset.deckSig = deckSig;
    const deckQuery = deckId ? `?d=${encodeURIComponent(deckId)}` : "";
    const frag = document.createDocumentFragment();
    slides.forEach((slide, idx) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = `slide-card${slide.number === cur ? " current" : ""}`;
      card.style.setProperty("--stagger", String(Math.min(idx, 11)));

      if (slide.has_thumbnail || thumbsLoading) {
        const wrap = document.createElement("div");
        wrap.className = "slide-thumb-wrap is-loading";
        if (slide.has_thumbnail) {
          const img = document.createElement("img");
          img.className = "slide-thumb";
          img.loading = "lazy";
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
        await jumpToSlide(slide.number);
        closeModal(slidesModal);
      });
      frag.appendChild(card);
    });
    slidesGrid.replaceChildren(frag);
  }

  function renderPresenterState(state) {
    latestState = state;
    if (!state) {
      return;
    }
    if (onMutedChange && state.client_muted !== undefined) {
      onMutedChange(Boolean(state.client_muted));
    }
    if (onAdminChange && state.is_admin !== undefined) {
      onAdminChange(Boolean(state.is_admin));
    }
    if (onTransferChange && state.pending_transfer !== undefined) {
      onTransferChange(state.pending_transfer);
    }
    isBlacked = Boolean(state.is_blacked && presentationHud && !pointerMode);
    if (onBlackChange && presentationHud && state.is_blacked !== undefined) {
      onBlackChange(isBlacked);
    }
    if (!presentationHud) {
      if (pointerMode) {
        updatePreviewVisibility();
        syncPreviewForState(state);
      }
      return;
    }

    const nextPresenting = Boolean(state.is_presenting);
    const presentingChanged = nextPresenting !== isPresenting;
    isPresenting = nextPresenting;
    if (presentingChanged && onPresentingChange) {
      onPresentingChange(isPresenting);
    }
    presenterBar.hidden = !isPresenting;
    slidesOpenBtn.hidden = !isPresenting;

    const win = state.window || {};
    renderWindowIcon(win.icon_key || "window");
    windowTitleEl.textContent = win.title || state.deck_name || "No active window";
    windowAppEl.textContent = win.app_id || (state.deck_name ? `Deck: ${state.deck_name}` : "Ready");

    const cur = state.current_slide || 1;
    const tot = state.total_slides;
    slideCounterEl.textContent = isPresenting
      ? tot
        ? `Slide ${cur} / ${tot}`
        : `Slide ${cur}`
      : "No presentation";

    if (!isPresenting && !slidesModal.hidden && !slidesModal.classList.contains("is-closing")) {
      closeModal(slidesModal);
    }

    const nextDeckId = state.deck_id || 0;
    const nextDeckName = state.deck_name || "";
    if (nextDeckId !== lastDeckId || nextDeckName !== (slidesGrid.dataset.deckName || "")) {
      lastDeckId = nextDeckId;
      slidesGrid.dataset.deckName = nextDeckName;
      slidesGrid.dataset.deckSig = "";
      slidesGrid.replaceChildren();
    }

    if (isPresenting) {
      if (document.activeElement !== jumpInput) {
        jumpInput.value = String(cur);
      }
      if (document.activeElement !== totalInput) {
        totalInput.value = tot ? String(tot) : "";
      }
      if (state.jump_mode) {
        jumpModeSelect.value = state.jump_mode;
      }
      if (!slidesModal.hidden) {
        renderSlidesGrid(state);
      }
    }

    updatePreviewVisibility();
    syncPreviewForState(state);
    syncNotesAndTimerUi(state);
  }

  async function fetchState() {
    try {
      const resp = await fetch(`${basePath}/api/state`);
      if (!resp.ok) {
        return;
      }
      renderPresenterState(await resp.json());
    } catch (_) {}
  }

  async function jumpToSlide(targetSlide) {
    const slideNum = Number.parseInt(targetSlide, 10);
    if (!Number.isFinite(slideNum) || slideNum < 1) {
      showToast("Enter a valid slide number");
      return;
    }
    haptic();
    const data = await postJson("/api/jump", { slide: slideNum, jump_mode: jumpModeSelect.value });
    if (data) {
      renderPresenterState(data);
    }
  }

  async function updateSlideSettings(payload) {
    const data = await postJson("/api/state", payload);
    if (data) {
      renderPresenterState(data);
    }
  }

  function openSlidesModal(triggerEl) {
    if (!presentationHud || !isPresenting) {
      return;
    }
    slidesGrid.classList.remove("is-entering");
    if (latestState) {
      renderSlidesGrid(latestState);
    }
    void slidesGrid.offsetWidth;
    slidesGrid.classList.add("is-entering");
    openModal(slidesModal, triggerEl || slidesOpenBtn);
    fetchState();
  }

  function connectEvents() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    clearInterval(fallbackPollTimer);

    if (typeof EventSource === "function") {
      const es = new EventSource(`${basePath}/api/events`);
      eventSource = es;
      es.addEventListener("state", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (data.window) {
            renderPresenterState(data);
          } else {
            if (onTransferChange && data.pending_transfer !== undefined) {
              onTransferChange(data.pending_transfer);
            }
            if (!pointerMode && presentationHud && data.is_blacked !== undefined) {
              isBlacked = Boolean(data.is_blacked);
              if (onBlackChange) {
                onBlackChange(isBlacked);
              }
            }
            if (!pointerMode && presentationHud && data.is_presenting === false) {
              isPresenting = false;
              isBlacked = false;
              if (onBlackChange) {
                onBlackChange(false);
              }
              presenterBar.hidden = true;
              slidesOpenBtn.hidden = true;
              syncNotesAndTimerUi(data);
              updatePreviewVisibility();
            } else if (!pointerMode && presentationHud && data.is_presenting === true) {
              isPresenting = true;
              presenterBar.hidden = false;
              slidesOpenBtn.hidden = false;
              if (latestState) {
                latestState.is_presenting = true;
                if (data.deck_id !== undefined) {
                  latestState.deck_id = data.deck_id;
                }
                if (data.deck_name !== undefined) {
                  latestState.deck_name = data.deck_name;
                }
                if (data.preview_source !== undefined) {
                  latestState.preview_source = data.preview_source;
                }
                if (data.thumbs_ready !== undefined) {
                  latestState.thumbs_ready = data.thumbs_ready;
                }
                if (data.current_slide !== undefined) {
                  latestState.current_slide = data.current_slide;
                }
                if (data.preview_version !== undefined) {
                  latestState.preview_version = data.preview_version;
                }
                if (data.current_notes !== undefined) {
                  latestState.current_notes = data.current_notes;
                }
              }
              syncNotesAndTimerUi(data);
              if ((data.deck_id || 0) !== lastDeckId) {
                lastDeckId = data.deck_id || 0;
                slidesGrid.dataset.deckSig = "";
                slidesGrid.replaceChildren();
              }
              updatePreviewVisibility();
              if (!isBlacked) {
                syncPreviewForState(data);
              }
            }
            if (presentationHud || pointerMode) {
              fetchState();
            } else if (onAdminStateChanged) {
              onAdminStateChanged();
            }
          }
          setStatus("connected");
        } catch (_) {}
      });
      es.addEventListener("preview", (evt) => {
        try {
          if (!canShowPreview()) {
            return;
          }
          const data = JSON.parse(evt.data);
          if (!pointerMode && latestState && latestState.preview_source === "deck" && latestState.thumbs_ready) {
            return;
          }
          loadPreviewFrame(data.preview_version);
        } catch (_) {}
      });
      es.onerror = () => {
        setStatus("error");
      };
      return;
    }

    if (!presentationHud && !pointerMode) {
      return;
    }

    fetchState();
    fallbackPollTimer = setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchState();
      }
    }, 3000);
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });
  previewRefreshBtn.addEventListener("click", () => {
    loadPreviewFrame(undefined, { force: true });
  });
  slidesOpenBtn.addEventListener("click", () => openSlidesModal(slidesOpenBtn));

  if (notesToggleBtn && speakerNotesCard) {
    notesToggleBtn.addEventListener("click", () => {
      notesOpen = !notesOpen;
      try {
        localStorage.setItem(NOTES_OPEN_KEY, notesOpen ? "1" : "0");
      } catch (_) {}
      notesToggleBtn.setAttribute("aria-expanded", String(notesOpen));
      speakerNotesCard.hidden = !notesOpen;
    });
  }
  if (timerToggleBtn && timerResetBtn) {
    timerToggleBtn.addEventListener("click", () => {
      if (timerRunning) {
        timerElapsedMs += Date.now() - timerStartedAt;
        timerRunning = false;
        clearInterval(timerTick);
        timerTick = null;
      } else {
        timerStartedAt = Date.now();
        timerRunning = true;
        clearInterval(timerTick);
        timerTick = setInterval(updateTimerUi, 500);
      }
      updateTimerUi();
    });
    timerResetBtn.addEventListener("click", () => {
      timerRunning = false;
      timerElapsedMs = 0;
      timerStartedAt = 0;
      clearInterval(timerTick);
      timerTick = null;
      updateTimerUi();
    });
  }

  const slidesSheet = slidesModal.querySelector(".modal-sheet");
  let modalStartX = null;
  let modalStartY = null;
  let allowModalSwipeDown = false;

  function resetModalDrag() {
    modalStartX = null;
    modalStartY = null;
    allowModalSwipeDown = false;
    if (slidesSheet) {
      slidesSheet.style.transform = "";
      slidesSheet.style.transition = "";
    }
  }

  slidesModal.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length !== 1) {
        return;
      }
      const target = e.target;
      if (target instanceof HTMLElement && target.closest("input, select")) {
        allowModalSwipeDown = false;
        return;
      }
      modalStartX = e.touches[0].clientX;
      modalStartY = e.touches[0].clientY;
      allowModalSwipeDown = !slidesGrid.contains(target) || slidesGrid.scrollTop <= 1;
    },
    { passive: true }
  );

  slidesModal.addEventListener(
    "touchmove",
    (e) => {
      if (!allowModalSwipeDown || modalStartY === null || modalStartX === null || e.touches.length !== 1) {
        return;
      }
      const dx = e.touches[0].clientX - modalStartX;
      const dy = e.touches[0].clientY - modalStartY;
      if (dy > 8 && dy > Math.abs(dx) * 1.1) {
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
      if (modalStartX === null || modalStartY === null || e.changedTouches.length !== 1) {
        resetModalDrag();
        return;
      }
      const dx = e.changedTouches[0].clientX - modalStartX;
      const dy = e.changedTouches[0].clientY - modalStartY;
      const shouldClose = allowModalSwipeDown && dy > 55 && dy > Math.abs(dx) * 1.2;
      if (shouldClose) {
        modalStartX = null;
        modalStartY = null;
        allowModalSwipeDown = false;
        haptic();
        closeModal(slidesModal, { fromDrag: true });
      } else {
        resetModalDrag();
      }
    },
    { passive: true }
  );

  slidesModal.addEventListener("touchcancel", resetModalDrag);

  jumpGoBtn.addEventListener("click", () => jumpToSlide(jumpInput.value));
  jumpInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      jumpToSlide(jumpInput.value);
    }
  });
  totalSaveBtn.addEventListener("click", () => {
    const tot = Number.parseInt(totalInput.value, 10);
    if (Number.isFinite(tot) && tot >= 1) {
      updateSlideSettings({ total_slides: tot });
    }
  });
  jumpModeSelect.addEventListener("change", () => {
    updateSlideSettings({ jump_mode: jumpModeSelect.value });
  });

  return {
    applyConfig(config) {
      presentationHud = Boolean(config.presentation_hud);
      pointerMode = Boolean(config.pointer_mode);
      previewEnabled = Boolean(config.enable_preview);
      presenterBar.hidden = !(presentationHud && isPresenting);
      slidesOpenBtn.hidden = !(presentationHud && isPresenting);
      updatePreviewVisibility();
    },
    isHudEnabled: () => presentationHud,
    isPresenting: () => isPresenting,
    hasEventSource: () => Boolean(eventSource),
    fetchState,
    connectEvents,
    handleBinaryPreview,
    openSlidesModal: () => openSlidesModal(slidesOpenBtn),
    hideAll() {
      isPresenting = false;
      presenterBar.hidden = true;
      slidesOpenBtn.hidden = true;
      if (presenterTools) {
        presenterTools.hidden = true;
      }
      previewToggleBtn.hidden = true;
      previewCard.hidden = true;
      revokeActiveBlob();
    },
  };
}
