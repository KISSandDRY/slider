// Shared DOM construction, accessible tablist keyboard, modal state, and resilient storage helpers

export function el(tag, props = null, ...children) {
  const node = document.createElement(tag);
  if (props) {
    if (props.id) node.id = props.id;
    if (props.className) node.className = props.className;
    if (props.text !== undefined) node.textContent = String(props.text);
    if (props.type) node.type = props.type;
    if (props.title) node.title = props.title;
    if (props.hidden !== undefined) node.hidden = Boolean(props.hidden);
    if (props.disabled !== undefined) node.disabled = Boolean(props.disabled);
    if (props.value !== undefined) node.value = String(props.value);
    if (props.dataset) {
      for (const [key, val] of Object.entries(props.dataset)) {
        if (val !== undefined && val !== null) {
          node.dataset[key] = String(val);
        }
      }
    }
    if (props.attrs) {
      for (const [key, val] of Object.entries(props.attrs)) {
        if (val !== undefined && val !== null) {
          node.setAttribute(key, String(val));
        }
      }
    }
    if (props.on) {
      for (const [evt, handler] of Object.entries(props.on)) {
        if (typeof handler === "function") {
          node.addEventListener(evt, handler);
        }
      }
    }
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) {
      continue;
    }
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

export function isModalVisible(modalEl) {
  return Boolean(
    modalEl &&
      !modalEl.hidden &&
      !(
        modalEl.classList &&
        typeof modalEl.classList.contains === "function" &&
        modalEl.classList.contains("is-closing")
      )
  );
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), a[href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export function getFocusableElements(container) {
  if (!container || typeof container.querySelectorAll !== "function") {
    return [];
  }
  return Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR)).filter((node) => {
    if (node.hidden || node.disabled) {
      return false;
    }
    if (node.offsetParent === null) {
      return false;
    }
    if (typeof node.closest === "function" && node.closest("[hidden], [inert]")) {
      return false;
    }
    return true;
  });
}

export function syncRovingTabindex(buttons, activeBtn) {
  Array.from(buttons || []).forEach((btn) => {
    btn.tabIndex = btn === activeBtn ? 0 : -1;
  });
}

export function bindTablistKeyboard(buttons, onSelect) {
  const list = Array.from(buttons || []);
  list.forEach((btn, idx) => {
    btn.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
        return;
      }
      e.preventDefault();
      let nextIdx = idx;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % list.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + list.length) % list.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = list.length - 1;
      const targetBtn = list[nextIdx];
      if (targetBtn) {
        onSelect(targetBtn);
        if (typeof targetBtn.focus === "function") {
          targetBtn.focus();
        }
      }
    });
  });
}

export function bindSearchClear(inputEl, clearBtnEl, onClear) {
  if (!inputEl || !clearBtnEl) {
    return () => {};
  }
  const sync = () => {
    clearBtnEl.hidden = !(inputEl.value && inputEl.value.length > 0);
  };
  inputEl.addEventListener("input", sync);
  clearBtnEl.addEventListener("click", () => {
    if (!inputEl.value) {
      sync();
      return;
    }
    inputEl.value = "";
    sync();
    if (typeof onClear === "function") {
      onClear();
    }
    if (typeof inputEl.focus === "function") {
      inputEl.focus();
    }
  });
  sync();
  return sync;
}

export function safeStorageGet(storage, key, fallback = null) {
  try {
    if (storage && typeof storage.getItem === "function") {
      const val = storage.getItem(key);
      return val === null ? fallback : val;
    }
  } catch (_) {}
  return fallback;
}

export function safeStorageSet(storage, key, value) {
  try {
    if (storage && typeof storage.setItem === "function") {
      storage.setItem(key, String(value));
    }
  } catch (_) {}
}

export function safeStorageRemove(storage, key) {
  try {
    if (storage && typeof storage.removeItem === "function") {
      storage.removeItem(key);
    }
  } catch (_) {}
}

let activePortalSelectClose = null;

export function closeActivePortalSelect() {
  if (typeof activePortalSelectClose === "function") {
    activePortalSelectClose();
  }
}

function buildChevronSpan() {
  const chevronSpan = document.createElement("span");
  chevronSpan.className = "custom-select-chevron";
  chevronSpan.setAttribute("aria-hidden", "true");
  if (typeof document.createElementNS === "function") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.4");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    const poly = document.createElementNS(ns, "polyline");
    poly.setAttribute("points", "6 9 12 15 18 9");
    svg.appendChild(poly);
    chevronSpan.appendChild(svg);
  } else {
    chevronSpan.textContent = "▾";
  }
  return chevronSpan;
}

export function createAnimatedDropdownMenu({ label, btnClass = "", items = [], ariaLabel = "" }) {
  const wrap = document.createElement("div");
  wrap.className = "custom-select-wrap client-menu-wrap";

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = `custom-select-trigger client-menu-trigger ${btnClass}`.trim();
  trigger.setAttribute("aria-haspopup", "menu");
  trigger.setAttribute("aria-expanded", "false");
  if (ariaLabel) {
    trigger.setAttribute("aria-label", ariaLabel);
  }
  const labelSpan = document.createElement("span");
  labelSpan.className = "custom-select-label";
  labelSpan.textContent = label;
  trigger.append(labelSpan, buildChevronSpan());
  wrap.appendChild(trigger);

  const menu = document.createElement("div");
  menu.className = "custom-select-menu";
  menu.setAttribute("role", "menu");
  menu.hidden = true;

  let isOpen = false;

  function positionMenu() {
    if (!isOpen || typeof trigger.getBoundingClientRect !== "function") {
      return;
    }
    if (trigger.isConnected === false) {
      close();
      return;
    }
    const rect = trigger.getBoundingClientRect();
    const vw = typeof window !== "undefined" ? window.innerWidth || 360 : 360;
    const vh = typeof window !== "undefined" ? window.innerHeight || 640 : 640;
    const pad = 8;
    menu.style.minWidth = `${Math.max(152, Math.round(rect.width))}px`;
    menu.style.maxWidth = `${Math.max(180, vw - pad * 2)}px`;
    menu.style.maxHeight = "";
    const menuRect = menu.getBoundingClientRect();
    const naturalH = Math.max(menuRect.height || 0, menu.scrollHeight || 0, 96);
    const spaceBelow = Math.max(0, vh - rect.bottom - pad - 4);
    const spaceAbove = Math.max(0, rect.top - pad - 4);
    const openUp = spaceBelow < Math.min(260, naturalH) && spaceAbove > spaceBelow;
    const maxH = Math.max(96, Math.min(260, openUp ? spaceAbove : spaceBelow));
    const renderedH = Math.min(naturalH, maxH);
    menu.style.maxHeight = `${Math.round(maxH)}px`;
    menu.classList.toggle("is-open-up", openUp);
    const top = openUp
      ? Math.max(pad, rect.top - renderedH - 4)
      : Math.min(vh - pad - renderedH, rect.bottom + 4);
    const measuredW = Math.max(rect.width, menuRect.width || 160);
    const left = Math.max(pad, Math.min(rect.left, vw - measuredW - pad));
    menu.style.top = `${Math.round(top)}px`;
    menu.style.left = `${Math.round(left)}px`;
  }

  function close({ restoreFocus = false } = {}) {
    if (!isOpen) {
      return;
    }
    isOpen = false;
    menu.classList.remove("is-open");
    menu.hidden = true;
    if (menu.parentNode) {
      menu.parentNode.removeChild(menu);
    }
    trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", onDocPointerDown, true);
    document.removeEventListener("keydown", onDocKeyDown, true);
    if (typeof window !== "undefined") {
      window.removeEventListener("resize", positionMenu);
      window.removeEventListener("scroll", positionMenu, true);
    }
    if (activePortalSelectClose === close) {
      activePortalSelectClose = null;
    }
    if (restoreFocus && typeof trigger.focus === "function") {
      trigger.focus();
    }
  }

  function onDocPointerDown(e) {
    if (trigger.contains(e.target) || menu.contains(e.target)) {
      return;
    }
    close();
  }

  function onDocKeyDown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close({ restoreFocus: true });
    }
  }

  function renderItems() {
    const frag = document.createDocumentFragment();
    for (const item of items) {
      const mi = document.createElement("button");
      mi.type = "button";
      mi.className = `custom-select-option${item.tone ? ` is-${item.tone}` : ""}`;
      mi.setAttribute("role", "menuitem");
      mi.textContent = item.label;
      mi.disabled = Boolean(item.disabled);
      if (item.title) {
        mi.title = item.title;
      }
      mi.addEventListener("click", (ev) => {
        ev.stopPropagation();
        close({ restoreFocus: true });
        if (typeof item.onClick === "function") {
          item.onClick(trigger);
        }
      });
      frag.appendChild(mi);
    }
    menu.replaceChildren(frag);
  }

  function open() {
    if (isOpen || trigger.disabled || !document.body) {
      return;
    }
    if (activePortalSelectClose && activePortalSelectClose !== close) {
      activePortalSelectClose();
    }
    renderItems();
    isOpen = true;
    activePortalSelectClose = close;
    menu.hidden = false;
    menu.classList.remove("is-open");
    document.body.appendChild(menu);
    trigger.setAttribute("aria-expanded", "true");
    positionMenu();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        if (isOpen) {
          menu.classList.add("is-open");
        }
      });
    } else {
      menu.classList.add("is-open");
    }
    document.addEventListener("pointerdown", onDocPointerDown, true);
    document.addEventListener("keydown", onDocKeyDown, true);
    if (typeof window !== "undefined") {
      window.addEventListener("resize", positionMenu);
      window.addEventListener("scroll", positionMenu, true);
    }
  }

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (isOpen) {
      close();
    } else {
      open();
    }
  });

  return wrap;
}

export function enhanceSelectDropdown(selectEl) {
  if (!selectEl || typeof document === "undefined" || !document.body) {
    return { sync() {} };
  }
  if (selectEl._customSelectApi) {
    selectEl._customSelectApi.sync();
    return selectEl._customSelectApi;
  }

  const wrap = document.createElement("div");
  wrap.className = "custom-select-wrap";
  const parent = selectEl.parentNode;
  if (!parent) {
    return { sync() {} };
  }
  parent.insertBefore(wrap, selectEl);
  selectEl.classList.add("custom-select-native");
  selectEl.tabIndex = -1;
  selectEl.setAttribute("aria-hidden", "true");
  wrap.appendChild(selectEl);

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "custom-select-trigger";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const ariaLabel = selectEl.getAttribute("aria-label");
  if (ariaLabel) {
    trigger.setAttribute("aria-label", ariaLabel);
  }
  const labelSpan = document.createElement("span");
  labelSpan.className = "custom-select-label";
  const chevronSpan = buildChevronSpan();
  trigger.append(labelSpan, chevronSpan);
  wrap.appendChild(trigger);

  const menu = document.createElement("div");
  menu.className = "custom-select-menu";
  menu.setAttribute("role", "listbox");
  menu.hidden = true;
  if (ariaLabel) {
    menu.setAttribute("aria-label", ariaLabel);
  }

  let isOpen = false;
  let highlightedIdx = -1;

  function getOptions() {
    return Array.from(selectEl.options || []);
  }

  function syncLabel() {
    const opts = getOptions();
    const selected = opts.find((o) => o.value === selectEl.value) || opts[0];
    labelSpan.textContent = selected ? selected.textContent : "";
    trigger.disabled = Boolean(selectEl.disabled);
  }

  function positionMenu() {
    if (!isOpen || typeof trigger.getBoundingClientRect !== "function") {
      return;
    }
    if (trigger.isConnected === false) {
      close();
      return;
    }
    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth || 360;
    const vh = window.innerHeight || 640;
    const pad = 8;
    menu.style.minWidth = `${Math.round(rect.width)}px`;
    menu.style.maxWidth = `${Math.max(180, vw - pad * 2)}px`;
    menu.style.maxHeight = "";
    const menuRect = menu.getBoundingClientRect();
    const naturalH = Math.max(menuRect.height || 0, menu.scrollHeight || 0, 120);
    const spaceBelow = Math.max(0, vh - rect.bottom - pad - 4);
    const spaceAbove = Math.max(0, rect.top - pad - 4);
    const neededH = Math.min(280, naturalH);
    const openUp = spaceBelow < neededH && spaceAbove > spaceBelow;
    const maxH = Math.max(96, Math.min(280, openUp ? spaceAbove : spaceBelow));
    const renderedH = Math.min(naturalH, maxH);
    menu.style.maxHeight = `${Math.round(maxH)}px`;
    menu.classList.toggle("is-open-up", openUp);
    const top = openUp
      ? Math.max(pad, rect.top - renderedH - 4)
      : Math.min(vh - pad - renderedH, rect.bottom + 4);
    const measuredW = Math.max(rect.width, menuRect.width || rect.width);
    const left = Math.max(pad, Math.min(rect.left, vw - measuredW - pad));
    menu.style.top = `${Math.round(top)}px`;
    menu.style.left = `${Math.round(left)}px`;
  }

  function close({ restoreFocus = false } = {}) {
    if (!isOpen) {
      return;
    }
    isOpen = false;
    menu.hidden = true;
    menu.classList.remove("is-open");
    if (menu.parentNode) {
      menu.parentNode.removeChild(menu);
    }
    trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", onDocPointerDown, true);
    window.removeEventListener("resize", positionMenu);
    window.removeEventListener("scroll", positionMenu, true);
    if (activePortalSelectClose === close) {
      activePortalSelectClose = null;
    }
    if (restoreFocus && typeof trigger.focus === "function") {
      trigger.focus();
    }
  }

  function onDocPointerDown(e) {
    if (trigger.contains(e.target) || menu.contains(e.target)) {
      return;
    }
    close();
  }

  function selectIndex(idx) {
    const opts = getOptions();
    const opt = opts[idx];
    if (!opt || opt.disabled) {
      return;
    }
    const changed = selectEl.value !== opt.value;
    selectEl.value = opt.value;
    syncLabel();
    close({ restoreFocus: true });
    if (changed) {
      selectEl.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  function renderMenuOptions() {
    const opts = getOptions();
    const frag = document.createDocumentFragment();
    highlightedIdx = Math.max(0, opts.findIndex((o) => o.value === selectEl.value));
    opts.forEach((opt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `custom-select-option${opt.value === selectEl.value ? " is-selected" : ""}`;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(opt.value === selectEl.value));
      btn.disabled = Boolean(opt.disabled);
      btn.textContent = opt.textContent || "";
      btn.dataset.idx = String(idx);
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectIndex(idx);
      });
      frag.appendChild(btn);
    });
    menu.replaceChildren(frag);
  }

  function open() {
    if (isOpen || selectEl.disabled) {
      return;
    }
    if (activePortalSelectClose && activePortalSelectClose !== close) {
      activePortalSelectClose();
    }
    renderMenuOptions();
    isOpen = true;
    activePortalSelectClose = close;
    menu.hidden = false;
    menu.classList.remove("is-open");
    document.body.appendChild(menu);
    trigger.setAttribute("aria-expanded", "true");
    positionMenu();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        if (isOpen) {
          menu.classList.add("is-open");
        }
      });
    } else {
      menu.classList.add("is-open");
    }
    document.addEventListener("pointerdown", onDocPointerDown, true);
    window.addEventListener("resize", positionMenu);
    window.addEventListener("scroll", positionMenu, true);
  }

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (isOpen) {
      close();
    } else {
      open();
    }
  });

  trigger.addEventListener("keydown", (e) => {
    const opts = getOptions();
    if (!opts.length) {
      return;
    }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!isOpen) {
        open();
      } else {
        highlightedIdx = (highlightedIdx + (e.key === "ArrowDown" ? 1 : -1) + opts.length) % opts.length;
        const buttons = menu.querySelectorAll(".custom-select-option");
        buttons.forEach((b, i) => b.classList.toggle("is-highlighted", i === highlightedIdx));
        if (buttons[highlightedIdx] && typeof buttons[highlightedIdx].scrollIntoView === "function") {
          buttons[highlightedIdx].scrollIntoView({ block: "nearest" });
        }
      }
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (isOpen) {
        selectIndex(highlightedIdx >= 0 ? highlightedIdx : 0);
      } else {
        open();
      }
    } else if (e.key === "Escape" && isOpen) {
      e.preventDefault();
      e.stopPropagation();
      close({ restoreFocus: true });
    }
  });

  selectEl.addEventListener("change", syncLabel);
  syncLabel();

  const api = {
    sync() {
      syncLabel();
      if (isOpen) {
        renderMenuOptions();
        positionMenu();
      }
    },
    close,
  };
  selectEl._customSelectApi = api;
  return api;
}

export function attachSheetSwipeToClose(
  modalEl,
  { direction = "down", onClose, scrollSelector = null, ignoreSelector = null } = {}
) {
  if (!modalEl || typeof modalEl.querySelector !== "function") {
    return;
  }
  const sheet = modalEl.querySelector(".modal-sheet");
  const backdrop = modalEl.querySelector(".modal-backdrop");
  if (!sheet) {
    return;
  }
  const isUp = direction === "up";
  let startX = 0;
  let startY = 0;
  let startAt = 0;
  let activePointerId = null;
  let activeTouchId = null;
  let lastTouchAt = 0;
  let tracking = false;
  let lockedAxis = null;
  let lastDelta = 0;

  function canStartOnTarget(target, { isMouse = false } = {}) {
    if (!isModalVisible(modalEl)) {
      return false;
    }
    if (target && typeof target.closest === "function") {
      if (isMouse && !target.closest(".drawer-handle, .modal-header")) {
        return false;
      }
      if (target.closest("button, a, input, select, textarea")) {
        return false;
      }
      if (ignoreSelector && target.closest(ignoreSelector)) {
        return false;
      }
      if (scrollSelector) {
        const scroller = target.closest(scrollSelector);
        if (scroller && !isUp && scroller.scrollTop > 2) {
          return false;
        }
      }
    }
    return true;
  }

  function applyMove(clientX, clientY, e) {
    const dx = clientX - startX;
    const dy = clientY - startY;
    if (!lockedAxis) {
      if (Math.hypot(dx, dy) < 10) {
        return;
      }
      lockedAxis = Math.abs(dy) >= Math.abs(dx) ? "y" : "x";
      if (lockedAxis !== "y" || (isUp ? dy > 0 : dy < 0)) {
        tracking = false;
        activePointerId = null;
        activeTouchId = null;
        return;
      }
    }
    const dist = isUp ? Math.min(0, dy) : Math.max(0, dy);
    lastDelta = dist;
    sheet.style.transition = "none";
    sheet.style.transform = `translate3d(0, ${Math.round(dist)}px, 0)`;
    if (backdrop) {
      const progress = Math.min(1, Math.abs(dist) / 260);
      backdrop.style.transition = "none";
      backdrop.style.opacity = String(Math.max(0.12, 1 - progress * 0.78));
    }
    if (e.cancelable) {
      e.preventDefault();
    }
  }

  function finishDrag() {
    if (!tracking) {
      return;
    }
    if (activePointerId !== null && typeof sheet.releasePointerCapture === "function") {
      try {
        sheet.releasePointerCapture(activePointerId);
      } catch (_) {}
    }
    tracking = false;
    activePointerId = null;
    activeTouchId = null;
    const elapsed = Math.max(1, Date.now() - startAt);
    const velocity = Math.abs(lastDelta) / elapsed;
    const shouldDismiss = Math.abs(lastDelta) > 64 || (Math.abs(lastDelta) > 24 && velocity > 0.45);
    if (backdrop) {
      backdrop.style.transition = "";
      backdrop.style.opacity = "";
    }
    if (shouldDismiss && typeof onClose === "function") {
      onClose(modalEl, { fromDrag: true });
      return;
    }
    sheet.style.transition = "";
    sheet.style.transform = "";
  }

  // Touch events anywhere on the sheet (reliable over scrollable modal content)
  sheet.addEventListener(
    "touchstart",
    (e) => {
      if (!e.touches || e.touches.length !== 1 || activeTouchId !== null) {
        return;
      }
      if (!canStartOnTarget(e.target, { isMouse: false })) {
        tracking = false;
        return;
      }
      const touch = e.touches[0];
      lastTouchAt = Date.now();
      activeTouchId = touch.identifier;
      startX = touch.clientX;
      startY = touch.clientY;
      startAt = lastTouchAt;
      tracking = true;
      lockedAxis = null;
      lastDelta = 0;
    },
    { passive: true }
  );

  sheet.addEventListener(
    "touchmove",
    (e) => {
      if (!tracking || activeTouchId === null || !e.touches) {
        return;
      }
      const touch = Array.from(e.touches).find((t) => t.identifier === activeTouchId);
      if (!touch) {
        return;
      }
      applyMove(touch.clientX, touch.clientY, e);
    },
    { passive: false }
  );

  sheet.addEventListener(
    "touchend",
    (e) => {
      if (!tracking || activeTouchId === null) {
        return;
      }
      if (e.changedTouches && !Array.from(e.changedTouches).some((t) => t.identifier === activeTouchId)) {
        return;
      }
      lastTouchAt = Date.now();
      finishDrag();
    },
    { passive: true }
  );

  sheet.addEventListener(
    "touchcancel",
    () => {
      if (activeTouchId !== null) {
        lastTouchAt = Date.now();
        finishDrag();
      }
    },
    { passive: true }
  );

  // Desktop mouse drag on handle/header + PointerEvent fallback when no native touchstart is active
  sheet.addEventListener("pointerdown", (e) => {
    if (activeTouchId !== null || activePointerId !== null) {
      return;
    }
    const isMouse = e.pointerType === "mouse";
    if (!isMouse && Date.now() - lastTouchAt < 400) {
      return;
    }
    if (isMouse && e.button !== 0) {
      return;
    }
    if (!canStartOnTarget(e.target, { isMouse })) {
      tracking = false;
      return;
    }
    activePointerId = e.pointerId;
    startX = e.clientX;
    startY = e.clientY;
    startAt = Date.now();
    tracking = true;
    lockedAxis = null;
    lastDelta = 0;
    if (isMouse && typeof sheet.setPointerCapture === "function") {
      try {
        sheet.setPointerCapture(e.pointerId);
      } catch (_) {}
    }
  });

  sheet.addEventListener("pointermove", (e) => {
    if (!tracking || activePointerId === null || e.pointerId !== activePointerId) {
      return;
    }
    applyMove(e.clientX, e.clientY, e);
  });

  sheet.addEventListener("pointerup", (e) => {
    if (activePointerId !== null && e.pointerId === activePointerId) {
      finishDrag();
    }
  });

  sheet.addEventListener("pointercancel", (e) => {
    if (activePointerId !== null && e.pointerId === activePointerId) {
      finishDrag();
    }
  });
}

export function syncPreviewSurfaceBar() {
  if (typeof document === "undefined") {
    return;
  }
  const bar = document.getElementById("preview-surface-bar");
  if (!bar) {
    return;
  }
  const anyVisible = Array.from(bar.children || []).some((child) => !child.hidden);
  bar.hidden = !anyVisible;
}

export async function copyTextWithFallback(text) {
  const str = String(text ?? "");
  if (!str) {
    return false;
  }
  if (
    typeof navigator !== "undefined" &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === "function"
  ) {
    try {
      await navigator.clipboard.writeText(str);
      return true;
    } catch (_) {}
  }
  if (typeof document === "undefined" || !document.body) {
    return false;
  }
  const ta = document.createElement("textarea");
  ta.value = str;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-9999px";
  ta.style.left = "-9999px";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  try {
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, str.length);
    return Boolean(document.execCommand && document.execCommand("copy"));
  } catch (_) {
    return false;
  } finally {
    if (ta.parentNode) {
      ta.parentNode.removeChild(ta);
    }
  }
}

export function attachSegmentedIndicator(container) {
  if (!container || typeof document === "undefined" || container._segIndicatorAttached) {
    return () => {};
  }
  container._segIndicatorAttached = true;
  const pill = document.createElement("span");
  pill.className = "seg-indicator";
  pill.setAttribute("aria-hidden", "true");
  container.insertBefore(pill, container.firstChild);
  container.classList.add("has-indicator");

  let initialized = false;
  let rafId = 0;

  function update({ instant = false } = {}) {
    const active = container.querySelector(".seg-btn.active:not([hidden])");
    if (!active || active.offsetWidth <= 0 || active.offsetHeight <= 0) {
      pill.style.opacity = "0";
      initialized = false;
      return;
    }
    const x = active.offsetLeft;
    const y = active.offsetTop;
    const w = active.offsetWidth;
    const h = active.offsetHeight;
    if (instant || !initialized) {
      pill.style.transition = "none";
      pill.style.width = `${w}px`;
      pill.style.height = `${h}px`;
      pill.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      pill.style.opacity = "1";
      void pill.offsetWidth;
      pill.style.transition = "";
      initialized = true;
      return;
    }
    pill.style.width = `${w}px`;
    pill.style.height = `${h}px`;
    pill.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    pill.style.opacity = "1";
  }

  function scheduleUpdate(opts) {
    if (typeof requestAnimationFrame === "function") {
      if (typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafId);
      }
      rafId = requestAnimationFrame(() => update(opts));
    } else {
      update(opts);
    }
  }

  if (typeof MutationObserver === "function") {
    const mo = new MutationObserver(() => scheduleUpdate());
    mo.observe(container, {
      subtree: true,
      attributes: true,
      attributeFilter: ["class", "hidden"],
      childList: true,
    });
  }
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => scheduleUpdate({ instant: !initialized }));
    ro.observe(container);
  }
  if (typeof window !== "undefined") {
    window.addEventListener("resize", () => scheduleUpdate({ instant: true }), { passive: true });
  }
  container._syncSegIndicator = scheduleUpdate;
  scheduleUpdate({ instant: true });
  return scheduleUpdate;
}

export function initSegmentedIndicators(root = typeof document !== "undefined" ? document : null) {
  if (!root || typeof root.querySelectorAll !== "function") {
    return () => {};
  }
  const syncAll = () => {
    root.querySelectorAll(".segmented").forEach((seg) => {
      if (!seg._segIndicatorAttached) {
        attachSegmentedIndicator(seg);
      } else if (typeof seg._syncSegIndicator === "function") {
        seg._syncSegIndicator();
      }
    });
  };
  syncAll();
  return syncAll;
}
