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
