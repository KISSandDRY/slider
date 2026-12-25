// Minimal zero-dependency DOM mock for running Slider frontend ES module tests under node --test.

class FakeClassList {
  constructor(owner) {
    this._owner = owner;
    this._set = new Set();
  }
  _syncFromString(str) {
    this._set = new Set(String(str || "").split(/\s+/).filter(Boolean));
  }
  _syncToString() {
    this._owner._className = Array.from(this._set).join(" ");
  }
  add(...names) {
    for (const n of names) {
      if (n) this._set.add(n);
    }
    this._syncToString();
  }
  remove(...names) {
    for (const n of names) {
      this._set.delete(n);
    }
    this._syncToString();
  }
  contains(name) {
    return this._set.has(name);
  }
  toggle(name, force) {
    const enable = force === undefined ? !this._set.has(name) : Boolean(force);
    if (enable) this._set.add(name);
    else this._set.delete(name);
    this._syncToString();
    return enable;
  }
}

export class FakeNode {
  constructor(tagName, id = "") {
    this.tagName = tagName;
    this.id = id;
    this._className = "";
    this.classList = new FakeClassList(this);
    this.dataset = {};
    this.attributes = {};
    this.style = {
      setProperty(k, v) {
        this[k] = String(v);
      },
    };
    this.childNodes = [];
    this.parentNode = null;
    this.hidden = false;
    this.disabled = false;
    this.required = false;
    this.inert = false;
    this.value = "";
    this.title = "";
    this.type = "";
    this.href = "";
    this.src = "";
    this.alt = "";
    this.scrollTop = 0;
    this.clientHeight = 100;
    this.offsetWidth = 320;
    this.offsetHeight = 400;
    this._listeners = new Map();
    this._textContent = "";
    this.focused = false;
  }

  get className() {
    return this._className;
  }
  set className(val) {
    this._className = String(val || "");
    this.classList._syncFromString(this._className);
  }

  get textContent() {
    if (this.childNodes.length === 0) {
      return this._textContent;
    }
    return this.childNodes.map((c) => c.textContent).join("");
  }
  set textContent(val) {
    this._textContent = String(val ?? "");
    this.childNodes = [];
  }

  get children() {
    return this.childNodes.filter((c) => c.tagName !== "#text");
  }
  get childElementCount() {
    return this.children.length;
  }
  get firstElementChild() {
    return this.children[0] || null;
  }
  get lastElementChild() {
    const ch = this.children;
    return ch[ch.length - 1] || null;
  }
  get scrollHeight() {
    return this.children.length * 20;
  }

  setAttribute(name, val) {
    this.attributes[name] = String(val);
    if (name === "id") this.id = String(val);
    if (name === "class") this.className = String(val);
  }
  getAttribute(name) {
    if (name in this.attributes) return this.attributes[name];
    if (name.startsWith("data-")) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (camel in this.dataset) return this.dataset[camel];
    }
    return null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
    if (name === "src") this.src = "";
  }

  append(...nodes) {
    for (const node of nodes) {
      if (typeof node === "string") {
        const t = new FakeNode("#text");
        t.textContent = node;
        this.appendChild(t);
      } else if (node) {
        this.appendChild(node);
      }
    }
  }

  removeChild(node) {
    if (node && node.parentNode === this) {
      node.remove();
    }
    return node;
  }

  getBoundingClientRect() {
    return {
      top: 40,
      left: 20,
      right: 20 + this.offsetWidth,
      bottom: 40 + 36,
      width: this.offsetWidth,
      height: 36,
    };
  }

  appendChild(node) {
    if (node.tagName === "#fragment") {
      for (const child of [...node.childNodes]) {
        this.appendChild(child);
      }
      node.childNodes = [];
      return node;
    }
    if (node.parentNode) {
      node.remove();
    }
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }

  insertBefore(node, refNode) {
    if (node.tagName === "#fragment") {
      for (const child of [...node.childNodes]) {
        this.insertBefore(child, refNode);
      }
      node.childNodes = [];
      return node;
    }
    if (node.parentNode) {
      node.remove();
    }
    node.parentNode = this;
    if (!refNode) {
      this.childNodes.push(node);
      return node;
    }
    const idx = this.childNodes.indexOf(refNode);
    if (idx === -1) this.childNodes.push(node);
    else this.childNodes.splice(idx, 0, node);
    return node;
  }

  prepend(...nodes) {
    const flat = [];
    for (const node of nodes) {
      if (node.tagName === "#fragment") {
        flat.push(...node.childNodes);
        node.childNodes = [];
      } else {
        flat.push(node);
      }
    }
    for (const item of flat) {
      if (item.parentNode) item.remove();
      item.parentNode = this;
    }
    this.childNodes = [...flat, ...this.childNodes];
  }

  replaceChildren(...nodes) {
    for (const old of this.childNodes) {
      old.parentNode = null;
    }
    this.childNodes = [];
    this._textContent = "";
    for (const node of nodes) {
      if (typeof node === "string") {
        const t = new FakeNode("#text");
        t.textContent = node;
        this.appendChild(t);
      } else if (node) {
        this.appendChild(node);
      }
    }
  }

  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this);
    this.parentNode = null;
  }

  contains(target) {
    if (target === this) return true;
    return this.childNodes.some((c) => c.contains(target));
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }

  dispatchEvent(typeOrEvent, event = {}) {
    const isObj = typeof typeOrEvent === "object" && typeOrEvent !== null;
    const type = isObj ? typeOrEvent.type : typeOrEvent;
    const ev = isObj
      ? {
          target: this,
          preventDefault() {},
          stopPropagation() {},
          ...typeOrEvent,
        }
      : {
          type,
          target: this,
          preventDefault() {},
          stopPropagation() {},
          ...event,
        };
    for (const fn of this._listeners.get(type) || []) {
      fn(ev);
    }
    return ev;
  }

  click() {
    this.dispatchEvent("click");
  }
  focus() {
    this.focused = true;
    if (globalThis.document) globalThis.document.activeElement = this;
  }
  blur() {
    this.focused = false;
  }
  setSelectionRange() {}

  _matchesSingle(part) {
    let rem = part.trim();
    if (!rem) return false;
    while (rem.includes(":not(")) {
      const m = /:not\(([^)]+)\)/.exec(rem);
      if (!m) break;
      if (this._matchesSingle(m[1])) return false;
      rem = (rem.slice(0, m.index) + rem.slice(m.index + m[0].length)).trim();
    }
    const tokens = rem.match(/([.#]?[a-zA-Z0-9_-]+|\[[^\]]+\])/g) || [];
    if (tokens.length === 0) return false;
    for (const tok of tokens) {
      if (tok.startsWith(".")) {
        if (!this.classList.contains(tok.slice(1))) return false;
      } else if (tok.startsWith("#")) {
        if (this.id !== tok.slice(1)) return false;
      } else if (tok.startsWith("[")) {
        const eq = /^\[([^=\]]+)="([^"]*)"\]$/.exec(tok);
        if (eq) {
          const val = eq[1] === "type" ? this.type : this.getAttribute(eq[1]);
          if (val !== eq[2]) return false;
        } else {
          const name = tok.slice(1, -1);
          const present =
            (name === "hidden" && this.hidden) ||
            (name === "disabled" && this.disabled) ||
            (name === "inert" && this.inert) ||
            (name === "href" && Boolean(this.href)) ||
            this.getAttribute(name) !== null;
          if (!present) return false;
        }
      } else if (this.tagName.toLowerCase() !== tok.toLowerCase()) {
        return false;
      }
    }
    return true;
  }

  _matches(selector) {
    return String(selector)
      .split(",")
      .some((part) => this._matchesSingle(part));
  }

  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child._matches(selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  closest(selectorList) {
    const selectors = String(selectorList)
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    let cur = this;
    while (cur) {
      if (selectors.some((sel) => cur._matches(sel))) {
        return cur;
      }
      cur = cur.parentNode;
    }
    return null;
  }
}

export function installDomEnv() {
  const byId = new Map();
  const storage = new Map();
  const winListeners = new Map();
  const doc = {
    activeElement: null,
    visibilityState: "visible",
    documentElement: new FakeNode("html"),
    body: new FakeNode("body"),
    createElement(tag) {
      return new FakeNode(tag);
    },
    createElementNS(_ns, tag) {
      return new FakeNode(tag);
    },
    createDocumentFragment() {
      return new FakeNode("#fragment");
    },
    createTextNode(text) {
      const n = new FakeNode("#text");
      n.textContent = text;
      return n;
    },
    getElementById(id) {
      if (!byId.has(id)) {
        byId.set(id, new FakeNode("div", id));
      }
      return byId.get(id);
    },
    registerElement(id, node) {
      node.id = id;
      byId.set(id, node);
      return node;
    },
    _byId: byId,
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    addEventListener() {},
    removeEventListener() {},
  };

  globalThis.document = doc;
  globalThis.HTMLElement = FakeNode;
  globalThis.window = {
    innerWidth: 390,
    innerHeight: 844,
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = winListeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(evt) {
      const type = evt && evt.type ? evt.type : String(evt);
      for (const fn of winListeners.get(type) || []) fn(evt);
      return true;
    },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  };
  globalThis.localStorage = {
    getItem(k) {
      return storage.has(k) ? storage.get(k) : null;
    },
    setItem(k, v) {
      storage.set(k, String(v));
    },
    removeItem(k) {
      storage.delete(k);
    },
  };
  globalThis.requestAnimationFrame = (fn) => fn();
  return { doc, byId, storage };
}
