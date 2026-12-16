// Presentation HUD, unified Slides/Notes drawer, live preview, SSE sync, and slide jump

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
  onConfigChanged,
}) {
  const presenterBar = document.getElementById("presenter-bar");
  const windowIconEl = document.getElementById("window-icon");
  const windowTitleEl = document.getElementById("window-title");
  const windowAppEl = document.getElementById("window-app");
  const slideCounterEl = document.getElementById("slide-counter");
  const slidesOpenBtn = document.getElementById("slides-open-btn");

  const previewToggleBtn = document.getElementById("preview-toggle-btn");
  const presenterStage = document.getElementById("presenter-stage");
  const previewCard = document.getElementById("preview-card");
  const previewEmpty = document.getElementById("preview-empty");
  const previewBlack = document.getElementById("preview-black");
  const previewSpinner = document.getElementById("preview-spinner");
  const previewRefreshBtn = document.getElementById("preview-refresh-btn");
  const nextPreviewCard = document.getElementById("next-preview-card");
  const nextSlideBadge = document.getElementById("next-slide-badge");
  const nextPreviewImg = document.getElementById("next-preview-img");
  const nextPreviewEmpty = document.getElementById("next-preview-empty");
  const nextSlideTitle = document.getElementById("next-slide-title");
  const stageNotesCard = document.getElementById("stage-notes-card");
  const stageNotesBadge = document.getElementById("stage-notes-badge");
  const stageNotesBody = document.getElementById("stage-notes-body");

  const slidesModal = document.getElementById("slides-modal");
  const slidesDrawerTabs = document.getElementById("slides-drawer-tabs");
  const slidesPagerTrack = document.getElementById("slides-pager-track");
  const drawerPaneSlides = document.getElementById("drawer-pane-slides");
  const drawerPaneNotes = document.getElementById("drawer-pane-notes");
  const notesTabDot = document.getElementById("notes-tab-dot");
  const notesSlideBadge = document.getElementById("notes-slide-badge");
  const speakerNotesBody = document.getElementById("speaker-notes-body");
  const slidesGrid = document.getElementById("slides-grid");
  const jumpInput = document.getElementById("jump-input");
  const jumpGoBtn = document.getElementById("jump-go-btn");
  const totalInput = document.getElementById("total-input");
  const totalSaveBtn = document.getElementById("total-save-btn");
  const jumpModeSelect = document.getElementById("jump-mode-select");

  let previewImg = null;
  let eventSource = null;
  let fallbackPollTimer = null;
  let sseReconnectTimer = null;
  let sseReconnectDelayMs = 1000;
  let currentMode = "";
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
  let lastNoteKey = "";
  let lastStageNoteKey = "";
  let lastNextThumbKey = "";
  let hasNotesForSlide = false;
  let activeDrawerPane = "slides";
  let lastIconKey = "";
  let fetchStateSeq = 0;
  let lastAppliedStateVersion = -1;
  let fetchStateInFlight = false;
  let fetchStatePending = false;

  const tabletStageMq =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(min-width: 768px) and (min-height: 520px)")
      : null;
  const canShowPreview = () => previewEnabled && (pointerMode || (presentationHud && isPresenting));
  const wantsTabletStage = () =>
    Boolean(tabletStageMq && tabletStageMq.matches && presentationHud && !pointerMode && isPresenting);

  function revokeActiveBlob() {
    if (activeBlobUrl) {
      URL.revokeObjectURL(activeBlobUrl);
      activeBlobUrl = null;
    }
  }

  function setDrawerPane(pane) {
    activeDrawerPane = pane === "notes" ? "notes" : "slides";
    if (slidesDrawerTabs) {
      slidesDrawerTabs.querySelectorAll("[data-drawer-pane]").forEach((btn) => {
        const selected = btn.getAttribute("data-drawer-pane") === activeDrawerPane;
        btn.classList.toggle("active", selected);
        btn.setAttribute("aria-selected", String(selected));
      });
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

  function syncNotesModalUi(state) {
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
    hasNotesForSlide = Boolean(trimmed);
    const cur = state && state.current_slide ? state.current_slide : 1;
    const tot = state ? state.total_slides : null;
    const badgeText = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;
    const bodyText = hasNotesForSlide ? trimmed : "No speaker notes on this slide.";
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
      speakerNotesBody.classList.toggle("is-empty", !hasNotesForSlide);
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
      stageNotesBody.classList.toggle("is-empty", !hasNotesForSlide);
    }
    if (notesTabDot) {
      notesTabDot.hidden = !hasNotesForSlide;
    }
  }

  function clearNextPreviewImg(message = "No next slide thumbnail") {
    lastNextThumbKey = "";
    if (nextPreviewImg) {
      nextPreviewImg.hidden = true;
      nextPreviewImg.removeAttribute("src");
    }
    if (nextPreviewEmpty) {
      nextPreviewEmpty.textContent = message;
      nextPreviewEmpty.hidden = false;
    }
  }

  function syncTabletStage(state) {
    if (!presenterStage || !nextPreviewCard || !stageNotesCard) {
      return;
    }
    const tabletActive = wantsTabletStage();
    presenterStage.classList.toggle("is-tablet-stage", tabletActive);
    presenterStage.classList.toggle("no-current-preview", tabletActive && previewCard.hidden);
    nextPreviewCard.hidden = !tabletActive;
    stageNotesCard.hidden = !tabletActive;
    presenterStage.hidden = previewCard.hidden && !tabletActive;

    if (!tabletActive) {
      clearNextPreviewImg();
      return;
    }

    const cur = (state && state.current_slide) || 1;
    const tot = state ? state.total_slides : null;
    const nextNum = cur + 1;
    if (tot && cur >= tot) {
      if (nextSlideBadge) {
        nextSlideBadge.textContent = "Final slide";
      }
      if (nextSlideTitle) {
        nextSlideTitle.textContent = "End of presentation";
      }
      clearNextPreviewImg("End of presentation");
      return;
    }

    if (nextSlideBadge) {
      nextSlideBadge.textContent = tot ? `Slide ${nextNum} / ${tot}` : `Slide ${nextNum}`;
    }
    const slides = state && Array.isArray(state.slides) ? state.slides : [];
    const nextMeta = slides.find((s) => s.number === nextNum);
    if (nextSlideTitle) {
      nextSlideTitle.textContent = (nextMeta && nextMeta.title) ? nextMeta.title : `Slide ${nextNum}`;
    }

    const hasThumb = Boolean(
      state &&
        state.deck_id &&
        state.thumbs_ready &&
        (!tot || nextNum <= tot) &&
        (!nextMeta || nextMeta.has_thumbnail !== false)
    );
    if (!hasThumb) {
      const waitMsg =
        state && state.thumbs_loading
          ? "Rendering slide thumbnails…"
          : "No next slide thumbnail";
      clearNextPreviewImg(waitMsg);
      return;
    }

    const nextKey = `${state.deck_id}:${nextNum}`;
    if (nextKey !== lastNextThumbKey && nextPreviewImg) {
      lastNextThumbKey = nextKey;
      if (nextPreviewEmpty) {
        nextPreviewEmpty.hidden = true;
      }
      nextPreviewImg.hidden = false;
      nextPreviewImg.src = `${basePath}/api/slides/${nextNum}/thumb?d=${encodeURIComponent(state.deck_id)}`;
    }
  }

  function renderWindowIcon(iconKey) {
    const normalized = ICON_SPECS[iconKey] ? iconKey : "window";
    if (normalized === lastIconKey && windowIconEl.childElementCount > 0) {
      return;
    }
    lastIconKey = normalized;
    const spec = ICON_SPECS[normalized];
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
      syncTabletStage(latestState);
      return;
    }
    syncTabletStage(latestState);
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
    if (!state) {
      return;
    }
    if (
      typeof state.state_version === "number" &&
      state.state_version < lastAppliedStateVersion &&
      (!state.mode || !currentMode || state.mode === currentMode)
    ) {
      return;
    }
    if (typeof state.state_version === "number") {
      lastAppliedStateVersion = state.state_version;
    }
    latestState = state;
    if (state.mode && currentMode && state.mode !== currentMode) {
      if (onConfigChanged) {
        onConfigChanged(state.mode);
      }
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
    syncNotesModalUi(state);
  }

  async function fetchState() {
    if (fetchStateInFlight) {
      fetchStatePending = true;
      return;
    }
    fetchStateInFlight = true;
    const reqSeq = ++fetchStateSeq;
    try {
      const resp = await fetch(`${basePath}/api/state`);
      if (!resp.ok || reqSeq !== fetchStateSeq) {
        return;
      }
      const data = await resp.json();
      if (reqSeq !== fetchStateSeq) {
        return;
      }
      renderPresenterState(data);
    } catch (_) {
    } finally {
      fetchStateInFlight = false;
      if (fetchStatePending) {
        fetchStatePending = false;
        fetchState();
      }
    }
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

  function openSlidesModal(triggerEl, pane = "slides") {
    if (!presentationHud || !isPresenting) {
      return;
    }
    setDrawerPane(pane);
    syncNotesModalUi(latestState);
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
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    clearInterval(fallbackPollTimer);

    if (typeof EventSource === "function") {
      const es = new EventSource(`${basePath}/api/events`);
      eventSource = es;
      es.onopen = () => {
        sseReconnectDelayMs = 1000;
        setStatus("connected");
      };
      es.addEventListener("config", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (data && data.mode && data.mode !== currentMode && onConfigChanged) {
            onConfigChanged(data.mode);
          }
        } catch (_) {}
      });
      es.addEventListener("state", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (data && data.mode && currentMode && data.mode !== currentMode) {
            if (onConfigChanged) {
              onConfigChanged(data.mode);
            }
            return;
          }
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
              syncNotesModalUi(data);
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
                if (data.thumbs_loading !== undefined) {
                  latestState.thumbs_loading = data.thumbs_loading;
                }
                if (data.current_slide !== undefined) {
                  latestState.current_slide = data.current_slide;
                }
                if (data.total_slides !== undefined) {
                  latestState.total_slides = data.total_slides;
                }
                if (data.preview_version !== undefined) {
                  latestState.preview_version = data.preview_version;
                }
                if (data.current_notes !== undefined) {
                  latestState.current_notes = data.current_notes;
                }
              }
              syncNotesModalUi(data);
              if ((data.deck_id || 0) !== lastDeckId) {
                lastDeckId = data.deck_id || 0;
                slidesGrid.dataset.deckSig = "";
                slidesGrid.replaceChildren();
              }
              updatePreviewVisibility();
              syncTabletStage(latestState || data);
              if (!isBlacked) {
                syncPreviewForState(data);
              }
            }
            if (presentationHud || pointerMode) {
              fetchState();
            } else if (onAdminStateChanged && !currentMode) {
              onAdminStateChanged();
            } else {
              fetchState();
              if (onAdminStateChanged) {
                onAdminStateChanged();
              }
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
        if (es.readyState === EventSource.CLOSED) {
          if (eventSource === es) {
            eventSource = null;
          }
          clearTimeout(sseReconnectTimer);
          const delay = sseReconnectDelayMs;
          sseReconnectDelayMs = Math.min(8000, Math.round(sseReconnectDelayMs * 1.6));
          sseReconnectTimer = setTimeout(() => {
            sseReconnectTimer = null;
            if (!eventSource && document.visibilityState !== "hidden") {
              connectEvents();
              fetchState();
            }
          }, delay);
        }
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

  function disconnectEvents() {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
    if (eventSource) {
      try {
        eventSource.close();
      } catch (_) {}
      eventSource = null;
    }
    clearInterval(fallbackPollTimer);
    fallbackPollTimer = null;
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });
  previewRefreshBtn.addEventListener("click", () => {
    loadPreviewFrame(undefined, { force: true });
  });
  slidesOpenBtn.addEventListener("click", () => openSlidesModal(slidesOpenBtn));

  if (slidesDrawerTabs) {
    const drawerTabBtns = Array.from(slidesDrawerTabs.querySelectorAll("[data-drawer-pane]"));
    drawerTabBtns.forEach((btn, idx) => {
      btn.addEventListener("click", () => {
        const pane = btn.getAttribute("data-drawer-pane");
        if (pane && pane !== activeDrawerPane) {
          haptic();
          setDrawerPane(pane);
        }
      });
      btn.addEventListener("keydown", (e) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
          return;
        }
        e.preventDefault();
        let nextIdx = idx;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % drawerTabBtns.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + drawerTabBtns.length) % drawerTabBtns.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = drawerTabBtns.length - 1;
        const targetBtn = drawerTabBtns[nextIdx];
        const pane = targetBtn.getAttribute("data-drawer-pane");
        if (pane) {
          haptic();
          setDrawerPane(pane);
          targetBtn.focus();
        }
      });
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

  if (nextPreviewImg) {
    nextPreviewImg.addEventListener("error", () => {
      nextPreviewImg.hidden = true;
      if (nextPreviewEmpty) {
        nextPreviewEmpty.textContent = "Thumbnail unavailable";
        nextPreviewEmpty.hidden = false;
      }
    });
  }

  if (tabletStageMq) {
    const onTabletMqChange = () => {
      updatePreviewVisibility();
      syncTabletStage(latestState);
    };
    if (typeof tabletStageMq.addEventListener === "function") {
      tabletStageMq.addEventListener("change", onTabletMqChange);
    } else if (typeof tabletStageMq.addListener === "function") {
      tabletStageMq.addListener(onTabletMqChange);
    }
  }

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
      const nextMode = config.mode || "";
      const modeChanged = Boolean(currentMode && nextMode && currentMode !== nextMode);
      currentMode = nextMode;
      presentationHud = Boolean(config.presentation_hud);
      pointerMode = Boolean(config.pointer_mode);
      previewEnabled = Boolean(config.enable_preview);
      if (modeChanged) {
        isPresenting = false;
        isBlacked = false;
        lastPreviewKey = "";
        lastPreviewVersion = -1;
        revokeActiveBlob();
      }
      if (!presentationHud && slidesModal && !slidesModal.hidden) {
        closeModal(slidesModal);
      }
      presenterBar.hidden = !(presentationHud && isPresenting);
      slidesOpenBtn.hidden = !(presentationHud && isPresenting);
      updatePreviewVisibility();
    },
    isHudEnabled: () => presentationHud,
    isPointerMode: () => pointerMode,
    isPresenting: () => isPresenting,
    hasEventSource: () => Boolean(eventSource && eventSource.readyState !== 2),
    fetchState,
    connectEvents,
    disconnectEvents,
    handleBinaryPreview,
    openSlidesModal: () => openSlidesModal(slidesOpenBtn),
    hideAll() {
      isPresenting = false;
      presenterBar.hidden = true;
      slidesOpenBtn.hidden = true;
      previewToggleBtn.hidden = true;
      if (presenterStage) {
        presenterStage.hidden = true;
        presenterStage.classList.remove("is-tablet-stage", "no-current-preview");
      }
      previewCard.hidden = true;
      if (nextPreviewCard) {
        nextPreviewCard.hidden = true;
      }
      if (stageNotesCard) {
        stageNotesCard.hidden = true;
      }
      clearNextPreviewImg();
      revokeActiveBlob();
    },
  };
}
