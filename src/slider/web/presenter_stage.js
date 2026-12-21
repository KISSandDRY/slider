// Live preview image/binary WS decoder, window app icon, and automatic tablet 3-pane stage

const ICON_SPECS = {
  powerpoint: { color: "#c2391b", label: "P" },
  impress: { color: "#c2410c", label: "I" },
  onlyoffice: { color: "#c2410c", label: "O" },
  keynote: { color: "#0369a1", label: "K" },
  slides: { color: "#eab308", label: "S", text: "#111827" },
  pdf: { color: "#dc2626", label: "PDF" },
  browser: { color: "#1d4ed8", label: "W" },
  terminal: { color: "#15803d", label: ">_" },
  editor: { color: "#6d28d9", label: "{}" },
  window: { color: "#475569", label: "□" },
};

export function decodeBinaryPreviewPacket(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength <= 9) {
    return null;
  }
  const bytes = new Uint8Array(buffer);
  if (bytes[0] !== 0x50 || bytes[1] !== 0x53 || bytes[2] !== 0x46 || bytes[3] !== 0x31) {
    return null;
  }
  const mimeCode = bytes[4];
  const mime = mimeCode === 1 ? "image/jpeg" : mimeCode === 2 ? "image/bmp" : "";
  if (!mime) {
    return null;
  }
  const view = new DataView(buffer);
  const version = view.getUint32(5, false);
  return { mime, version, payload: bytes.subarray(9) };
}

export function createPresenterStageController({ basePath, getFlags }) {
  const windowIconEl = document.getElementById("window-icon");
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

  let previewImg = null;
  let previewVisible = true;
  let lastPreviewVersion = -1;
  let lastPreviewKey = "";
  let activeBlobUrl = null;
  let lastNextThumbKey = "";
  let lastIconKey = "";
  let previewLoadSeq = 0;
  let nextThumbLoadSeq = 0;

  const tabletStageMq =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(min-width: 768px) and (min-height: 520px)")
      : null;

  function canShowPreview() {
    const f = getFlags();
    return Boolean(f.previewEnabled && (f.pointerMode || (f.presentationHud && f.isPresenting)));
  }

  function wantsTabletStage() {
    const f = getFlags();
    return Boolean(
      tabletStageMq && tabletStageMq.matches && f.presentationHud && !f.pointerMode && f.isPresenting
    );
  }

  function revokeActiveBlob() {
    if (activeBlobUrl) {
      URL.revokeObjectURL(activeBlobUrl);
      activeBlobUrl = null;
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
      nextSlideTitle.textContent = nextMeta && nextMeta.title ? nextMeta.title : `Slide ${nextNum}`;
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
      const reqToken = ++nextThumbLoadSeq;
      const url = `${basePath}/api/slides/${nextNum}/thumb?d=${encodeURIComponent(state.deck_id)}`;
      const preloader = typeof Image === "function" ? new Image() : null;
      if (preloader) {
        preloader.decoding = "async";
        preloader.onload = () => {
          if (reqToken !== nextThumbLoadSeq || !nextPreviewImg) {
            return;
          }
          if (nextPreviewEmpty) {
            nextPreviewEmpty.hidden = true;
          }
          nextPreviewImg.hidden = false;
          nextPreviewImg.src = url;
        };
        preloader.onerror = () => {
          if (reqToken !== nextThumbLoadSeq || !nextPreviewImg) {
            return;
          }
          clearNextPreviewImg("Thumbnail unavailable");
        };
        preloader.src = url;
      } else {
        if (nextPreviewEmpty) {
          nextPreviewEmpty.hidden = true;
        }
        nextPreviewImg.hidden = false;
        nextPreviewImg.src = url;
      }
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
    text.setAttribute("fill", spec.text || "#ffffff");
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
    const f = getFlags();
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (f.isBlacked && !f.pointerMode && f.presentationHud) {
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
        img.hidden = false;
        previewEmpty.hidden = true;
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
    const qs = force ? `force=1&t=${Date.now()}` : `v=${lastPreviewVersion}`;
    const targetUrl = `${basePath}/api/preview?${qs}`;
    const img = ensurePreviewImg();
    const alreadyLoaded = previewCard.classList.contains("is-loaded");
    const reqToken = ++previewLoadSeq;

    // Double-buffer in Remote mode (and when a frame is already visible) to eliminate dark flash/spinner flicker.
    if (alreadyLoaded && !force && typeof Image === "function") {
      const preloader = new Image();
      preloader.decoding = "async";
      preloader.onload = () => {
        if (reqToken !== previewLoadSeq) {
          return;
        }
        revokeActiveBlob();
        img.src = targetUrl;
        img.hidden = false;
        previewEmpty.hidden = true;
        previewCard.classList.remove("is-loading");
        previewCard.classList.add("is-loaded");
        if (previewSpinner) {
          previewSpinner.hidden = true;
        }
      };
      preloader.src = targetUrl;
      return;
    }

    if (!f.pointerMode || !alreadyLoaded) {
      previewCard.classList.add("is-loading");
      if (previewSpinner) {
        previewSpinner.hidden = false;
      }
    }
    revokeActiveBlob();
    img.src = targetUrl;
    if (img.complete && img.naturalWidth > 0) {
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
    }
  }

  function syncPreviewForState(state, { force = false } = {}) {
    const f = getFlags();
    if (!canShowPreview() || !previewVisible) {
      return;
    }
    if (!state) {
      loadPreviewFrame(undefined, { force: force || lastPreviewVersion < 0 });
      return;
    }
    if (
      !force &&
      !f.pointerMode &&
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
    const f = getFlags();
    const allowed = canShowPreview();
    const show = allowed && previewVisible;
    previewToggleBtn.hidden = !allowed;
    previewCard.hidden = !show;
    previewToggleBtn.classList.toggle("active", show);
    previewToggleBtn.setAttribute("aria-pressed", String(show));
    const showBlack = Boolean(show && f.isBlacked && f.presentationHud && !f.pointerMode);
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
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
      syncTabletStage(f.latestState);
      return;
    }
    syncTabletStage(f.latestState);
    if (!showBlack) {
      syncPreviewForState(f.latestState, { force: !f.latestState && lastPreviewVersion < 0 });
    }
  }

  function handleBinaryPreview(buffer) {
    const f = getFlags();
    if (!canShowPreview() || !previewVisible || (f.isBlacked && !f.pointerMode && f.presentationHud)) {
      return;
    }
    const decoded = decodeBinaryPreviewPacket(buffer);
    if (!decoded || decoded.version < lastPreviewVersion) {
      return;
    }
    lastPreviewVersion = decoded.version;
    lastPreviewKey = `live:${decoded.version}`;
    const reqToken = ++previewLoadSeq;
    const blobUrl = URL.createObjectURL(new Blob([decoded.payload], { type: decoded.mime }));
    const img = ensurePreviewImg();
    const swapIn = () => {
      if (reqToken !== previewLoadSeq) {
        URL.revokeObjectURL(blobUrl);
        return;
      }
      const prevUrl = activeBlobUrl;
      activeBlobUrl = blobUrl;
      img.src = blobUrl;
      img.hidden = false;
      previewEmpty.hidden = true;
      previewCard.classList.remove("is-loading");
      previewCard.classList.add("is-loaded");
      if (previewSpinner) {
        previewSpinner.hidden = true;
      }
      if (prevUrl && prevUrl !== blobUrl) {
        URL.revokeObjectURL(prevUrl);
      }
    };
    if (typeof Image === "function" && previewCard.classList.contains("is-loaded")) {
      const preloader = new Image();
      preloader.decoding = "async";
      preloader.onload = swapIn;
      preloader.onerror = () => URL.revokeObjectURL(blobUrl);
      preloader.src = blobUrl;
    } else {
      swapIn();
    }
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });
  previewRefreshBtn.addEventListener("click", () => {
    loadPreviewFrame(undefined, { force: true });
  });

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
      syncTabletStage(getFlags().latestState);
    };
    if (typeof tabletStageMq.addEventListener === "function") {
      tabletStageMq.addEventListener("change", onTabletMqChange);
    } else if (typeof tabletStageMq.addListener === "function") {
      tabletStageMq.addListener(onTabletMqChange);
    }
  }

  return {
    canShowPreview,
    renderWindowIcon,
    loadPreviewFrame,
    syncPreviewForState,
    updatePreviewVisibility,
    syncTabletStage,
    handleBinaryPreview,
    resetForModeSwitch() {
      lastPreviewKey = "";
      lastPreviewVersion = -1;
      revokeActiveBlob();
    },
    resetPreviewVersion() {
      lastPreviewVersion = -1;
      lastPreviewKey = "";
    },
    hideAll() {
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
