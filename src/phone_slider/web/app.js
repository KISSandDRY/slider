(() => {
  const isAdminRoute = /\/admin\/?$/.test(window.location.pathname);
  const basePath = window.location.pathname.replace(/\/admin\/?$/, "").replace(/\/+$/, "");
  const controlsEl = document.getElementById("controls");
  const titleEl = document.getElementById("remote-title");
  const statusDot = document.getElementById("status-dot");
  const statusTextEl = document.getElementById("status-text");
  const swipeHintEl = document.getElementById("swipe-hint");
  const toastEl = document.getElementById("toast");

  const presenterBar = document.getElementById("presenter-bar");
  const windowIconEl = document.getElementById("window-icon");
  const windowTitleEl = document.getElementById("window-title");
  const windowAppEl = document.getElementById("window-app");
  const slideCounterEl = document.getElementById("slide-counter");
  const slidesOpenBtn = document.getElementById("slides-open-btn");

  const previewToggleBtn = document.getElementById("preview-toggle-btn");
  const previewCard = document.getElementById("preview-card");
  let previewImg = null;
  const previewEmpty = document.getElementById("preview-empty");
  const previewSpinner = document.getElementById("preview-spinner");
  const previewRefreshBtn = document.getElementById("preview-refresh-btn");

  const touchpadPanel = document.getElementById("touchpad-panel");
  const touchpadSurface = document.getElementById("touchpad-surface");
  const kbdToggleBtn = document.getElementById("kbd-toggle-btn");
  const kbdDrawer = document.getElementById("kbd-drawer");
  const kbdInput = document.getElementById("kbd-input");
  const kbdBkspBtn = document.getElementById("kbd-bksp-btn");
  const kbdEnterBtn = document.getElementById("kbd-enter-btn");
  const kbdCloseBtn = document.getElementById("kbd-close-btn");
  const mouseLeftBtn = document.getElementById("mouse-left-btn");
  const mouseMidBtn = document.getElementById("mouse-mid-btn");
  const mouseRightBtn = document.getElementById("mouse-right-btn");
  const touchpadSpeedInput = document.getElementById("touchpad-speed");
  const touchpadSpeedVal = document.getElementById("touchpad-speed-val");
  const scrollNaturalBtn = document.getElementById("scroll-natural-btn");
  const scrollRegularBtn = document.getElementById("scroll-regular-btn");

  const slidesModal = document.getElementById("slides-modal");
  const slidesGrid = document.getElementById("slides-grid");
  const jumpInput = document.getElementById("jump-input");
  const jumpGoBtn = document.getElementById("jump-go-btn");
  const totalInput = document.getElementById("total-input");
  const totalSaveBtn = document.getElementById("total-save-btn");
  const jumpModeSelect = document.getElementById("jump-mode-select");

  const debugBtn = document.getElementById("debug-btn");
  const debugModal = document.getElementById("debug-modal");
  const adminPage = document.getElementById("admin-page");
  const adminPageHost = document.getElementById("admin-page-host");
  const adminModalHost = document.getElementById("admin-modal-host");
  const adminConsolePanel = document.getElementById("admin-console-panel");
  const adminBackLink = document.getElementById("admin-back-link");
  const adminDeniedBack = document.getElementById("admin-denied-back");
  const adminOpenFullLink = document.getElementById("admin-open-full-link");
  const adminLogoutBtn = document.getElementById("admin-logout-btn");
  const adminLoginCard = document.getElementById("admin-login-card");
  const adminLoginForm = document.getElementById("admin-login-form");
  const adminPassInput = document.getElementById("admin-pass-input");
  const adminLoginError = document.getElementById("admin-login-error");
  const adminDeniedCard = document.getElementById("admin-denied-card");
  const adminClientsListEl = document.getElementById("admin-clients-list");
  const adminLogLevelEl = document.getElementById("admin-log-level");
  const adminLogsClearBtn = document.getElementById("admin-logs-clear-btn");
  const adminLogsFeedEl = document.getElementById("admin-logs-feed");
  const debugSummaryEl = document.getElementById("debug-status-summary");
  const debugCardsEl = document.getElementById("debug-cards");
  const debugRawEl = document.getElementById("debug-raw");
  const debugRefreshBtn = document.getElementById("debug-refresh-btn");

  const SCROLL_PREF_KEY = "phone_slider_scroll_mode";

  let toastTimer = null;
  let eventSource = null;
  let controlWs = null;
  let wsReconnectTimer = null;
  let wsRetryMs = 800;
  let fallbackPollTimer = null;
  let swipeConfig = { left: null, right: null };
  let presentationHud = false;
  let touchpadMode = false;
  let scrollMode = "natural";
  let previewEnabled = false;
  let previewVisible = true;
  let lastPreviewVersion = -1;
  let latestState = null;
  let touchStartX = null;
  let touchStartY = null;
  let lastSwipeAt = 0;
  let lastFocusedTrigger = null;
  let lastPreviewKey = "";
  let adminPollTimer = null;
  let adminLastLogSeq = 0;
  let activeAdminTab = "status";
  let isCurrentAdmin = false;
  let adminMode = "first";
  const modalCloseTimers = new WeakMap();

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

  function setStatus(state) {
    statusDot.className = `status-dot ${state}`;
    if (statusTextEl) {
      statusTextEl.textContent =
        state === "connected" ? "Connected" : state === "error" ? "Connection error" : "Connecting";
    }
  }

  function showToast(message) {
    toastEl.textContent = message;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, 2400);
  }

  function haptic() {
    if (typeof navigator.vibrate === "function") {
      navigator.vibrate(20);
    }
  }

  function setScrollMode(mode, { persist = true } = {}) {
    scrollMode = mode === "regular" ? "regular" : "natural";
    scrollNaturalBtn.classList.toggle("active", scrollMode === "natural");
    scrollRegularBtn.classList.toggle("active", scrollMode === "regular");
    scrollNaturalBtn.setAttribute("aria-pressed", String(scrollMode === "natural"));
    scrollRegularBtn.setAttribute("aria-pressed", String(scrollMode === "regular"));
    if (persist) {
      try {
        localStorage.setItem(SCROLL_PREF_KEY, scrollMode);
      } catch (_) {}
    }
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

  function loadPreviewFrame(version, { force = false, deckSlide = null } = {}) {
    if (!presentationHud || !previewEnabled || !previewVisible) {
      return;
    }
    if (!force && deckSlide !== null) {
      const key = `deck:${deckSlide}`;
      if (key === lastPreviewKey) {
        return;
      }
      lastPreviewKey = key;
      const img = ensurePreviewImg();
      const targetSrc = `${basePath}/api/slides/${deckSlide}/thumb`;
      previewCard.classList.add("is-loading");
      if (previewSpinner) {
        previewSpinner.hidden = false;
      }
      img.src = targetSrc;
      if (img.complete && img.naturalWidth > 0) {
        previewCard.classList.remove("is-loading");
        previewCard.classList.add("is-loaded");
        if (previewSpinner) {
          previewSpinner.hidden = true;
        }
      }
      return;
    }
    if (!force && version !== undefined && version === lastPreviewVersion && lastPreviewKey === `live:${version}`) {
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
    if (!state) {
      loadPreviewFrame(undefined, { force: force || lastPreviewVersion < 0 });
      return;
    }
    if (!force && state.preview_source === "deck" && state.thumbs_ready && state.current_slide) {
      loadPreviewFrame(state.preview_version, { deckSlide: state.current_slide });
    } else if (force || state.preview_version !== undefined) {
      loadPreviewFrame(state.preview_version, { force });
    }
  }

  function updatePreviewVisibility() {
    const show = presentationHud && previewEnabled && previewVisible;
    previewCard.hidden = !show;
    previewToggleBtn.classList.toggle("active", show);
    previewToggleBtn.setAttribute("aria-pressed", String(show));
    if (show) {
      syncPreviewForState(latestState, { force: !latestState && lastPreviewVersion < 0 });
    }
  }

  function renderPresenterState(state) {
    latestState = state;
    if (!presentationHud || !state) {
      return;
    }

    const win = state.window || {};
    renderWindowIcon(win.icon_key || "window");
    windowTitleEl.textContent = win.title || state.deck_name || "No active window";
    windowAppEl.textContent = win.app_id || (state.deck_name ? `Deck: ${state.deck_name}` : "Ready");

    const cur = state.current_slide || 1;
    const tot = state.total_slides;
    slideCounterEl.textContent = tot ? `Slide ${cur} / ${tot}` : `Slide ${cur}`;

    if (document.activeElement !== jumpInput) {
      jumpInput.value = String(cur);
    }
    if (document.activeElement !== totalInput) {
      totalInput.value = tot ? String(tot) : "";
    }
    if (state.jump_mode) {
      jumpModeSelect.value = state.jump_mode;
    }

    syncPreviewForState(state);

    if (!slidesModal.hidden) {
      renderSlidesGrid(state);
    }
  }

  function openModal(modalEl, triggerEl) {
    const prevTimer = modalCloseTimers.get(modalEl);
    if (prevTimer) {
      clearTimeout(prevTimer);
      modalCloseTimers.delete(modalEl);
    }
    lastFocusedTrigger = triggerEl || document.activeElement;
    modalEl.classList.remove("is-closing");
    modalEl.hidden = false;
    const sheet = modalEl.querySelector(".modal-sheet");
    if (sheet) {
      sheet.style.transform = "";
      sheet.style.transition = "";
      void sheet.offsetHeight;
    }
    modalEl.classList.add("is-open");
    const firstFocusable = sheet
      ? sheet.querySelector('button, [href], input, select, textarea, summary, [tabindex]:not([tabindex="-1"])')
      : null;
    if (firstFocusable && typeof firstFocusable.focus === "function") {
      firstFocusable.focus();
    }
  }

  function closeModal(modalEl, { fromDrag = false } = {}) {
    if (modalEl.hidden || modalEl.classList.contains("is-closing")) {
      return;
    }
    if (modalEl === debugModal && !isAdminRoute) {
      stopAdminPolling();
    }
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const sheet = modalEl.querySelector(".modal-sheet");
    if (reduced) {
      modalEl.classList.remove("is-open", "is-closing");
      if (sheet) {
        sheet.style.transform = "";
        sheet.style.transition = "";
      }
      modalEl.hidden = true;
      if (slidesModal.hidden && debugModal.hidden && lastFocusedTrigger && typeof lastFocusedTrigger.focus === "function") {
        const target = lastFocusedTrigger;
        lastFocusedTrigger = null;
        target.focus();
      }
      return;
    }

    modalEl.classList.add("is-closing");
    modalEl.classList.remove("is-open");
    if (sheet) {
      sheet.style.transition = "";
      if (fromDrag) {
        requestAnimationFrame(() => {
          sheet.style.transform = "";
        });
      } else {
        sheet.style.transform = "";
      }
    }

    const timer = setTimeout(() => {
      modalCloseTimers.delete(modalEl);
      modalEl.hidden = true;
      modalEl.classList.remove("is-closing");
      if (sheet) {
        sheet.style.transform = "";
        sheet.style.transition = "";
      }
      if (slidesModal.hidden && debugModal.hidden && lastFocusedTrigger && typeof lastFocusedTrigger.focus === "function") {
        const target = lastFocusedTrigger;
        lastFocusedTrigger = null;
        target.focus();
      }
    }, 230);
    modalCloseTimers.set(modalEl, timer);
  }

  function openSlidesModal(triggerEl) {
    slidesGrid.classList.remove("is-entering");
    if (latestState) {
      renderSlidesGrid(latestState);
    }
    void slidesGrid.offsetWidth;
    slidesGrid.classList.add("is-entering");
    openModal(slidesModal, triggerEl || slidesOpenBtn);
    fetchState();
  }

  function renderSlidesGrid(state) {
    const slides = Array.isArray(state.slides) ? state.slides : [];
    const cur = state.current_slide || 1;
    const thumbsLoading = Boolean(state.thumbs_loading);
    const deckSig =
      `${thumbsLoading ? 1 : 0}|` +
      slides.map((s) => `${s.number}:${s.has_thumbnail ? 1 : 0}:${s.title || ""}`).join("|");

    if (slidesGrid.dataset.deckSig === deckSig && slidesGrid.children.length === slides.length) {
      Array.from(slidesGrid.children).forEach((card, idx) => {
        const num = slides[idx] ? slides[idx].number : idx + 1;
        card.classList.toggle("current", num === cur);
      });
      return;
    }

    slidesGrid.dataset.deckSig = deckSig;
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
          img.src = `${basePath}/api/slides/${slide.number}/thumb`;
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

  async function fetchState() {
    if (!presentationHud) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/state`);
      if (!resp.ok) {
        return;
      }
      const data = await resp.json();
      renderPresenterState(data);
    } catch (_) {}
  }

  async function jumpToSlide(targetSlide) {
    const n = Number.parseInt(String(targetSlide), 10);
    if (!Number.isFinite(n) || n < 1) {
      showToast("Enter a valid slide number (>= 1)");
      return;
    }
    haptic();
    try {
      const resp = await fetch(`${basePath}/api/jump`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slide: n, jump_mode: jumpModeSelect.value }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setStatus("error");
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      setStatus("connected");
      renderPresenterState(data);
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
  }

  async function updateSlideSettings(payload) {
    try {
      const resp = await fetch(`${basePath}/api/state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      renderPresenterState(data);
    } catch (_) {
      showToast("Failed to update slide settings");
    }
  }

  function makeDebugSection(titleText, childNode) {
    const sec = document.createElement("div");
    sec.className = "debug-section";
    const heading = document.createElement("div");
    heading.className = "debug-section-title";
    heading.textContent = titleText;
    sec.appendChild(heading);
    sec.appendChild(childNode);
    return sec;
  }

  function makeKvGrid(pairs) {
    const grid = document.createElement("div");
    grid.className = "debug-kv-grid";
    pairs.forEach(([key, val]) => {
      const box = document.createElement("div");
      box.className = "debug-kv";
      const kEl = document.createElement("div");
      kEl.className = "debug-k";
      kEl.textContent = key;
      const vEl = document.createElement("div");
      vEl.className = "debug-v";
      vEl.textContent = val === null || val === undefined || val === "" ? "—" : String(val);
      box.appendChild(kEl);
      box.appendChild(vEl);
      grid.appendChild(box);
    });
    return grid;
  }

  async function toggleClientBlock(ip, shouldBlock) {
    try {
      const resp = await fetch(`${basePath}/api/admin/clients/block`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ip, blocked: shouldBlock }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      if (data.state) {
        renderDebugUI(data.state);
      } else {
        loadDebugInfo();
      }
      showToast(shouldBlock ? `Blocked ${ip}` : `Unblocked ${ip}`);
    } catch (_) {
      showToast("Failed to update client status");
    }
  }

  function renderDebugUI(data) {
    debugSummaryEl.textContent = `v${data.version || "?"} • ${data.profile || "?"} • ${data.backend || "?"} • ${data.admin_mode || "first"}`;
    debugRawEl.textContent = JSON.stringify(data, null, 2);
    debugCardsEl.replaceChildren();

    debugCardsEl.appendChild(
      makeDebugSection(
        "Server Overview",
        makeKvGrid([
          ["Profile", data.profile],
          ["Backend", data.backend],
          ["Platform", data.platform],
          ["Admin Mode", data.admin_mode === "password" ? "Password" : "First Join"],
          ["Uptime", `${data.uptime_s ?? 0}s`],
          ["IP Lock", data.lock_ip ? data.authorized_ip || "Waiting" : "Disabled"],
          ["WS Clients", data.ws_clients ?? 0],
          ["SSE Clients", data.sse_subscribers ?? 0],
          ["Blocked IPs", data.blocked_count ?? 0],
          ["Log Lines", data.log_count ?? 0],
        ])
      )
    );

    const win = data.window || {};
    const pres = data.presentation || null;
    const winPairs = [
      ["Window Source", data.window_source],
      ["App", win.app_id],
      ["Title", win.title],
    ];
    if (pres) {
      const slideText = pres.total_slides ? `${pres.current_slide} / ${pres.total_slides}` : `${pres.current_slide}`;
      winPairs.push(["Slide", slideText], ["Jump Mode", pres.jump_mode], ["Deck", pres.deck || "Auto / None"]);
    }
    if (data.touchpad) {
      winPairs.push(["Scroll Mode", data.touchpad.scroll_mode]);
    }
    debugCardsEl.appendChild(makeDebugSection("Desktop & Mode State", makeKvGrid(winPairs)));

    if (data.hotspot) {
      debugCardsEl.appendChild(
        makeDebugSection(
          "Hotspot",
          makeKvGrid([
            ["SSID", data.hotspot.ssid],
            ["Interface", data.hotspot.ap_iface],
            ["AP IP", data.hotspot.ap_ip],
            ["Passthrough", data.hotspot.passthrough ? "Yes" : "No"],
          ])
        )
      );
    }

    const clients = Array.isArray(data.clients) ? data.clients : [];
    const clientsTabBtn = adminConsolePanel.querySelector('[data-admin-tab="clients"]');
    if (clientsTabBtn) {
      clientsTabBtn.textContent = `Clients (${clients.length})`;
    }
    adminClientsListEl.replaceChildren();
    if (clients.length === 0) {
      const empty = document.createElement("div");
      empty.className = "device-meta";
      empty.textContent = "No clients recorded yet.";
      adminClientsListEl.appendChild(empty);
    } else {
      clients.forEach((client) => {
        const card = document.createElement("div");
        card.className = "device-card";

        const topRow = document.createElement("div");
        topRow.className = "device-row";
        const ipEl = document.createElement("span");
        ipEl.className = "device-ip";
        ipEl.textContent = client.hostname ? `${client.hostname} (${client.ip})` : client.ip;

        const badges = document.createElement("div");
        badges.className = "device-badges";
        if (client.role && client.role !== "client") {
          const roleBadge = document.createElement("span");
          roleBadge.className = `device-badge role-${client.role}`;
          roleBadge.textContent = client.role === "host" ? "Host" : "Admin";
          badges.appendChild(roleBadge);
        }
        if (client.blocked) {
          const blkBadge = document.createElement("span");
          blkBadge.className = "device-badge is-blocked";
          blkBadge.textContent = "Blocked";
          badges.appendChild(blkBadge);
        }
        const badge = document.createElement("span");
        badge.className = "device-badge";
        badge.textContent = client.device || "Browser";
        badges.appendChild(badge);

        topRow.appendChild(ipEl);
        topRow.appendChild(badges);
        card.appendChild(topRow);

        const meta = document.createElement("div");
        meta.className = "device-meta";
        const macText = client.mac ? `MAC: ${client.mac}` : "MAC: unavailable";
        const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
        meta.textContent = `${macText} • ${actText} • ${client.requests} reqs • ${client.last_seen_ago_s}s ago`;
        card.appendChild(meta);

        if (client.role === "client") {
          const actionsRow = document.createElement("div");
          actionsRow.className = "device-actions";
          const blockBtn = document.createElement("button");
          blockBtn.type = "button";
          blockBtn.className = `mini-btn client-action-btn${client.blocked ? "" : " danger"}`;
          blockBtn.textContent = client.blocked ? "Unblock" : "Block client";
          blockBtn.addEventListener("click", () => {
            toggleClientBlock(client.ip, !client.blocked);
          });
          actionsRow.appendChild(blockBtn);
          card.appendChild(actionsRow);
        }
        adminClientsListEl.appendChild(card);
      });
    }
  }

  async function loadAdminLogs({ reset = false } = {}) {
    if (reset) {
      adminLastLogSeq = 0;
      adminLogsFeedEl.replaceChildren();
    }
    try {
      const level = encodeURIComponent(adminLogLevelEl.value || "ALL");
      const resp = await fetch(`${basePath}/api/admin/logs?since=${adminLastLogSeq}&level=${level}&limit=250`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (reset) {
          adminLogsFeedEl.textContent = data.error || `HTTP ${resp.status}`;
        }
        return;
      }
      if (typeof data.latest_seq === "number") {
        adminLastLogSeq = Math.max(adminLastLogSeq, data.latest_seq);
      }
      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (reset && entries.length === 0) {
        adminLogsFeedEl.textContent = "No matching log entries yet.";
        return;
      }
      if (entries.length === 0) {
        return;
      }
      if (adminLogsFeedEl.firstChild && adminLogsFeedEl.firstChild.nodeType === Node.TEXT_NODE) {
        adminLogsFeedEl.replaceChildren();
      }
      const nearBottom =
        adminLogsFeedEl.scrollHeight - adminLogsFeedEl.scrollTop - adminLogsFeedEl.clientHeight < 40;
      entries.forEach((entry) => {
        const line = document.createElement("div");
        line.className = "log-line";
        const tsEl = document.createElement("span");
        tsEl.className = "log-ts";
        tsEl.textContent = entry.ts || "";
        const lvlEl = document.createElement("span");
        lvlEl.className = `log-lvl log-lvl-${entry.level || "INFO"}`;
        lvlEl.textContent = `[${entry.level || "INFO"}]`;
        const msgEl = document.createElement("span");
        msgEl.textContent = `${entry.logger ? `${entry.logger}: ` : ""}${entry.message || ""}`;
        line.appendChild(tsEl);
        line.appendChild(lvlEl);
        line.appendChild(msgEl);
        adminLogsFeedEl.appendChild(line);
      });
      while (adminLogsFeedEl.children.length > 400) {
        adminLogsFeedEl.removeChild(adminLogsFeedEl.firstChild);
      }
      if (reset || nearBottom) {
        adminLogsFeedEl.scrollTop = adminLogsFeedEl.scrollHeight;
      }
    } catch (_) {
      if (reset) {
        adminLogsFeedEl.textContent = "Failed to load logs.";
      }
    }
  }

  async function loadDebugInfo({ includeLogs = false } = {}) {
    if (!debugCardsEl.children.length) {
      debugCardsEl.textContent = "Loading...";
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/state`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        debugCardsEl.textContent = data.error || `HTTP ${resp.status}`;
        debugRawEl.textContent = "";
        return;
      }
      renderDebugUI(data);
    } catch (_) {
      debugCardsEl.textContent = "Failed to fetch admin telemetry.";
    }
    if (includeLogs || activeAdminTab === "logs") {
      await loadAdminLogs({ reset: adminLastLogSeq === 0 });
    }
  }

  function setAdminTab(tabName) {
    activeAdminTab = tabName;
    adminConsolePanel.querySelectorAll("[data-admin-tab]").forEach((btn) => {
      const selected = btn.getAttribute("data-admin-tab") === tabName;
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-selected", String(selected));
    });
    document.getElementById("admin-tab-status").hidden = tabName !== "status";
    document.getElementById("admin-tab-clients").hidden = tabName !== "clients";
    document.getElementById("admin-tab-logs").hidden = tabName !== "logs";
    if (tabName === "logs") {
      loadAdminLogs({ reset: adminLastLogSeq === 0 });
    }
  }

  function startAdminPolling() {
    stopAdminPolling();
    adminPollTimer = setInterval(() => {
      if (document.visibilityState !== "visible") {
        return;
      }
      if (!isAdminRoute && debugModal.hidden) {
        return;
      }
      loadDebugInfo({ includeLogs: activeAdminTab === "logs" });
    }, 2000);
  }

  function stopAdminPolling() {
    clearInterval(adminPollTimer);
    adminPollTimer = null;
  }

  function mountAdminPanel(targetHost) {
    if (adminConsolePanel.parentElement !== targetHost) {
      targetHost.appendChild(adminConsolePanel);
    }
  }

  function renderAdminRoute(config) {
    isCurrentAdmin = Boolean(config.is_admin);
    adminMode = config.admin_mode || "first";
    titleEl.textContent = "Admin Console";
    document.title = "Admin Console";
    swipeHintEl.hidden = true;
    previewToggleBtn.hidden = true;
    kbdToggleBtn.hidden = true;
    debugBtn.hidden = true;
    presenterBar.hidden = true;
    previewCard.hidden = true;
    touchpadPanel.hidden = true;
    controlsEl.hidden = true;
    adminPage.hidden = false;
    adminOpenFullLink.hidden = true;
    adminBackLink.href = `${basePath}/`;
    adminDeniedBack.href = `${basePath}/`;

    if (isCurrentAdmin) {
      adminLoginCard.hidden = true;
      adminDeniedCard.hidden = true;
      adminPageHost.hidden = false;
      adminLogoutBtn.hidden = adminMode !== "password";
      mountAdminPanel(adminPageHost);
      loadDebugInfo({ includeLogs: true });
      startAdminPolling();
      return;
    }

    stopAdminPolling();
    adminPageHost.hidden = true;
    adminLogoutBtn.hidden = true;
    if (adminMode === "password") {
      adminLoginCard.hidden = false;
      adminDeniedCard.hidden = true;
      adminPassInput.focus();
    } else {
      adminLoginCard.hidden = true;
      adminDeniedCard.hidden = false;
    }
  }

  function sendWs(payload) {
    if (
      !controlWs ||
      controlWs.readyState !== WebSocket.OPEN ||
      controlWs.bufferedAmount > 16384
    ) {
      return false;
    }
    try {
      controlWs.send(JSON.stringify(payload));
      return true;
    } catch (_) {
      return false;
    }
  }

  function connectControlSocket() {
    if (!touchpadMode || typeof WebSocket !== "function") {
      return;
    }
    if (
      controlWs &&
      (controlWs.readyState === WebSocket.OPEN || controlWs.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }
    clearTimeout(wsReconnectTimer);
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}${basePath}/ws`);
    controlWs = ws;

    ws.onopen = () => {
      wsRetryMs = 800;
      setStatus("connected");
    };
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg && msg.t === "err" && msg.error) {
          showToast(msg.error);
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      if (controlWs === ws) {
        controlWs = null;
      }
      if (touchpadMode && document.visibilityState === "visible") {
        wsReconnectTimer = setTimeout(connectControlSocket, wsRetryMs);
        wsRetryMs = Math.min(wsRetryMs * 2, 5000);
      }
    };
  }

  async function postMouse(endpoint, payload) {
    if (endpoint === "click" && sendWs({ t: "c", button: payload.button || "left" })) {
      setStatus("connected");
      return;
    }
    if (endpoint === "move" && sendWs({ t: "m", dx: payload.dx || 0, dy: payload.dy || 0 })) {
      return;
    }
    if (endpoint === "scroll" && sendWs({ t: "s", dy: payload.dy || 0 })) {
      return;
    }
    try {
      const resp = await fetch(`${basePath}/api/mouse/${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        setStatus("error");
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      setStatus("connected");
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
  }

  async function triggerAction(actionId, buttonEl) {
    haptic();
    if (buttonEl) {
      buttonEl.classList.add("active-press");
      setTimeout(() => buttonEl.classList.remove("active-press"), 120);
    }

    try {
      const resp = await fetch(`${basePath}/api/trigger/${encodeURIComponent(actionId)}`, {
        method: "POST",
      });
      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`;
        try {
          const data = await resp.json();
          if (data && data.error) msg = data.error;
        } catch (_) {}
        setStatus("error");
        showToast(msg);
        return;
      }
      setStatus("connected");
      if (presentationHud && !eventSource) {
        fetchState();
      }
    } catch (_) {
      setStatus("error");
      showToast("Connection lost");
    }
  }

  function makeButton(action) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `btn btn-${action.size || "normal"}`;
    btn.style.backgroundColor = action.color || "#263238";
    btn.dataset.actionId = action.id;

    if (action.icon) {
      const iconSpan = document.createElement("span");
      iconSpan.className = "btn-icon";
      iconSpan.textContent = action.icon;
      btn.appendChild(iconSpan);
    }

    const labelSpan = document.createElement("span");
    labelSpan.className = "btn-label";
    labelSpan.textContent = action.label;
    btn.appendChild(labelSpan);

    btn.addEventListener("click", () => {
      if (Date.now() - lastSwipeAt < 350) {
        return;
      }
      triggerAction(action.id, btn);
    });
    return btn;
  }

  function renderControls(config) {
    titleEl.textContent = config.title || "Remote";
    document.title = titleEl.textContent;
    swipeConfig = config.swipe || { left: null, right: null };
    swipeHintEl.hidden = !(swipeConfig.left || swipeConfig.right);

    presentationHud = Boolean(config.presentation_hud);
    touchpadMode = Boolean(config.touchpad_mode);
    previewEnabled = Boolean(config.enable_preview);

    let savedScroll = null;
    try {
      savedScroll = localStorage.getItem(SCROLL_PREF_KEY);
    } catch (_) {}
    setScrollMode(savedScroll || config.scroll_mode || "natural", { persist: false });

    presenterBar.hidden = !presentationHud;
    previewToggleBtn.hidden = !(presentationHud && previewEnabled);
    kbdToggleBtn.hidden = !touchpadMode;
    if (!touchpadMode) {
      kbdDrawer.hidden = true;
      kbdToggleBtn.setAttribute("aria-pressed", "false");
    }
    isCurrentAdmin = Boolean(config.is_admin);
    adminMode = config.admin_mode || "first";
    debugBtn.hidden = !isCurrentAdmin;
    adminPage.hidden = true;
    controlsEl.hidden = false;
    touchpadPanel.hidden = !touchpadMode;
    controlsEl.classList.toggle("compact-footer", touchpadMode);
    updatePreviewVisibility();

    controlsEl.innerHTML = "";
    controlsEl.dataset.profile = config.profile || "";
    const actions = Array.isArray(config.actions) ? config.actions : [];

    const large = actions.filter((a) => a.size === "large");
    const normal = actions.filter((a) => !a.size || a.size === "normal");
    const compact = actions.filter((a) => a.size === "compact");

    if (large.length > 0) {
      const largeWrap = document.createElement("div");
      largeWrap.className = "section-large";
      large.forEach((a) => largeWrap.appendChild(makeButton(a)));
      controlsEl.appendChild(largeWrap);
    }

    if (normal.length > 0) {
      const normalWrap = document.createElement("div");
      normalWrap.className = "section-grid section-normal";
      normal.forEach((a) => normalWrap.appendChild(makeButton(a)));
      controlsEl.appendChild(normalWrap);
    }

    if (compact.length > 0) {
      const compactWrap = document.createElement("div");
      compactWrap.className = "section-grid section-compact";
      compact.forEach((a) => compactWrap.appendChild(makeButton(a)));
      controlsEl.appendChild(compactWrap);
    }
  }

  function setupTouchpad() {
    let activeFingers = 0;
    let maxFingers = 0;
    let primaryTouchId = null;
    let startTime = 0;
    let movedTotal = 0;
    let lastX = 0;
    let lastY = 0;
    let accumDx = 0;
    let accumDy = 0;
    let scrollAccum = 0;
    let rafScheduled = false;
    let moveInFlight = false;
    let scrollInFlight = false;

    function resetTouchState() {
      activeFingers = 0;
      maxFingers = 0;
      primaryTouchId = null;
      movedTotal = 0;
      accumDx = 0;
      accumDy = 0;
      scrollAccum = 0;
    }

    async function drainMove() {
      if (moveInFlight) {
        return;
      }
      moveInFlight = true;
      try {
        while (Math.round(accumDx) !== 0 || Math.round(accumDy) !== 0) {
          const dx = Math.round(accumDx);
          const dy = Math.round(accumDy);
          accumDx -= dx;
          accumDy -= dy;
          await postMouse("move", { dx, dy });
        }
      } finally {
        moveInFlight = false;
      }
    }

    async function drainScroll() {
      if (scrollInFlight) {
        return;
      }
      scrollInFlight = true;
      try {
        while (Math.trunc(scrollAccum) !== 0) {
          const scrollSteps = Math.trunc(scrollAccum);
          scrollAccum -= scrollSteps;
          await postMouse("scroll", { dy: scrollSteps });
        }
      } finally {
        scrollInFlight = false;
      }
    }

    function flushDeltas() {
      rafScheduled = false;
      const moveDx = Math.round(accumDx);
      const moveDy = Math.round(accumDy);
      if (moveDx !== 0 || moveDy !== 0) {
        if (controlWs && controlWs.readyState === WebSocket.OPEN) {
          if (sendWs({ t: "m", dx: moveDx, dy: moveDy })) {
            accumDx -= moveDx;
            accumDy -= moveDy;
          } else {
            scheduleFlush();
          }
        } else {
          drainMove();
        }
      }

      const scrollSteps = Math.trunc(scrollAccum);
      if (scrollSteps !== 0) {
        if (controlWs && controlWs.readyState === WebSocket.OPEN) {
          if (sendWs({ t: "s", dy: scrollSteps })) {
            scrollAccum -= scrollSteps;
          } else {
            scheduleFlush();
          }
        } else {
          drainScroll();
        }
      }
    }

    function scheduleFlush() {
      if (!rafScheduled) {
        rafScheduled = true;
        requestAnimationFrame(flushDeltas);
      }
    }

    touchpadSurface.addEventListener(
      "touchstart",
      (e) => {
        e.preventDefault();
        activeFingers = e.touches.length;
        maxFingers = Math.max(maxFingers, activeFingers);
        if (activeFingers === 1) {
          startTime = Date.now();
          movedTotal = 0;
        }
        primaryTouchId = e.touches[0].identifier;
        lastX = e.touches[0].clientX;
        lastY = e.touches[0].clientY;
      },
      { passive: false }
    );

    touchpadSurface.addEventListener(
      "touchmove",
      (e) => {
        e.preventDefault();
        if (e.touches.length === 0) {
          return;
        }
        const t = e.touches[0];
        if (t.identifier !== primaryTouchId) {
          primaryTouchId = t.identifier;
          lastX = t.clientX;
          lastY = t.clientY;
          return;
        }
        const curX = t.clientX;
        const curY = t.clientY;
        const rawDx = curX - lastX;
        const rawDy = curY - lastY;
        lastX = curX;
        lastY = curY;
        movedTotal += Math.hypot(rawDx, rawDy);

        const speed = Number.parseFloat(touchpadSpeedInput.value) || 1.5;
        if (e.touches.length >= 2) {
          const dir = scrollMode === "natural" ? 1 : -1;
          scrollAccum += ((rawDy * dir) / 14) * speed;
        } else {
          accumDx += rawDx * speed;
          accumDy += rawDy * speed;
        }
        scheduleFlush();
      },
      { passive: false }
    );

    touchpadSurface.addEventListener(
      "touchend",
      (e) => {
        e.preventDefault();
        if (e.touches.length === 0) {
          const elapsed = Date.now() - startTime;
          if (elapsed < 260 && movedTotal < 12) {
            haptic();
            postMouse("click", { button: maxFingers >= 2 ? "right" : "left" });
          }
          activeFingers = 0;
          maxFingers = 0;
          primaryTouchId = null;
        } else {
          primaryTouchId = e.touches[0].identifier;
          lastX = e.touches[0].clientX;
          lastY = e.touches[0].clientY;
        }
      },
      { passive: false }
    );

    touchpadSurface.addEventListener("touchcancel", resetTouchState);
    window.addEventListener("blur", resetTouchState);

    mouseLeftBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "left" });
    });
    mouseMidBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "middle" });
    });
    mouseRightBtn.addEventListener("click", () => {
      haptic();
      postMouse("click", { button: "right" });
    });
    touchpadSpeedInput.addEventListener("input", () => {
      touchpadSpeedVal.textContent = `${touchpadSpeedInput.value}x`;
    });
    scrollNaturalBtn.addEventListener("click", () => setScrollMode("natural"));
    scrollRegularBtn.addEventListener("click", () => setScrollMode("regular"));

    let lastKbdVal = "";
    let isComposing = false;
    let lastEmptyBkspAt = 0;
    let kbdQueue = Promise.resolve();

    function postKeyboard(endpoint, payload) {
      kbdQueue = kbdQueue.then(async () => {
        const wsMsg =
          endpoint === "type"
            ? { t: "kt", text: payload.text }
            : { t: "kk", keys: payload.keys };
        if (sendWs(wsMsg)) {
          setStatus("connected");
          return;
        }
        try {
          const resp = await fetch(`${basePath}/api/keyboard/${endpoint}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          if (!resp.ok) {
            const data = await resp.json().catch(() => ({}));
            setStatus("error");
            showToast(data.error || `HTTP ${resp.status}`);
            return;
          }
          setStatus("connected");
        } catch (_) {
          setStatus("error");
          showToast("Connection lost");
        }
      });
    }

    function sendKeyCombo(keys) {
      haptic();
      postKeyboard("key", { keys });
    }

    function flushKbdDiff() {
      const nextVal = kbdInput.value;
      if (nextVal === lastKbdVal) {
        return;
      }
      const prevChars = Array.from(lastKbdVal);
      const nextChars = Array.from(nextVal);
      let p = 0;
      const minLen = Math.min(prevChars.length, nextChars.length);
      while (p < minLen && prevChars[p] === nextChars[p]) {
        p += 1;
      }
      const deleted = prevChars.length - p;
      const added = nextChars.slice(p).join("");
      lastKbdVal = nextVal;
      for (let i = 0; i < deleted; i += 1) {
        postKeyboard("key", { keys: ["backspace"] });
      }
      if (added) {
        postKeyboard("type", { text: added });
      }
      if (nextChars.length > 48 && !isComposing) {
        kbdInput.value = "";
        lastKbdVal = "";
      }
    }

    function setKeyboardOpen(open) {
      kbdDrawer.hidden = !open;
      kbdToggleBtn.classList.toggle("active", open);
      kbdToggleBtn.setAttribute("aria-pressed", String(open));
      if (open) {
        kbdInput.focus();
      } else {
        kbdInput.blur();
      }
    }

    kbdToggleBtn.addEventListener("click", () => {
      setKeyboardOpen(kbdDrawer.hidden);
    });
    kbdCloseBtn.addEventListener("click", () => setKeyboardOpen(false));
    kbdBkspBtn.addEventListener("click", () => {
      if (kbdInput.value.length > 0) {
        kbdInput.value = kbdInput.value.slice(0, -1);
        flushKbdDiff();
      } else {
        sendKeyCombo(["backspace"]);
      }
      kbdInput.focus();
    });
    kbdEnterBtn.addEventListener("click", () => {
      flushKbdDiff();
      sendKeyCombo(["enter"]);
      kbdInput.value = "";
      lastKbdVal = "";
      kbdInput.focus();
    });

    kbdInput.addEventListener("compositionstart", () => {
      isComposing = true;
    });
    kbdInput.addEventListener("compositionend", () => {
      isComposing = false;
      flushKbdDiff();
    });
    kbdInput.addEventListener("input", () => {
      if (!isComposing) {
        flushKbdDiff();
      }
    });
    kbdInput.addEventListener("beforeinput", (e) => {
      if (e.inputType === "deleteContentBackward" && kbdInput.value === "") {
        const now = Date.now();
        if (now - lastEmptyBkspAt > 40) {
          lastEmptyBkspAt = now;
          sendKeyCombo(["backspace"]);
        }
      }
    });
    kbdInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        flushKbdDiff();
        sendKeyCombo(["enter"]);
        kbdInput.value = "";
        lastKbdVal = "";
      } else if (e.key === "Backspace" && kbdInput.value === "") {
        e.preventDefault();
        const now = Date.now();
        if (now - lastEmptyBkspAt > 40) {
          lastEmptyBkspAt = now;
          sendKeyCombo(["backspace"]);
        }
      } else if (e.key === "Tab") {
        e.preventDefault();
        sendKeyCombo(["tab"]);
      } else if (e.key === "Escape") {
        e.preventDefault();
        setKeyboardOpen(false);
      }
    });

    kbdDrawer.querySelectorAll("[data-kbd-keys]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const raw = chip.getAttribute("data-kbd-keys") || "";
        const keys = raw.split(",").filter(Boolean);
        if (keys.length > 0) {
          sendKeyCombo(keys);
        }
      });
    });
  }

  async function requestWakeLock() {
    if (navigator.wakeLock && typeof navigator.wakeLock.request === "function") {
      try {
        await navigator.wakeLock.request("screen");
      } catch (_) {}
    }
  }

  async function refreshHealth() {
    try {
      const resp = await fetch(`${basePath}/api/health`);
      setStatus(resp.ok ? "connected" : "error");
    } catch (_) {
      setStatus("error");
    }
  }

  function connectEvents() {
    if (!presentationHud) {
      return;
    }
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
            if (data.preview_source === "deck" && data.thumbs_ready && data.current_slide) {
              loadPreviewFrame(data.preview_version, { deckSlide: data.current_slide });
            }
            fetchState();
          }
          setStatus("connected");
        } catch (_) {}
      });
      es.addEventListener("preview", (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (latestState && latestState.preview_source === "deck" && latestState.thumbs_ready) {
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

    // Legacy fallback if EventSource is unavailable
    fetchState();
    fallbackPollTimer = setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchState();
      }
    }, 3000);
  }

  async function init() {
    setupTouchpad();
    try {
      const resp = await fetch(`${basePath}/api/config`);
      if (!resp.ok) {
        throw new Error(`Config load failed (${resp.status})`);
      }
      const config = await resp.json();
      if (isAdminRoute) {
        renderAdminRoute(config);
        setStatus("connected");
      } else {
        renderControls(config);
        setStatus("connected");
        connectEvents();
        connectControlSocket();
      }
    } catch (err) {
      setStatus("error");
      showToast(err.message || "Failed to connect");
    }

    requestWakeLock();
  }

  previewToggleBtn.addEventListener("click", () => {
    previewVisible = !previewVisible;
    updatePreviewVisibility();
  });

  previewRefreshBtn.addEventListener("click", () => {
    loadPreviewFrame(undefined, { force: true });
  });

  slidesOpenBtn.addEventListener("click", () => {
    openSlidesModal(slidesOpenBtn);
  });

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

  debugBtn.addEventListener("click", () => {
    adminOpenFullLink.hidden = false;
    adminOpenFullLink.href = `${basePath}/admin`;
    mountAdminPanel(adminModalHost);
    openModal(debugModal, debugBtn);
    loadDebugInfo({ includeLogs: true });
    startAdminPolling();
  });
  debugRefreshBtn.addEventListener("click", () => loadDebugInfo({ includeLogs: true }));

  adminConsolePanel.querySelectorAll("[data-admin-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-admin-tab");
      if (tab) {
        setAdminTab(tab);
      }
    });
  });

  adminLogLevelEl.addEventListener("change", () => loadAdminLogs({ reset: true }));
  adminLogsClearBtn.addEventListener("click", async () => {
    try {
      const resp = await fetch(`${basePath}/api/admin/logs/clear`, { method: "POST" });
      if (resp.ok) {
        adminLastLogSeq = 0;
        adminLogsFeedEl.textContent = "Logs cleared.";
      }
    } catch (_) {
      showToast("Failed to clear logs");
    }
  });

  adminLoginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    adminLoginError.hidden = true;
    try {
      const resp = await fetch(`${basePath}/api/admin/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: adminPassInput.value }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        adminLoginError.textContent = data.error || `HTTP ${resp.status}`;
        adminLoginError.hidden = false;
        return;
      }
      adminPassInput.value = "";
      const cfgResp = await fetch(`${basePath}/api/config`);
      if (cfgResp.ok) {
        renderAdminRoute(await cfgResp.json());
      }
    } catch (_) {
      adminLoginError.textContent = "Connection lost";
      adminLoginError.hidden = false;
    }
  });

  adminLogoutBtn.addEventListener("click", async () => {
    try {
      await fetch(`${basePath}/api/admin/logout`, { method: "POST" });
    } catch (_) {}
    stopAdminPolling();
    const cfgResp = await fetch(`${basePath}/api/config`);
    if (cfgResp.ok) {
      renderAdminRoute(await cfgResp.json());
    }
  });

  document.querySelectorAll("[data-close]").forEach((el) => {
    el.addEventListener("click", () => {
      const targetId = el.getAttribute("data-close");
      const target = targetId ? document.getElementById(targetId) : null;
      if (target) {
        closeModal(target);
      }
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      requestWakeLock();
      refreshHealth();
      connectControlSocket();
      if (presentationHud) {
        fetchState();
      }
    }
  });

  document.addEventListener(
    "touchstart",
    (e) => {
      if (touchpadMode || !slidesModal.hidden || !debugModal.hidden) {
        return;
      }
      if (e.touches.length === 1) {
        touchStartX = e.touches[0].clientX;
        touchStartY = e.touches[0].clientY;
      }
    },
    { passive: true }
  );

  document.addEventListener(
    "touchmove",
    (e) => {
      if (touchpadMode || touchStartY === null || e.touches.length !== 1) {
        return;
      }
      if (!slidesModal.hidden || !debugModal.hidden) {
        return;
      }
      // Prevent mobile pull-to-refresh reload while swiping vertically on a fixed remote screen.
      if (document.documentElement.scrollHeight <= window.innerHeight + 2) {
        e.preventDefault();
      }
    },
    { passive: false }
  );

  document.addEventListener(
    "touchend",
    (e) => {
      if (touchpadMode || touchStartX === null || touchStartY === null || e.changedTouches.length !== 1) {
        return;
      }
      const dx = e.changedTouches[0].clientX - touchStartX;
      const dy = e.changedTouches[0].clientY - touchStartY;
      touchStartX = null;
      touchStartY = null;

      if (Math.abs(dx) > 65 && Math.abs(dx) > Math.abs(dy) * 1.6) {
        const targetAction = dx < 0 ? swipeConfig.left : swipeConfig.right;
        if (targetAction) {
          lastSwipeAt = Date.now();
          const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(targetAction)}"]`);
          triggerAction(targetAction, btn);
        }
      } else if (presentationHud && dy < -70 && Math.abs(dy) > Math.abs(dx) * 1.6) {
        lastSwipeAt = Date.now();
        haptic();
        openSlidesModal(slidesOpenBtn);
      }
    },
    { passive: true }
  );

  document.addEventListener("touchcancel", () => {
    touchStartX = null;
    touchStartY = null;
  });

  document.addEventListener("keydown", (e) => {
    const activeModal =
      !slidesModal.hidden && !slidesModal.classList.contains("is-closing")
        ? slidesModal
        : !debugModal.hidden && !debugModal.classList.contains("is-closing")
          ? debugModal
          : null;
    if (activeModal) {
      if (e.key === "Escape") {
        closeModal(activeModal);
        return;
      }
      if (e.key === "Tab") {
        const focusables = Array.from(
          activeModal.querySelectorAll(
            '.modal-sheet button:not([disabled]), .modal-sheet input:not([disabled]), .modal-sheet select:not([disabled]), .modal-sheet summary, .modal-sheet [tabindex]:not([tabindex="-1"])'
          )
        ).filter((el) => el.offsetParent !== null);
        if (focusables.length > 0) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (e.shiftKey && (document.activeElement === first || !activeModal.contains(document.activeElement))) {
            e.preventDefault();
            last.focus();
          } else if (!e.shiftKey && document.activeElement === last) {
            e.preventDefault();
            first.focus();
          }
        }
      }
      return;
    }
    if (e.key === "ArrowLeft" && swipeConfig.right) {
      const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(swipeConfig.right)}"]`);
      triggerAction(swipeConfig.right, btn);
    } else if (e.key === "ArrowRight" && swipeConfig.left) {
      const btn = controlsEl.querySelector(`[data-action-id="${CSS.escape(swipeConfig.left)}"]`);
      triggerAction(swipeConfig.left, btn);
    }
  });

  init();
})();
