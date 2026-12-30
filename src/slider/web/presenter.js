// Presentation HUD coordinator: SSE event stream, state sync, and presenter sub-controllers

import { createPresenterDrawerController } from "./presenter_drawer.js";
import { createPresenterStageController } from "./presenter_stage.js";

export function formatSlideDiffToast(diff) {
  if (!diff || typeof diff !== "object") {
    return "";
  }
  const changed = Array.isArray(diff.changed_slides) ? diff.changed_slides : [];
  const added = Array.isArray(diff.added_slides) ? diff.added_slides : [];
  const removed = Number(diff.removed_count) || 0;
  const parts = [];
  if (changed.length > 0) {
    const sample = changed.slice(0, 5).map((n) => `#${n}`).join(", ");
    parts.push(`Updated ${changed.length === 1 ? "slide" : "slides"} ${sample}${changed.length > 5 ? "…" : ""}`);
  }
  if (added.length > 0) {
    const sample = added.slice(0, 4).map((n) => `#${n}`).join(", ");
    parts.push(`Added ${sample}${added.length > 4 ? "…" : ""}`);
  }
  if (removed > 0) {
    parts.push(`Removed ${removed}`);
  }
  if (parts.length === 0) {
    return "Deck reloaded · No slide changes";
  }
  return `Deck reloaded · ${parts.join(" · ")}`;
}

export function createPresenterController({
  basePath,
  isAdminRoute = () => false,
  isUiSuppressed = () => false,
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
  onProtocolVersion,
  onAnnotationUpdate,
  onPresenterStateChange,
  onRehearsalUpdate,
  onQaUpdate,
  onReactionsUpdate,
  onMediaAudioUpdate,
  onTokenRotated,
  onServerStatus,
  onRequestKeyframe,
  onSseError,
}) {
  const checkAdminRoute =
    typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);
  const checkUiSuppressed =
    typeof isUiSuppressed === "function" ? isUiSuppressed : () => Boolean(isUiSuppressed);
  const presenterBar = document.getElementById("presenter-bar");
  const deckInfoBtn = document.getElementById("deck-info-btn");
  const deckInfoModal = document.getElementById("deck-info-modal");
  const deckInfoBody = document.getElementById("deck-info-body");
  const windowTitleEl = document.getElementById("window-title");
  const windowAppEl = document.getElementById("window-app");
  const slideCounterEl = document.getElementById("slide-counter");
  const slidesOpenBtn = document.getElementById("slides-open-btn");
  const slideDiffBadge = document.getElementById("slide-diff-badge");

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
  let latestState = null;
  let fetchStateSeq = 0;
  let lastAppliedStateVersion = -1;
  let fetchStateInFlight = false;
  let fetchStatePending = false;
  let lastDiffReloadedAt = 0;

  function syncSlideDiffUi(state) {
    const diff = state && state.slide_diff ? state.slide_diff : null;
    if (diff && diff.reloaded_at && diff.reloaded_at !== lastDiffReloadedAt) {
      lastDiffReloadedAt = diff.reloaded_at;
      const msg = formatSlideDiffToast(diff);
      if (msg) {
        showToast(msg);
      }
    }
    if (slideDiffBadge) {
      const cur = (state && state.current_slide) || 1;
      const changed = diff && Array.isArray(diff.changed_slides) ? diff.changed_slides : [];
      const added = diff && Array.isArray(diff.added_slides) ? diff.added_slides : [];
      const isAdded = added.includes(cur);
      const isChanged = changed.includes(cur);
      const show = Boolean(isPresenting && (isAdded || isChanged));
      slideDiffBadge.hidden = !show;
      if (show) {
        slideDiffBadge.textContent = isAdded ? "New slide" : "Updated";
        slideDiffBadge.classList.toggle("is-added", isAdded);
      }
    }
  }

  const stage = createPresenterStageController({
    basePath,
    onRequestKeyframe,
    getFlags: () => ({
      presentationHud,
      pointerMode,
      isPresenting,
      isBlacked,
      previewEnabled,
      latestState,
    }),
  });

  async function jumpToSlide(targetSlide, jumpMode) {
    const slideNum = Number.parseInt(targetSlide, 10);
    if (!Number.isFinite(slideNum) || slideNum < 1) {
      showToast("Enter a valid slide number");
      return false;
    }
    haptic();
    const data = await postJson("/api/jump", {
      slide: slideNum,
      jump_mode: jumpMode || drawer.getJumpMode(),
    });
    if (data) {
      renderPresenterState(data);
      return true;
    }
    return false;
  }

  async function updateSlideSettings(payload) {
    const data = await postJson("/api/state", payload);
    if (data) {
      renderPresenterState(data);
    }
  }

  const drawer = createPresenterDrawerController({
    basePath,
    openModal,
    closeModal,
    haptic,
    onJumpToSlide: jumpToSlide,
    onUpdateSlideSettings: updateSlideSettings,
    onOpened: () => fetchState(),
  });

  function renderPresenterState(state) {
    if (!state || checkAdminRoute()) {
      return;
    }
    const incomingSeq =
      typeof state.seq === "number"
        ? state.seq
        : typeof state.state_version === "number"
          ? state.state_version
          : null;
    if (
      incomingSeq !== null &&
      incomingSeq < lastAppliedStateVersion &&
      (!state.mode || !currentMode || state.mode === currentMode)
    ) {
      return;
    }
    if (incomingSeq !== null) {
      lastAppliedStateVersion = incomingSeq;
    }
    const prevState = latestState;
    if (
      !Array.isArray(state.slides) &&
      prevState &&
      Array.isArray(prevState.slides) &&
      (state.deck_id === undefined || state.deck_id === prevState.deck_id)
    ) {
      latestState = { ...prevState, ...state, slides: prevState.slides };
    } else {
      latestState = state;
    }
    state = latestState;
    if (state.mode && currentMode && state.mode !== currentMode) {
      if (onConfigChanged) {
        onConfigChanged(state.mode);
      }
      return;
    }
    if (onMutedChange && state.client_muted !== undefined) {
      onMutedChange(
        Boolean(state.client_muted),
        state.client_role || "",
        Number(state.client_mute_remaining_s) || 0
      );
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
    if (checkUiSuppressed()) {
      presenterBar.hidden = true;
      slidesOpenBtn.hidden = true;
      stage.hideAll();
      if (onPresenterStateChange) {
        onPresenterStateChange(state);
      }
      return;
    }

    if (!presentationHud) {
      syncSlideDiffUi(null);
      if (pointerMode) {
        stage.updatePreviewVisibility();
        stage.syncPreviewForState(state);
      }
      if (onPresenterStateChange) {
        onPresenterStateChange(state);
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
    syncSlideDiffUi(state);

    const win = state.window || {};
    stage.renderWindowIcon(win.icon_key || "window");
    windowTitleEl.textContent = win.title || state.deck_name || "No active window";
    windowAppEl.textContent = win.app_id || (state.deck_name ? `Deck: ${state.deck_name}` : "Ready");

    const cur = state.current_slide || 1;
    const tot = state.total_slides;
    const phase = state.presentation_phase || (isPresenting ? "presenting" : "idle");
    const phaseSuffix = phase === "deck_open" ? " (Deck Open)" : "";
    slideCounterEl.textContent = isPresenting
      ? tot
        ? `Slide ${cur} / ${tot}${phaseSuffix}`
        : `Slide ${cur}${phaseSuffix}`
      : "No presentation";

    if (!isPresenting) {
      drawer.closeIfOpen();
    }

    drawer.resetDeckIfChanged(state.deck_id, state.deck_name);
    if (isPresenting) {
      drawer.syncSlideControls(state);
    }

    stage.updatePreviewVisibility();
    stage.syncPreviewForState(state);
    drawer.syncNotesUi(state);
    if (onPresenterStateChange) {
      onPresenterStateChange(state);
    }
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

  function mergeCompactStateUpdate(data) {
    if (!latestState) {
      return;
    }
    latestState.is_presenting = true;
    for (const key of [
      "deck_id",
      "deck_name",
      "preview_source",
      "thumbs_ready",
      "thumbs_loading",
      "current_slide",
      "total_slides",
      "preview_version",
      "current_notes",
      "in_slideshow",
      "presentation_phase",
      "annotation_slide_key",
      "is_animating",
      "slide_diff",
    ]) {
      if (data[key] !== undefined) {
        latestState[key] = data[key];
      }
    }
    if (data.annotation_slide_key === undefined && latestState.current_slide !== undefined) {
      latestState.annotation_slide_key = `${latestState.deck_id || 0}:${latestState.current_slide || 1}`;
    }
    // Never replay stale initial rehearsal/qa snapshots on compact slide-change state events
    if (data.rehearsal === undefined) {
      delete latestState.rehearsal;
    } else {
      latestState.rehearsal = data.rehearsal;
    }
    if (data.qa_summary === undefined) {
      delete latestState.qa_summary;
    } else {
      latestState.qa_summary = data.qa_summary;
    }
  }

  function handleStateEventPayload(data) {
    if (data && typeof data.protocol_version === "number" && onProtocolVersion) {
      onProtocolVersion(data.protocol_version);
    }
    if (checkAdminRoute()) {
      if (onAdminStateChanged) {
        onAdminStateChanged();
      }
      return;
    }
    if (data && data.mode && currentMode && data.mode !== currentMode) {
      if (onConfigChanged) {
        onConfigChanged(data.mode);
      }
      return;
    }
    const eventSeq =
      data && typeof data.seq === "number"
        ? data.seq
        : data && typeof data.state_version === "number"
          ? data.state_version
          : data && typeof data.version === "number"
            ? data.version
            : null;
    if (eventSeq !== null && eventSeq < lastAppliedStateVersion) {
      return;
    }
    if (eventSeq !== null && eventSeq > lastAppliedStateVersion) {
      lastAppliedStateVersion = eventSeq;
    }
    if (data.window && Array.isArray(data.slides)) {
      renderPresenterState(data);
      return;
    }
    if (onTransferChange && data.pending_transfer !== undefined) {
      onTransferChange(data.pending_transfer);
    }
    if (!pointerMode && presentationHud && data.is_blacked !== undefined) {
      isBlacked = Boolean(data.is_blacked);
      if (onBlackChange) {
        onBlackChange(isBlacked);
      }
    }
    if (checkUiSuppressed()) {
      mergeCompactStateUpdate(data);
      if (onPresenterStateChange) {
        onPresenterStateChange(latestState || data);
      }
      fetchState();
      return;
    }
    const prevDeckId = latestState ? latestState.deck_id : null;
    const prevThumbsReady = Boolean(latestState && latestState.thumbs_ready);
    const wasPresenting = isPresenting;
    let needsFullFetch = !latestState || !Array.isArray(latestState.slides);
    if (!pointerMode && presentationHud && data.is_presenting === false) {
      isPresenting = false;
      isBlacked = false;
      if (latestState) {
        latestState.is_presenting = false;
        latestState.presentation_phase = "idle";
      }
      if (onBlackChange) {
        onBlackChange(false);
      }
      if (wasPresenting && onPresentingChange) {
        onPresentingChange(false);
      }
      drawer.closeIfOpen();
      presenterBar.hidden = true;
      slidesOpenBtn.hidden = true;
      drawer.syncNotesUi(data);
      stage.updatePreviewVisibility();
      if (onPresenterStateChange) {
        onPresenterStateChange(latestState || data);
      }
      if (wasPresenting) {
        needsFullFetch = true;
      }
    } else if (!pointerMode && presentationHud && data.is_presenting === true) {
      isPresenting = true;
      if (!wasPresenting && onPresentingChange) {
        onPresentingChange(true);
      }
      presenterBar.hidden = false;
      slidesOpenBtn.hidden = false;
      mergeCompactStateUpdate(data);
      const curState = latestState || data;
      const cur = curState.current_slide || 1;
      const tot = curState.total_slides;
      const phase = curState.presentation_phase || "presenting";
      const phaseSuffix = phase === "deck_open" ? " (Deck Open)" : "";
      if (slideCounterEl) {
        slideCounterEl.textContent = tot
          ? `Slide ${cur} / ${tot}${phaseSuffix}`
          : `Slide ${cur}${phaseSuffix}`;
      }
      syncSlideDiffUi(curState);
      drawer.syncNotesUi(curState);
      drawer.resetDeckIfChanged(curState.deck_id, curState.deck_name);
      drawer.syncSlideControls(curState);
      // updatePreviewVisibility() already syncs both the tablet stage and current preview once.
      stage.updatePreviewVisibility();
      if (onPresenterStateChange) {
        onPresenterStateChange(curState);
      }
      if (
        !wasPresenting ||
        (data.deck_id !== undefined && data.deck_id !== prevDeckId) ||
        (Boolean(data.thumbs_ready) && !prevThumbsReady) ||
        Boolean(data.slide_diff && data.slide_diff.reloaded_at !== lastDiffReloadedAt)
      ) {
        needsFullFetch = true;
      }
    } else if (pointerMode) {
      needsFullFetch = !latestState;
    }
    if (presentationHud || pointerMode) {
      if (needsFullFetch) {
        fetchState();
      }
    } else if (onAdminStateChanged && !currentMode) {
      onAdminStateChanged();
    } else {
      fetchState();
      if (onAdminStateChanged) {
        onAdminStateChanged();
      }
    }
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
        lastAppliedStateVersion = -1;
        stage.resetPreviewVersion();
        setStatus("connected");
      };
      es.addEventListener("config", (evt) => {
        try {
          if (checkAdminRoute()) {
            if (onAdminStateChanged) {
              onAdminStateChanged();
            }
            return;
          }
          const data = JSON.parse(evt.data);
          if (data && onConfigChanged) {
            if (
              (data.mode && data.mode !== currentMode) ||
              data.client_paint_enabled !== undefined ||
              data.lock_ip !== undefined ||
              data.auto_title_mode !== undefined ||
              data.title !== undefined
            ) {
              onConfigChanged(data);
            }
          }
        } catch (_) {}
      });
      es.addEventListener("state", (evt) => {
        try {
          handleStateEventPayload(JSON.parse(evt.data));
          setStatus("connected");
        } catch (_) {}
      });
      es.addEventListener("preview", (evt) => {
        try {
          if (checkAdminRoute() || !stage.canShowPreview()) {
            return;
          }
          const data = JSON.parse(evt.data);
          if (!pointerMode && latestState && latestState.preview_source === "deck" && latestState.thumbs_ready) {
            return;
          }
          stage.loadPreviewFrame(data.preview_version);
        } catch (_) {}
      });
      es.addEventListener("annotation", (evt) => {
        try {
          if (checkAdminRoute()) {
            return;
          }
          const data = JSON.parse(evt.data);
          if (onAnnotationUpdate) {
            onAnnotationUpdate(data);
          }
        } catch (_) {}
      });
      es.addEventListener("rehearsal", (evt) => {
        try {
          if (checkAdminRoute()) {
            if (onAdminStateChanged) {
              onAdminStateChanged();
            }
            return;
          }
          const data = JSON.parse(evt.data);
          if (latestState) {
            latestState.rehearsal = data;
          }
          if (onRehearsalUpdate) {
            onRehearsalUpdate(data);
          }
        } catch (_) {}
      });
      es.addEventListener("qa", (evt) => {
        try {
          if (checkAdminRoute()) {
            if (onAdminStateChanged) {
              onAdminStateChanged();
            }
            return;
          }
          const data = JSON.parse(evt.data);
          if (onQaUpdate) {
            onQaUpdate(data);
          }
        } catch (_) {}
      });
      es.addEventListener("reactions", (evt) => {
        try {
          if (checkAdminRoute()) {
            return;
          }
          const data = JSON.parse(evt.data);
          if (onReactionsUpdate) {
            onReactionsUpdate(data);
          }
        } catch (_) {}
      });
      es.addEventListener("media_audio", (evt) => {
        try {
          if (checkAdminRoute()) {
            return;
          }
          const data = JSON.parse(evt.data);
          if (onMediaAudioUpdate) {
            onMediaAudioUpdate(data);
          }
        } catch (_) {}
      });
      es.addEventListener("token_rotated", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (onTokenRotated && data && data.new_base_path) {
            onTokenRotated(data);
          }
        } catch (_) {}
      });
      es.addEventListener("server_status", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (onServerStatus && data && data.status) {
            onServerStatus(data);
          }
        } catch (_) {}
      });
      es.onerror = () => {
        if (typeof onSseError === "function") {
          onSseError();
        } else {
          setStatus("error");
        }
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
              if (checkAdminRoute()) {
                if (onAdminStateChanged) {
                  onAdminStateChanged();
                }
              } else {
                fetchState();
              }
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

  function openSlidesModal(triggerEl, pane = null) {
    if (!presentationHud || !isPresenting) {
      return;
    }
    drawer.open(triggerEl || slidesOpenBtn, latestState, pane);
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return "—";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function renderDeckInfoModal(state) {
    if (!deckInfoBody) return;
    const info = state && state.deck_info ? state.deck_info : null;
    const win = (state && state.window) || {};
    const meta = (info && info.metadata) || {};
    const phase = (state && state.presentation_phase) || "idle";
    const phaseLabel =
      phase === "presenting"
        ? "Fullscreen Slideshow"
        : phase === "deck_open"
          ? "Deck Open (Editor)"
          : "Active Window";
    const rows = [
      ["File / Window", (info && info.file_name) || (state && state.deck_name) || win.title || "—"],
      ["Application", meta.application || win.app_id || win.icon_key || "—"],
      ["Status", phaseLabel],
      [
        "Slides",
        info
          ? `${state.current_slide || 1} / ${info.total_slides} (${info.notes_count || 0} with speaker notes)`
          : state && state.total_slides
            ? `${state.current_slide || 1} / ${state.total_slides}`
            : `Slide ${(state && state.current_slide) || 1}`,
      ],
    ];
    if (info) {
      rows.push(["Format", info.format || "—"]);
      rows.push(["File Size", formatBytes(info.size_bytes)]);
      if (meta.title) rows.push(["Document Title", meta.title]);
      if (meta.author) rows.push(["Author", meta.author]);
      if (meta.subject) rows.push(["Subject", meta.subject]);
      if (meta.page_size) rows.push(["Page Size", meta.page_size]);
      if (meta.modified || info.modified_ts) {
        const modText =
          meta.modified ||
          (info.modified_ts ? new Date(info.modified_ts * 1000).toLocaleString() : "");
        if (modText) rows.push(["Modified", modText]);
      }
      rows.push([
        "Thumbnails",
        info.thumbs_ready ? "Rendered & ready" : info.thumbs_loading ? "Rendering…" : "Unavailable",
      ]);
    } else if (win.title) {
      rows.push(["Window Title", win.title]);
      rows.push(["Note", "No local .pptx/.odp/.pdf file matched — showing live window metadata."]);
    }

    const frag = document.createDocumentFragment();
    rows.forEach(([k, v]) => {
      const row = document.createElement("div");
      row.className = "deck-info-row";
      const kEl = document.createElement("div");
      kEl.className = "deck-info-k";
      kEl.textContent = k;
      const vEl = document.createElement("div");
      vEl.className = "deck-info-v";
      vEl.textContent = String(v);
      row.append(kEl, vEl);
      frag.appendChild(row);
    });
    deckInfoBody.replaceChildren(frag);
  }

  if (deckInfoBtn && deckInfoModal) {
    deckInfoBtn.addEventListener("click", () => {
      haptic();
      renderDeckInfoModal(latestState);
      openModal(deckInfoModal, deckInfoBtn);
    });
  }

  slidesOpenBtn.addEventListener("click", () => openSlidesModal(slidesOpenBtn));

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
        stage.resetForModeSwitch();
      }
      if (!presentationHud) {
        drawer.closeIfOpen();
      }
      presenterBar.hidden = !(presentationHud && isPresenting);
      slidesOpenBtn.hidden = !(presentationHud && isPresenting);
      stage.updatePreviewVisibility();
    },
    isHudEnabled: () => presentationHud,
    isPointerMode: () => pointerMode,
    isPresenting: () => isPresenting,
    hasEventSource: () => Boolean(eventSource && eventSource.readyState !== 2),
    fetchState,
    connectEvents,
    disconnectEvents,
    handleBinaryPreview: stage.handleBinaryPreview,
    setInspectZoomScale: stage.setInspectZoomScale,
    getPreviewTier: stage.getCurrentTier,
    updateDebugNetworkStats: stage.updateDebugNetworkStats,
    openSlidesModal: () => openSlidesModal(slidesOpenBtn),
    getLatestState: () => latestState,
    hideAll() {
      currentMode = "";
      presentationHud = false;
      pointerMode = false;
      previewEnabled = false;
      isPresenting = false;
      isBlacked = false;
      lastAppliedStateVersion = -1;
      presenterBar.hidden = true;
      slidesOpenBtn.hidden = true;
      drawer.closeIfOpen();
      stage.hideAll();
    },
  };
}
