/**
 * Media Mode enhancements (sink-aware volume slider, >60% hearing safety guard,
 * opt-in live audio spectrogram visualizer) & Navigation Mode virtual joystick.
 */

import { t } from "./i18n.js";

export const SAFE_VOLUME_LIMIT = 60;
const SVG_NS = "http://www.w3.org/2000/svg";

export function shouldWarnHighVolume(nextVol, prevVol, unlocked) {
  const next = Number(nextVol);
  const prev = Number(prevVol);
  if (!Number.isFinite(next) || unlocked) {
    return false;
  }
  return next > SAFE_VOLUME_LIMIT && (!Number.isFinite(prev) || prev <= SAFE_VOLUME_LIMIT || next > prev);
}

export function sinkTypeLabel(sinkType) {
  const key = String(sinkType || "speakers").toLowerCase();
  if (key === "headphones") return t("sink_headphones", "Headphones");
  if (key === "headset") return t("sink_headset", "Headset");
  if (key === "bluetooth") return t("sink_bluetooth", "Bluetooth Audio");
  if (key === "hdmi") return t("sink_hdmi", "HDMI / TV");
  if (key === "usb") return t("sink_usb", "USB Audio");
  return t("sink_speakers", "Speakers");
}

function makeSvgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

export function createSinkIconSvg(sinkType, muted = false) {
  const svg = makeSvgEl("svg", {
    class: "ui-svg-icon media-sink-svg",
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  });
  const key = String(sinkType || "speakers").toLowerCase();
  if (muted) {
    svg.appendChild(makeSvgEl("polygon", { points: "11 5 6 9 2 9 2 15 6 15 11 19 11 5" }));
    svg.appendChild(makeSvgEl("line", { x1: "23", y1: "9", x2: "17", y2: "15" }));
    svg.appendChild(makeSvgEl("line", { x1: "17", y1: "9", x2: "23", y2: "15" }));
    return svg;
  }
  if (key === "headphones" || key === "headset") {
    svg.appendChild(makeSvgEl("path", { d: "M3 18v-6a9 9 0 0 1 18 0v6" }));
    svg.appendChild(
      makeSvgEl("path", {
        d: "M21 19a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3zM3 19a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2v-3a2 2 0 0 0-2-2H3z",
      })
    );
    if (key === "headset") {
      svg.appendChild(makeSvgEl("path", { d: "M19 21v1a2 2 0 0 1-2 2h-4" }));
    }
    return svg;
  }
  if (key === "bluetooth") {
    svg.appendChild(makeSvgEl("polyline", { points: "6.5 6.5 17.5 17.5 12 23 12 1 17.5 6.5 6.5 17.5" }));
    return svg;
  }
  if (key === "hdmi") {
    svg.appendChild(makeSvgEl("rect", { x: "2", y: "4", width: "20", height: "14", rx: "2" }));
    svg.appendChild(makeSvgEl("line", { x1: "8", y1: "21", x2: "16", y2: "21" }));
    svg.appendChild(makeSvgEl("line", { x1: "12", y1: "18", x2: "12", y2: "21" }));
    return svg;
  }
  if (key === "usb") {
    svg.appendChild(makeSvgEl("circle", { cx: "12", cy: "18", r: "2" }));
    svg.appendChild(makeSvgEl("line", { x1: "12", y1: "16", x2: "12", y2: "4" }));
    svg.appendChild(makeSvgEl("polyline", { points: "9 7 12 4 15 7" }));
    svg.appendChild(makeSvgEl("path", { d: "M12 13l5-3V8" }));
    svg.appendChild(makeSvgEl("path", { d: "M12 11l-5-2V7" }));
    return svg;
  }
  // Default speakers icon
  svg.appendChild(makeSvgEl("polygon", { points: "11 5 6 9 2 9 2 15 6 15 11 19 11 5" }));
  svg.appendChild(makeSvgEl("path", { d: "M15.54 8.46a5 5 0 0 1 0 7.07" }));
  svg.appendChild(makeSvgEl("path", { d: "M19.07 4.93a10 10 0 0 1 0 14.14" }));
  return svg;
}

export function computeJoystickVector(dx, dy, maxRadius, deadZone = 0.22) {
  const radius = Math.max(16, Number(maxRadius) || 64);
  const dist = Math.hypot(dx, dy);
  const clampedDist = Math.min(dist, radius);
  const scale = dist > 0.0001 ? clampedDist / dist : 0;
  const clampedX = dx * scale;
  const clampedY = dy * scale;
  const magnitude = Math.min(1, clampedDist / radius);
  if (magnitude < deadZone) {
    return { direction: null, magnitude, clampedX, clampedY, repeatMs: 320 };
  }
  let direction;
  if (Math.abs(dx) >= Math.abs(dy)) {
    direction = dx >= 0 ? "right" : "left";
  } else {
    direction = dy >= 0 ? "down" : "up";
  }
  const tNorm = Math.max(0, Math.min(1, (magnitude - deadZone) / (1 - deadZone)));
  const repeatMs = Math.round(310 - tNorm * 220);
  return { direction, magnitude, clampedX, clampedY, repeatMs };
}

export function createMediaDeckView({
  basePath,
  actions,
  makeButton,
  useSlider,
  compactBar = false,
  stageUiCtrl,
  openConfirm,
  showToast,
  haptic,
}) {
  const root = document.createElement("div");
  root.className = compactBar ? "media-deck-view is-compact-bar" : "media-deck-view";

  let audioStatus = {
    supported: true,
    volume: 50,
    muted: false,
    sink_type: "speakers",
    sink_name: "",
    stream_enabled: Boolean(stageUiCtrl && stageUiCtrl.isRemoteAudioAllowed && stageUiCtrl.isRemoteAudioAllowed()),
    stream_available: Boolean(stageUiCtrl && stageUiCtrl.isRemoteAudioAllowed && stageUiCtrl.isRemoteAudioAllowed()),
  };
  let highVolUnlocked = false;
  let lastSinkSignature = "";
  let lastRenderedIconSig = "";
  let mutePopTimer = null;
  let draggingSlider = false;
  let pendingConfirm = false;
  let sendTimer = null;
  let pendingVolPayload = null;
  let rafId = null;
  let destroyed = false;

  // 1. Live Audio Spectrogram Card (ONLY visible when Host Audio Stream is enabled)
  const specCard = document.createElement("div");
  specCard.className = "media-spectrogram-card";
  specCard.hidden = true;

  const specHdr = document.createElement("div");
  specHdr.className = "media-spectrogram-header";
  const specTitle = document.createElement("span");
  specTitle.className = "media-spectrogram-title";
  specTitle.textContent = t("live_audio_spectrum", "Live Audio");
  const specListenBtn = document.createElement("button");
  specListenBtn.type = "button";
  specListenBtn.className = "mini-btn media-listen-btn";
  specListenBtn.textContent = t("audio_listen_on", "Audio: On");
  specListenBtn.addEventListener("click", () => {
    if (stageUiCtrl && typeof stageUiCtrl.toggleRemoteAudio === "function") {
      haptic();
      stageUiCtrl.toggleRemoteAudio();
      syncSpectrogramVisibility();
    }
  });
  specHdr.appendChild(specTitle);
  specHdr.appendChild(specListenBtn);

  const specCanvas = document.createElement("canvas");
  specCanvas.className = "media-spectrogram-canvas";
  specCanvas.width = 280;
  specCanvas.height = 52;
  specCanvas.setAttribute("aria-hidden", "true");
  specCard.appendChild(specHdr);
  specCard.appendChild(specCanvas);
  root.appendChild(specCard);

  // 2. Main Play / Pause hero & Prev / Next buttons (or single compact bar in Remote mode)
  const large = actions.filter((a) => a.size === "large");
  const normal = actions.filter((a) => !a.size || a.size === "normal");
  const playAction = compactBar
    ? actions.find((a) => a.id === "play_pause") || large[0] || normal[0] || null
    : null;
  const volBtns = actions.filter(
    (a) => a.size === "compact" && (!compactBar || !playAction || a.id !== playAction.id)
  );

  let compactPlayBtn = null;
  if (compactBar) {
    if (playAction) {
      compactPlayBtn = makeButton({ ...playAction, size: "compact" });
      compactPlayBtn.classList.add("media-compact-play-btn");
    }
  } else {
    if (large.length > 0) {
      const largeWrap = document.createElement("div");
      largeWrap.className = "section-large";
      large.forEach((a) => largeWrap.appendChild(makeButton(a)));
      root.appendChild(largeWrap);
    }
    if (normal.length > 0) {
      const normalWrap = document.createElement("div");
      normalWrap.className = "section-grid section-normal";
      normal.forEach((a) => normalWrap.appendChild(makeButton(a)));
      root.appendChild(normalWrap);
    }
  }

  // 3. Volume area: Slider card (default) OR classic Vol-/Mute/Vol+ buttons
  const volArea = document.createElement("div");
  volArea.className = compactBar ? "media-volume-area is-compact-bar" : "media-volume-area";

  const sliderCard = document.createElement("div");
  sliderCard.className = compactBar ? "media-volume-card media-compact-bar" : "media-volume-card";

  const volHead = document.createElement("div");
  volHead.className = "media-volume-head";

  const sinkMuteBtn = document.createElement("button");
  sinkMuteBtn.type = "button";
  sinkMuteBtn.className = "media-sink-btn";
  sinkMuteBtn.title = t("toggle_mute", "Toggle mute");
  const sinkIconSlot = document.createElement("span");
  sinkIconSlot.className = "media-sink-icon";
  const sinkNameEl = document.createElement("span");
  sinkNameEl.className = "media-sink-name sr-only";
  sinkNameEl.textContent = sinkTypeLabel("speakers");
  sinkMuteBtn.appendChild(sinkIconSlot);
  sinkMuteBtn.appendChild(sinkNameEl);

  const volValEl = document.createElement("span");
  volValEl.className = "media-vol-badge";
  volValEl.textContent = "50%";

  const sliderWrap = document.createElement("div");
  sliderWrap.className = "media-slider-wrap";

  const rangeEl = document.createElement("input");
  rangeEl.type = "range";
  rangeEl.min = "0";
  rangeEl.max = "100";
  rangeEl.step = "1";
  rangeEl.value = "50";
  rangeEl.className = "media-volume-slider";
  rangeEl.setAttribute("aria-label", t("host_volume", "Host volume"));

  const safeMark = document.createElement("span");
  safeMark.className = "media-safe-mark";
  safeMark.title = t("safe_vol_hint", "60% hearing safety threshold");
  safeMark.setAttribute("aria-hidden", "true");

  sliderWrap.appendChild(safeMark);
  sliderWrap.appendChild(rangeEl);

  const buttonsWrap = document.createElement("div");
  buttonsWrap.className = compactBar
    ? "media-compact-buttons-bar"
    : "section-grid section-compact media-vol-buttons";

  let compactSliderSlot = null;
  if (compactBar) {
    if (compactPlayBtn) {
      sliderCard.appendChild(compactPlayBtn);
    }
    compactSliderSlot = document.createElement("div");
    compactSliderSlot.className = "media-compact-slider-slot";
    compactSliderSlot.appendChild(sinkMuteBtn);
    compactSliderSlot.appendChild(sliderWrap);
    compactSliderSlot.appendChild(volValEl);
    sliderCard.appendChild(compactSliderSlot);

    volBtns.forEach((a) => buttonsWrap.appendChild(makeButton(a)));
    sliderCard.appendChild(buttonsWrap);
    volArea.appendChild(sliderCard);
  } else {
    volHead.appendChild(sinkMuteBtn);
    volHead.appendChild(volValEl);
    sliderCard.appendChild(volHead);
    sliderCard.appendChild(sliderWrap);
    volBtns.forEach((a) => buttonsWrap.appendChild(makeButton(a)));
    volArea.appendChild(sliderCard);
    volArea.appendChild(buttonsWrap);
  }
  root.appendChild(volArea);

  function renderVolumeMode() {
    const showSlider = Boolean(useSlider && audioStatus.supported !== false);
    if (compactBar && compactSliderSlot) {
      sliderCard.hidden = false;
      compactSliderSlot.hidden = !showSlider;
      buttonsWrap.hidden = showSlider;
    } else {
      sliderCard.hidden = !showSlider;
      buttonsWrap.hidden = showSlider;
    }
  }

  function renderAudioUi() {
    const vol = Math.max(0, Math.min(100, Math.round(Number(audioStatus.volume) || 0)));
    const muted = Boolean(audioStatus.muted);
    const sinkType = audioStatus.sink_type || "speakers";
    const sinkSig = `${sinkType}|${audioStatus.sink_name || ""}`;
    if (lastSinkSignature && sinkSig !== lastSinkSignature) {
      // Re-arm ear safety check when output device switches (e.g. speakers -> headphones)
      highVolUnlocked = vol > SAFE_VOLUME_LIMIT;
    }
    lastSinkSignature = sinkSig;
    if (vol > SAFE_VOLUME_LIMIT) {
      highVolUnlocked = true;
    }

    const iconSig = `${sinkType}|${muted ? 1 : 0}`;
    if (iconSig !== lastRenderedIconSig) {
      lastRenderedIconSig = iconSig;
      sinkIconSlot.replaceChildren(createSinkIconSvg(sinkType, muted));
    }
    sinkMuteBtn.classList.toggle("is-muted", muted);
    sinkMuteBtn.setAttribute("aria-pressed", String(muted));
    const friendlySink = sinkTypeLabel(sinkType);
    const muteTooltip = muted
      ? `${friendlySink} (${t("muted_short", "Muted")}) — ${t("toggle_mute", "Toggle mute")}`
      : `${friendlySink} — ${t("toggle_mute", "Toggle mute")}`;
    sinkMuteBtn.title = muteTooltip;
    sinkMuteBtn.setAttribute("aria-label", muteTooltip);
    sinkNameEl.textContent = friendlySink;
    volValEl.textContent = muted ? t("muted_short", "Muted") : `${vol}%`;
    volValEl.classList.toggle("is-danger", !muted && vol > SAFE_VOLUME_LIMIT);
    volValEl.classList.toggle("is-muted", muted);

    if (!draggingSlider) {
      rangeEl.value = String(vol);
    }
    rangeEl.style.setProperty("--vol-pct", `${muted ? 0 : vol}%`);
    sliderCard.classList.toggle("is-high-vol", !muted && vol > SAFE_VOLUME_LIMIT);
    renderVolumeMode();
  }

  async function postAudioUpdate(payload) {
    try {
      const resp = await fetch(`${basePath}/api/media/audio`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.ok) {
        const data = await resp.json().catch(() => null);
        if (data && typeof data === "object") {
          applyStatus(data);
        }
      }
    } catch (_) {}
  }

  function scheduleVolumeSend(vol) {
    pendingVolPayload = { volume: vol, muted: false };
    if (sendTimer) {
      return;
    }
    sendTimer = setTimeout(() => {
      sendTimer = null;
      const body = pendingVolPayload;
      pendingVolPayload = null;
      if (body && !destroyed) {
        postAudioUpdate(body);
      }
    }, 75);
  }

  async function handleSliderInput(nextVal, { commit = false } = {}) {
    const prevVol = Number(audioStatus.volume) || 0;
    const clamped = Math.max(0, Math.min(100, Math.round(Number(nextVal) || 0)));

    if (shouldWarnHighVolume(clamped, prevVol, highVolUnlocked)) {
      rangeEl.value = String(SAFE_VOLUME_LIMIT);
      rangeEl.style.setProperty("--vol-pct", `${SAFE_VOLUME_LIMIT}%`);
      volValEl.textContent = `${SAFE_VOLUME_LIMIT}%`;
      if (!pendingConfirm) {
        pendingConfirm = true;
        cancelSliderDrag();
        const ok =
          typeof openConfirm === "function"
            ? await openConfirm({
                title: t("high_vol_title", "High Volume Warning (>60%)"),
                message: t(
                  "high_vol_desc",
                  "Listening above 60% can damage your hearing, especially on headphones. Unlock volume up to 100%?"
                ),
                confirmLabel: t("high_vol_confirm", "Unlock >60%"),
                danger: true,
              })
            : true;
        pendingConfirm = false;
        if (destroyed) return;
        if (ok) {
          highVolUnlocked = true;
          audioStatus = { ...audioStatus, volume: clamped, muted: false };
          renderAudioUi();
          postAudioUpdate({ volume: clamped, muted: false });
        } else {
          audioStatus = { ...audioStatus, volume: SAFE_VOLUME_LIMIT, muted: false };
          renderAudioUi();
          postAudioUpdate({ volume: SAFE_VOLUME_LIMIT, muted: false });
          if (typeof showToast === "function") {
            showToast(t("high_vol_capped", "Volume kept at safe 60% limit"));
          }
        }
      }
      return;
    }

    audioStatus = { ...audioStatus, volume: clamped, muted: false };
    volValEl.textContent = `${clamped}%`;
    volValEl.classList.toggle("is-danger", clamped > SAFE_VOLUME_LIMIT);
    volValEl.classList.remove("is-muted");
    rangeEl.style.setProperty("--vol-pct", `${clamped}%`);
    sliderCard.classList.toggle("is-high-vol", clamped > SAFE_VOLUME_LIMIT);
    if (commit) {
      if (sendTimer) {
        clearTimeout(sendTimer);
        sendTimer = null;
      }
      pendingVolPayload = null;
      postAudioUpdate({ volume: clamped, muted: false });
    } else {
      scheduleVolumeSend(clamped);
    }
  }

  let activeSliderPointerId = null;

  function cancelSliderDrag() {
    if (
      activeSliderPointerId !== null &&
      typeof sliderWrap.releasePointerCapture === "function"
    ) {
      try {
        sliderWrap.releasePointerCapture(activeSliderPointerId);
      } catch (_) {}
    }
    draggingSlider = false;
    activeSliderPointerId = null;
    sliderWrap.classList.remove("is-scrubbing");
  }

  function valueFromClientX(clientX) {
    if (typeof rangeEl.getBoundingClientRect !== "function") {
      return Number(rangeEl.value) || 0;
    }
    const rect = rangeEl.getBoundingClientRect();
    if (!rect || rect.width <= 0) {
      return Number(rangeEl.value) || 0;
    }
    const ratio = (clientX - rect.left) / rect.width;
    return Math.max(0, Math.min(100, Math.round(ratio * 100)));
  }

  // Stop global swipe handlers from intercepting touch drags on the volume slider
  sliderWrap.addEventListener(
    "touchstart",
    (e) => {
      e.stopPropagation();
    },
    { passive: true }
  );
  sliderWrap.addEventListener(
    "touchmove",
    (e) => {
      e.stopPropagation();
    },
    { passive: true }
  );

  sliderWrap.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) {
      return;
    }
    e.stopPropagation();
    if (e.cancelable) {
      e.preventDefault();
    }
    activeSliderPointerId = e.pointerId;
    draggingSlider = true;
    sliderWrap.classList.add("is-scrubbing");
    if (typeof sliderWrap.setPointerCapture === "function") {
      try {
        sliderWrap.setPointerCapture(e.pointerId);
      } catch (_) {}
    }
    const next = valueFromClientX(e.clientX);
    rangeEl.value = String(next);
    handleSliderInput(next, { commit: false });
  });

  sliderWrap.addEventListener("pointermove", (e) => {
    if (!draggingSlider || e.pointerId !== activeSliderPointerId) {
      return;
    }
    e.stopPropagation();
    if (e.cancelable) {
      e.preventDefault();
    }
    const next = valueFromClientX(e.clientX);
    rangeEl.value = String(next);
    handleSliderInput(next, { commit: false });
  });

  function finishSliderPointer(e) {
    if (!draggingSlider || (e && e.pointerId !== undefined && e.pointerId !== activeSliderPointerId)) {
      return;
    }
    if (activeSliderPointerId !== null && typeof sliderWrap.releasePointerCapture === "function") {
      try {
        sliderWrap.releasePointerCapture(activeSliderPointerId);
      } catch (_) {}
    }
    activeSliderPointerId = null;
    draggingSlider = false;
    sliderWrap.classList.remove("is-scrubbing");
    const next =
      e && typeof e.clientX === "number" ? valueFromClientX(e.clientX) : Number(rangeEl.value) || 0;
    rangeEl.value = String(next);
    handleSliderInput(next, { commit: true });
  }

  sliderWrap.addEventListener("pointerup", finishSliderPointer);
  sliderWrap.addEventListener("pointercancel", finishSliderPointer);

  rangeEl.addEventListener("input", () => {
    if (!draggingSlider) {
      handleSliderInput(rangeEl.value, { commit: false });
    }
  });
  rangeEl.addEventListener("change", () => {
    if (!draggingSlider) {
      handleSliderInput(rangeEl.value, { commit: true });
    }
  });

  function clearMutePopClass() {
    if (mutePopTimer) {
      clearTimeout(mutePopTimer);
      mutePopTimer = null;
    }
    sinkMuteBtn.classList.remove("is-mute-pop");
  }

  sinkMuteBtn.addEventListener("animationend", clearMutePopClass);

  sinkMuteBtn.addEventListener("click", () => {
    haptic();
    const nextMuted = !audioStatus.muted;
    audioStatus = { ...audioStatus, muted: nextMuted };
    clearMutePopClass();
    void sinkMuteBtn.offsetWidth;
    sinkMuteBtn.classList.add("is-mute-pop");
    mutePopTimer = setTimeout(clearMutePopClass, 260);
    renderAudioUi();
    postAudioUpdate({ muted: nextMuted });
  });

  // Spectrogram animation loop (ONLY runs when Host Audio Stream is enabled & visible)
  const barCount = 24;
  const smoothBars = new Float32Array(barCount);
  const rawBars = new Float32Array(barCount);
  const spatialBars = new Float32Array(barCount);
  let freqData = null;
  let inSpecFrame = false;
  let lastFrameMs = 0;

  function drawSpectrogramFrame() {
    if (destroyed || specCard.hidden || inSpecFrame) {
      rafId = null;
      lastFrameMs = 0;
      return;
    }
    const ctx2d =
      typeof specCanvas.getContext === "function" ? specCanvas.getContext("2d") : null;
    if (!ctx2d) {
      rafId = null;
      return;
    }
    inSpecFrame = true;
    const nowMs = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
    const dtSec = lastFrameMs > 0 ? Math.max(0.004, Math.min(0.06, (nowMs - lastFrameMs) / 1000)) : 0.016;
    lastFrameMs = nowMs;
    const alphaUp = 1 - Math.exp(-dtSec / 0.065);
    const alphaDown = 1 - Math.exp(-dtSec / 0.17);

    const analyser =
      stageUiCtrl && typeof stageUiCtrl.getAudioAnalyser === "function"
        ? stageUiCtrl.getAudioAnalyser()
        : null;
    const active = Boolean(
      stageUiCtrl &&
        typeof stageUiCtrl.isRemoteAudioActive === "function" &&
        stageUiCtrl.isRemoteAudioActive()
    );
    try {
      const w = specCanvas.width;
      const h = specCanvas.height;
      ctx2d.clearRect(0, 0, w, h);
      let energy = 0;
      if (analyser && active) {
        const binCount = analyser.frequencyBinCount || 64;
        if (!freqData || freqData.length !== binCount) {
          freqData = new Uint8Array(binCount);
        }
        analyser.getByteFrequencyData(freqData);
        // Map bars logarithmically across musical bins (skipping DC bin 0 and noisy Nyquist tail)
        const minBin = 1;
        const maxBin = Math.max(minBin + 4, Math.min(binCount - 2, Math.round(binCount * 0.72)));
        const span = maxBin / minBin;
        for (let i = 0; i < barCount; i += 1) {
          const t0 = i / barCount;
          const t1 = (i + 1) / barCount;
          const b0 = Math.min(maxBin, Math.floor(minBin * Math.pow(span, t0)));
          const b1 = Math.max(b0, Math.min(maxBin, Math.ceil(minBin * Math.pow(span, t1)) - 1));
          let sum = 0;
          let count = 0;
          for (let b = b0; b <= b1; b += 1) {
            sum += freqData[b];
            count += 1;
          }
          const avg = count > 0 ? sum / (count * 255) : 0;
          // Gentle perceptual lift + soft edge taper so end bars stay fluid
          const edge = i === 0 || i === barCount - 1 ? 0.88 : 1.0;
          rawBars[i] = Math.min(1, Math.pow(avg, 0.84) * edge);
        }
        // 3-tap spatial smoothing across neighbors eliminates abrupt single-bar jumps
        for (let i = 0; i < barCount; i += 1) {
          const prev = i > 0 ? rawBars[i - 1] : rawBars[i];
          const cur = rawBars[i];
          const next = i + 1 < barCount ? rawBars[i + 1] : rawBars[i];
          spatialBars[i] = prev * 0.22 + cur * 0.56 + next * 0.22;
        }
        for (let i = 0; i < barCount; i += 1) {
          const target = spatialBars[i];
          energy += target;
          const k = target > smoothBars[i] ? alphaUp : alphaDown;
          smoothBars[i] += (target - smoothBars[i]) * k;
        }
      } else {
        for (let i = 0; i < barCount; i += 1) {
          smoothBars[i] += (0 - smoothBars[i]) * alphaDown;
        }
      }
      specCard.classList.toggle("is-playing", energy > 0.35);

      const gap = 4;
      const bw = Math.max(3, (w - gap * (barCount - 1)) / barCount);
      const grad = ctx2d.createLinearGradient(0, h, 0, 0);
      grad.addColorStop(0, "rgba(59, 130, 246, 0.85)");
      grad.addColorStop(0.65, "rgba(56, 189, 248, 0.95)");
      grad.addColorStop(1, "rgba(125, 211, 252, 1)");
      ctx2d.fillStyle = grad;
      for (let i = 0; i < barCount; i += 1) {
        const amp = Math.max(0.08, Math.min(1, smoothBars[i]));
        const bh = Math.max(4, amp * (h - 6));
        const x = i * (bw + gap);
        const y = h - bh - 2;
        if (typeof ctx2d.roundRect === "function") {
          ctx2d.beginPath();
          ctx2d.roundRect(x, y, bw, bh, 3);
          ctx2d.fill();
        } else {
          ctx2d.fillRect(x, y, bw, bh);
        }
      }
    } finally {
      inSpecFrame = false;
    }
    if (!destroyed && !specCard.hidden && typeof requestAnimationFrame === "function") {
      rafId = requestAnimationFrame(drawSpectrogramFrame);
    }
  }

  function syncSpectrogramVisibility() {
    if (compactBar) {
      specCard.hidden = true;
      if (rafId && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      return;
    }
    const allowed = Boolean(
      stageUiCtrl && typeof stageUiCtrl.isRemoteAudioAllowed === "function"
        ? stageUiCtrl.isRemoteAudioAllowed()
        : audioStatus.stream_enabled && audioStatus.stream_available
    );
    const active = Boolean(
      stageUiCtrl && typeof stageUiCtrl.isRemoteAudioActive === "function"
        ? stageUiCtrl.isRemoteAudioActive()
        : false
    );
    specCard.hidden = !allowed;
    specListenBtn.classList.toggle("primary", active);
    specListenBtn.textContent = active
      ? `${t("audio_label", "Audio")}: ${t("on", "On")}`
      : `${t("audio_label", "Audio")}: ${t("off", "Off")}`;
    if (allowed && !rafId && typeof requestAnimationFrame === "function") {
      rafId = requestAnimationFrame(drawSpectrogramFrame);
    } else if (!allowed && rafId && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  }

  function applyStatus(next) {
    if (!next || typeof next !== "object") return;
    audioStatus = { ...audioStatus, ...next };
    renderAudioUi();
    syncSpectrogramVisibility();
  }

  function fetchAudioStatus() {
    if (destroyed || draggingSlider || typeof fetch !== "function") {
      return;
    }
    fetch(`${basePath}/api/media/audio`, { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!destroyed && !draggingSlider && data) {
          applyStatus(data);
        }
      })
      .catch(() => {});
  }

  // Fetch initial host audio volume & sink state cleanly + poll while visible
  fetchAudioStatus();
  const audioPollTimer =
    typeof setInterval === "function"
      ? setInterval(() => {
          if (typeof document === "undefined" || document.visibilityState !== "hidden") {
            fetchAudioStatus();
          }
        }, 2500)
      : null;
  if (audioPollTimer && typeof audioPollTimer.unref === "function") {
    audioPollTimer.unref();
  }

  renderAudioUi();
  syncSpectrogramVisibility();

  return {
    element: root,
    applyStatus,
    syncAudioStream: syncSpectrogramVisibility,
    setUseSlider(want) {
      useSlider = Boolean(want);
      renderVolumeMode();
    },
    destroy() {
      destroyed = true;
      if (audioPollTimer !== null && typeof clearInterval === "function") {
        clearInterval(audioPollTimer);
      }
      if (sendTimer) {
        clearTimeout(sendTimer);
        sendTimer = null;
      }
      clearMutePopClass();
      if (rafId && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
    },
  };
}

export function createNavJoystickView({ actions, makeButton, triggerAction, haptic }) {
  const root = document.createElement("div");
  root.className = "nav-joystick-view";

  const byId = new Map(actions.map((a) => [a.id, a]));
  const compact = actions.filter((a) => a.size === "compact");

  const stage = document.createElement("div");
  stage.className = "nav-joystick-stage";

  const pad = document.createElement("div");
  pad.className = "nav-joystick-pad";
  pad.setAttribute("role", "application");
  pad.setAttribute("aria-label", t("nav_joystick_label", "Navigation virtual joystick"));

  const dirLabels = [
    { dir: "up", glyph: "▲" },
    { dir: "right", glyph: "▶" },
    { dir: "down", glyph: "▼" },
    { dir: "left", glyph: "◀" },
  ];
  const dirEls = new Map();
  for (const { dir, glyph } of dirLabels) {
    const marker = document.createElement("span");
    marker.className = `nav-joy-dir nav-joy-${dir}`;
    marker.textContent = glyph;
    marker.setAttribute("aria-hidden", "true");
    pad.appendChild(marker);
    dirEls.set(dir, marker);
  }

  const knob = document.createElement("div");
  knob.className = "nav-joystick-knob";
  knob.textContent = "↵";
  knob.setAttribute("aria-hidden", "true");
  pad.appendChild(knob);

  const hint = document.createElement("div");
  hint.className = "nav-joystick-hint";
  hint.textContent = t("nav_joystick_hint", "Slide to navigate · Tap center for Enter");

  stage.appendChild(pad);
  stage.appendChild(hint);
  root.appendChild(stage);

  // Bottom bar: quick Enter + Space + Esc
  const bottom = document.createElement("div");
  bottom.className = "section-grid section-compact nav-joystick-footer";
  const enterAct = byId.get("enter");
  if (enterAct) {
    bottom.appendChild(makeButton({ ...enterAct, size: "compact" }));
  }
  compact.forEach((a) => bottom.appendChild(makeButton(a)));
  root.appendChild(bottom);

  let activePointerId = null;
  let activeDir = null;
  let movedPastDeadzone = false;
  let repeatTimer = null;
  let currentRepeatMs = 260;

  function setDirHighlight(dir) {
    for (const [k, el] of dirEls.entries()) {
      el.classList.toggle("is-active", k === dir);
    }
    pad.dataset.dir = dir || "";
  }

  function stopRepeat() {
    if (repeatTimer) {
      clearTimeout(repeatTimer);
      repeatTimer = null;
    }
  }

  function fireDir(dir) {
    const act = byId.get(dir);
    if (act && typeof triggerAction === "function") {
      triggerAction(act);
    }
  }

  function scheduleRepeat() {
    stopRepeat();
    if (!activeDir) return;
    repeatTimer = setTimeout(() => {
      if (!activeDir) return;
      fireDir(activeDir);
      scheduleRepeat();
    }, currentRepeatMs);
  }

  function updateFromPointer(clientX, clientY) {
    const rect = pad.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const maxR = Math.max(36, rect.width * 0.32);
    const vec = computeJoystickVector(clientX - cx, clientY - cy, maxR);
    knob.style.transform = `translate3d(${vec.clampedX.toFixed(1)}px, ${vec.clampedY.toFixed(1)}px, 0)`;
    currentRepeatMs = vec.repeatMs;
    if (vec.direction !== activeDir) {
      activeDir = vec.direction;
      setDirHighlight(activeDir);
      if (activeDir) {
        movedPastDeadzone = true;
        haptic();
        fireDir(activeDir);
        scheduleRepeat();
      } else {
        stopRepeat();
      }
    }
  }

  function releaseStick({ fireTap = false } = {}) {
    stopRepeat();
    const wasTap = fireTap && !movedPastDeadzone;
    activePointerId = null;
    activeDir = null;
    movedPastDeadzone = false;
    pad.classList.remove("is-dragging");
    setDirHighlight(null);
    knob.style.transform = "translate3d(0px, 0px, 0)";
    if (wasTap) {
      haptic();
      knob.classList.add("is-tap");
      setTimeout(() => knob.classList.remove("is-tap"), 150);
      fireDir("enter");
    }
  }

  pad.addEventListener("pointerdown", (ev) => {
    if (activePointerId !== null) return;
    activePointerId = ev.pointerId;
    movedPastDeadzone = false;
    pad.classList.add("is-dragging");
    if (typeof pad.setPointerCapture === "function") {
      try {
        pad.setPointerCapture(ev.pointerId);
      } catch (_) {}
    }
    updateFromPointer(ev.clientX, ev.clientY);
  });

  pad.addEventListener("pointermove", (ev) => {
    if (ev.pointerId !== activePointerId) return;
    updateFromPointer(ev.clientX, ev.clientY);
  });

  pad.addEventListener("pointerup", (ev) => {
    if (ev.pointerId !== activePointerId) return;
    releaseStick({ fireTap: true });
  });

  pad.addEventListener("pointercancel", (ev) => {
    if (ev.pointerId !== activePointerId) return;
    releaseStick({ fireTap: false });
  });

  return {
    element: root,
    destroy() {
      stopRepeat();
    },
  };
}
