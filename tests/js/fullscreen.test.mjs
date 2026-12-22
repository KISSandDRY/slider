import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { FakeNode, installDomEnv } from "./_dom_mock.mjs";
import { bindSearchClear, bindTablistKeyboard, el } from "../../src/slider/web/dom_utils.js";
import { createFullscreenController, isFullscreenSupported } from "../../src/slider/web/fullscreen.js";

function makeFakeFullscreenEnv({ supported = true, rejectFirst = false } = {}) {
  const listeners = new Map();
  let fullscreenEl = null;
  let requestCalls = 0;
  let exitCalls = 0;
  const store = new Map();

  const btn = new FakeNode("button");
  btn.id = "fullscreen-btn";
  btn.hidden = true;

  const doc = {
    fullscreenEnabled: supported,
    get fullscreenElement() {
      return fullscreenEl;
    },
    documentElement: supported
      ? {
          async requestFullscreen() {
            requestCalls += 1;
            if (rejectFirst && requestCalls === 1) {
              throw new Error("User gesture required");
            }
            fullscreenEl = doc.documentElement;
            emit("fullscreenchange");
          },
        }
      : {},
    async exitFullscreen() {
      exitCalls += 1;
      fullscreenEl = null;
      emit("fullscreenchange");
    },
    getElementById(id) {
      return id === "fullscreen-btn" ? btn : null;
    },
    addEventListener(type, fn, opts) {
      const key = `${type}:${Boolean(opts && (opts === true || opts.capture))}`;
      if (!listeners.has(key)) listeners.set(key, new Set());
      listeners.get(key).add(fn);
    },
    removeEventListener(type, fn, capture) {
      const key = `${type}:${Boolean(capture)}`;
      listeners.get(key)?.delete(fn);
    },
  };

  function emit(type, event = {}, capture = false) {
    const key = `${type}:${Boolean(capture)}`;
    for (const fn of Array.from(listeners.get(key) || [])) {
      fn(event);
    }
  }

  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };

  return {
    doc,
    btn,
    storage,
    emit,
    getRequestCalls: () => requestCalls,
    getExitCalls: () => exitCalls,
    forceExternalExit() {
      fullscreenEl = null;
      emit("fullscreenchange");
    },
  };
}

describe("fullscreen.js", () => {
  it("hides toggle cleanly when Fullscreen API is unavailable (e.g. iPhone Safari)", () => {
    const env = makeFakeFullscreenEnv({ supported: false });
    assert.equal(isFullscreenSupported(env.doc), false);
    const ctrl = createFullscreenController({ doc: env.doc });
    assert.equal(ctrl.supported, false);
    assert.equal(env.btn.hidden, true);
    assert.equal(env.getRequestCalls(), 0);
  });

  it("never auto-enters fullscreen and toggles strictly on manual button click", async () => {
    const env = makeFakeFullscreenEnv({ supported: true, rejectFirst: false });
    const ctrl = createFullscreenController({ doc: env.doc });
    assert.equal(env.btn.hidden, false);
    assert.equal(env.btn.getAttribute("aria-pressed"), "false");
    assert.equal(env.getRequestCalls(), 0);

    // Random taps elsewhere never auto-enter fullscreen.
    env.emit("touchend", { target: new FakeNode("button") }, true);
    await Promise.resolve();
    assert.equal(env.getRequestCalls(), 0);
    assert.equal(ctrl.isActive(), false);

    // Explicit click on the fullscreen button enters fullscreen.
    env.btn.dispatchEvent("click", {});
    await Promise.resolve();
    assert.equal(env.getRequestCalls(), 1);
    assert.equal(ctrl.isActive(), true);
    assert.equal(env.btn.classList.contains("is-fullscreen"), true);
    assert.equal(env.btn.getAttribute("aria-pressed"), "true");
    assert.equal(env.btn.getAttribute("aria-label"), "Exit fullscreen");

    // Second click exits fullscreen cleanly.
    env.btn.dispatchEvent("click", {});
    await Promise.resolve();
    assert.equal(env.getExitCalls(), 1);
    assert.equal(ctrl.isActive(), false);
    assert.equal(env.btn.classList.contains("is-fullscreen"), false);

    // External exit (Esc / Android edge swipe) syncs button state.
    env.btn.dispatchEvent("click", {});
    await Promise.resolve();
    assert.equal(ctrl.isActive(), true);
    env.forceExternalExit();
    assert.equal(ctrl.isActive(), false);
  });
});

describe("dom_utils.js", () => {
  it("builds safe DOM elements, wires search clear button, and handles tablist arrows", () => {
    installDomEnv();
    const node = el(
      "div",
      { className: "card", dataset: { id: 7 }, attrs: { role: "region" } },
      el("span", { text: "Hello" })
    );
    assert.equal(node.className, "card");
    assert.equal(node.dataset.id, "7");
    assert.equal(node.getAttribute("role"), "region");
    assert.equal(node.children[0].textContent, "Hello");

    const input = new FakeNode("input");
    const clearBtn = new FakeNode("button");
    let cleared = 0;
    bindSearchClear(input, clearBtn, () => {
      cleared += 1;
    });
    assert.equal(clearBtn.hidden, true);
    input.value = "192.168";
    input.dispatchEvent("input", {});
    assert.equal(clearBtn.hidden, false);
    clearBtn.click();
    assert.equal(input.value, "");
    assert.equal(clearBtn.hidden, true);
    assert.equal(cleared, 1);

    const b1 = new FakeNode("button");
    const b2 = new FakeNode("button");
    let selected = null;
    bindTablistKeyboard([b1, b2], (target) => {
      selected = target;
    });
    b1.dispatchEvent("keydown", { key: "ArrowRight", preventDefault() {} });
    assert.equal(selected, b2);
  });
});
