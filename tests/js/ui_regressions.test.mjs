import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import { createAdminModalsController } from "../../src/slider/web/admin_modals.js";
import { getFocusableElements } from "../../src/slider/web/dom_utils.js";
import { createPresenterController } from "../../src/slider/web/presenter.js";
import { createAnnotateController } from "../../src/slider/web/presenter_annotate.js";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";
import { createQaRehearsalController } from "../../src/slider/web/presenter_qa_rehearsal.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

describe("v1.3.0 audit regressions", () => {
  beforeEach(() => {
    installDomEnv();
    globalThis.performance = { now: () => Date.now() };
    globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
  });

  it("keeps remote HUD and topbar pills hidden on /admin even when SSE events arrive", () => {
    const { doc } = installDomEnv();
    let onAdminRoute = false;
    let adminRefreshes = 0;

    let capturedEs = null;
    class FakeEventSource {
      constructor(url) {
        this.url = url;
        this.readyState = 1;
        this._listeners = new Map();
        capturedEs = this;
      }
      addEventListener(type, fn) {
        this._listeners.set(type, fn);
      }
      emit(type, payload) {
        const fn = this._listeners.get(type);
        if (fn) {
          fn({ data: JSON.stringify(payload) });
        }
      }
      close() {
        this.readyState = 2;
      }
    }
    globalThis.EventSource = FakeEventSource;

    const presenter = createPresenterController({
      basePath: "/tok",
      isAdminRoute: () => onAdminRoute,
      openModal() {},
      closeModal() {},
      postJson: async () => ({}),
      setStatus() {},
      showToast() {},
      haptic() {},
      onAdminStateChanged() {
        adminRefreshes += 1;
      },
    });
    const qaRehearsal = createQaRehearsalController({
      basePath: "/tok",
      isAdminRoute: () => onAdminRoute,
      openModal() {},
      closeModal() {},
      showToast() {},
      haptic() {},
    });

    presenter.applyConfig({ mode: "presentation", presentation_hud: true, enable_preview: true });
    qaRehearsal.applyConfig({ presentation_hud: true, rehearsal_mode: true, qa_enabled: true });
    presenter.connectEvents();

    // Navigate SPA / -> /admin
    onAdminRoute = true;
    presenter.hideAll();
    qaRehearsal.hideAll();

    // Incoming SSE state/preview/rehearsal/qa events on /admin must NOT leak remote UI
    capturedEs.emit("state", {
      mode: "presentation",
      is_presenting: true,
      current_slide: 2,
      total_slides: 5,
      window: { title: "Deck.pptx", icon_key: "impress" },
    });
    qaRehearsal.applyRehearsalState({ enabled: true, running: true, paused: false, elapsed_s: 15 });
    qaRehearsal.applyQaState({ enabled: true, open_count: 2, items: [] });

    assert.equal(doc.getElementById("presenter-bar").hidden, true);
    assert.equal(doc.getElementById("slides-open-btn").hidden, true);
    assert.equal(doc.getElementById("rehearsal-pill").hidden, true);
    assert.equal(doc.getElementById("qa-open-btn").hidden, true);
    assert.equal(adminRefreshes, 1);
    presenter.disconnectEvents();
  });

  it("preserves active local paint stroke when SSE begin echo arrives mid-draw", () => {
    const { doc } = installDomEnv();
    const stage = doc.getElementById("annotate-stage");
    const canvas = doc.getElementById("annotate-canvas");
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 200, height: 100 });
    canvas.getBoundingClientRect = stage.getBoundingClientRect;
    canvas.getContext = () => null;
    const sent = [];

    const ctrl = createAnnotateController({
      basePath: "/tok",
      sendWs: (msg) => {
        sent.push(msg);
        return true;
      },
      isWsOpen: () => true,
      postJson: async () => ({}),
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      haptic() {},
    });

    canvas.dispatchEvent("pointerdown", { pointerId: 1, clientX: 20, clientY: 20 });
    canvas.dispatchEvent("pointermove", { pointerId: 1, clientX: 80, clientY: 50 });
    canvas.dispatchEvent("pointermove", { pointerId: 1, clientX: 140, clientY: 80 });
    const beginMsg = sent.find((m) => m.op === "begin");
    assert.ok(beginMsg && beginMsg.id);

    // Server broadcasts the initial 1-point `begin` snapshot while user is still dragging
    ctrl.applySnapshot({
      active_slide_key: "0:1",
      strokes: [
        {
          id: beginMsg.id,
          tool: "pen",
          color: "#ef4444",
          width: 0.006,
          points: [[0.1, 0.2]],
        },
      ],
      laser: { active: false },
    });
    assert.equal(ctrl.getState().strokeCount, 1);

    // Finishing the stroke must flush the accumulated points cleanly instead of losing them
    canvas.dispatchEvent("pointerup", { pointerId: 1 });
    const appendMsg = sent.find((m) => m.op === "append");
    assert.ok(appendMsg && appendMsg.points.length >= 2);
  });

  it("preserves local Q&A upvote highlight across broadcast SSE qa updates", async () => {
    const { doc } = installDomEnv();
    globalThis.fetch = async (url) => {
      if (String(url).endsWith("/api/qa/upvote")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            qa: {
              enabled: true,
              open_count: 1,
              items: [{ id: "q1", text: "Hello?", upvotes: 1, upvoted: true }],
            },
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          enabled: true,
          open_count: 1,
          items: [{ id: "q1", text: "Hello?", upvotes: 0, upvoted: false }],
        }),
      };
    };

    const qaCtrl = createQaRehearsalController({
      basePath: "/tok",
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      showToast() {},
      haptic() {},
    });

    doc.getElementById("qa-modal").hidden = false;
    qaCtrl.applyQaState({
      enabled: true,
      open_count: 1,
      items: [{ id: "q1", text: "Hello?", upvotes: 0, upvoted: false }],
    });
    const upBtn = doc.getElementById("qa-list").querySelector(".qa-upvote-btn");
    assert.ok(upBtn);
    upBtn.dispatchEvent("click");
    await new Promise((r) => setTimeout(r, 10));

    // Subsequent broadcast SSE snapshot arrives with upvoted: false
    qaCtrl.applyQaState({
      enabled: true,
      open_count: 1,
      items: [{ id: "q1", text: "Hello?", upvotes: 1, upvoted: false }],
    });
    const afterBtn = doc.getElementById("qa-list").querySelector(".qa-upvote-btn");
    assert.equal(afterBtn.getAttribute("aria-pressed"), "true");
    assert.equal(afterBtn.classList.contains("active"), true);
  });

  it("getFocusableElements skips hidden/disabled/inert and transfer modal handles 0s & Escape", () => {
    const { doc } = installDomEnv();
    const container = new FakeNode("div");
    const hiddenBtn = new FakeNode("button");
    hiddenBtn.hidden = true;
    const disabledBtn = new FakeNode("button");
    disabledBtn.disabled = true;
    const inertWrap = new FakeNode("div");
    inertWrap.setAttribute("inert", "");
    const inertBtn = new FakeNode("button");
    inertWrap.appendChild(inertBtn);
    const visibleBtn = new FakeNode("button");
    container.appendChild(hiddenBtn);
    container.appendChild(disabledBtn);
    container.appendChild(inertWrap);
    container.appendChild(visibleBtn);

    const focusables = getFocusableElements(container);
    assert.deepEqual(focusables, [visibleBtn]);

    // Transfer modal: expires_in_s: 0 must NOT default to 20s; dismissed transfer must not re-open
    const modals = createAdminModalsController({
      basePath: "/tok",
      isAdminRoute: () => false,
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      showToast() {},
      postAdmin: async () => null,
      getMyClientIp: () => "192.168.1.9",
    });

    const tModal = doc.getElementById("transfer-modal");
    modals.handleTransferPrompt({
      id: "t-zero",
      target_ip: "192.168.1.9",
      expires_in_s: 0,
    });
    assert.equal(tModal.hidden, true);

    modals.handleTransferPrompt({
      id: "t-live",
      target_ip: "192.168.1.9",
      expires_in_s: 15,
    });
    assert.equal(tModal.hidden, false);
    modals.closeTransferPrompt({ dismissed: true });
    assert.equal(tModal.hidden, true);

    // Same transfer ID on next SSE poll stays dismissed
    modals.handleTransferPrompt({
      id: "t-live",
      target_ip: "192.168.1.9",
      expires_in_s: 12,
    });
    assert.equal(tModal.hidden, true);

    // closeAllAdminModals clears sensitive invite values
    doc.getElementById("invite-url-input").value = "https://192.168.1.5:41458/secret/";
    doc.getElementById("invite-modal").hidden = false;
    modals.closeAllAdminModals();
    assert.equal(doc.getElementById("invite-modal").hidden, true);
    assert.equal(doc.getElementById("invite-url-input").value, "");
  });

  it("drawer marks active slide aria-current and stays open when jump fails", async () => {
    const { doc } = installDomEnv();
    const modal = doc.getElementById("slides-modal");
    const drawer = createPresenterDrawerController({
      basePath: "/tok",
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      haptic() {},
      onJumpToSlide: async () => false,
      onUpdateSlideSettings: async () => {},
      onOpened() {},
    });

    drawer.open(null, {
      current_slide: 2,
      total_slides: 2,
      deck_id: 1,
      slides: [
        { number: 1, title: "Intro", has_thumbnail: false, notes: "" },
        { number: 2, title: "Demo", has_thumbnail: false, notes: "Speak clearly" },
      ],
    });
    const cards = doc.getElementById("slides-grid").children;
    assert.equal(cards[0].getAttribute("aria-current"), null);
    assert.equal(cards[1].getAttribute("aria-current"), "true");

    // Failed jump keeps drawer open
    cards[0].dispatchEvent("click");
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(modal.hidden, false);

    // Switching to Notes updates aria-labelledby dynamically
    drawer.setDrawerPane("notes");
    assert.equal(modal.getAttribute("aria-labelledby"), "drawer-tab-notes");
  });
});
