import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import { createAdminModalsController } from "../../src/slider/web/admin_modals.js";
import {
  createPresenterDrawerController,
  extractSlideNotes,
} from "../../src/slider/web/presenter_drawer.js";
import { decodeBinaryPreviewPacket } from "../../src/slider/web/presenter_stage.js";
import { createPointerController } from "../../src/slider/web/remote_pad.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

describe("presenter_stage.js & presenter_drawer.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("decodes valid PSF1 binary preview packets and rejects malformed frames", () => {
    const buf = new ArrayBuffer(13);
    const bytes = new Uint8Array(buf);
    bytes.set([0x50, 0x53, 0x46, 0x31, 1], 0); // PSF1 + JPEG
    new DataView(buf).setUint32(5, 42, false);
    bytes.set([0xff, 0xd8, 0xff, 0xd9], 9);

    const decoded = decodeBinaryPreviewPacket(buf);
    assert.ok(decoded);
    assert.equal(decoded.mime, "image/jpeg");
    assert.equal(decoded.version, 42);
    assert.deepEqual(Array.from(decoded.payload), [0xff, 0xd8, 0xff, 0xd9]);

    // BMP mime code 2
    bytes[4] = 2;
    assert.equal(decodeBinaryPreviewPacket(buf).mime, "image/bmp");

    // Invalid mime code, bad magic, or truncated packet -> null
    bytes[4] = 9;
    assert.equal(decodeBinaryPreviewPacket(buf), null);
    bytes[0] = 0x00;
    bytes[4] = 1;
    assert.equal(decodeBinaryPreviewPacket(buf), null);
    assert.equal(decodeBinaryPreviewPacket(new ArrayBuffer(5)), null);
  });

  it("extracts speaker notes from current_notes or matching slides[] item", () => {
    assert.equal(extractSlideNotes(null), "");
    assert.equal(extractSlideNotes({ current_notes: "  Mention Q4 metrics  " }), "Mention Q4 metrics");
    assert.equal(
      extractSlideNotes({
        current_slide: 2,
        slides: [
          { number: 1, notes: "Intro" },
          { number: 2, notes: "  Deep dive  " },
        ],
      }),
      "Deep dive"
    );
    assert.equal(extractSlideNotes({ current_slide: 3, slides: [{ number: 1, notes: "Intro" }] }), "");
  });

  it("switches unified Slides/Notes drawer panes and updates notes UI", () => {
    const { doc } = installDomEnv();
    const tabs = doc.getElementById("slides-drawer-tabs");
    const slidesTab = new FakeNode("button");
    slidesTab.setAttribute("data-drawer-pane", "slides");
    const notesTab = new FakeNode("button");
    notesTab.setAttribute("data-drawer-pane", "notes");
    tabs.appendChild(slidesTab);
    tabs.appendChild(notesTab);

    const drawer = createPresenterDrawerController({
      basePath: "/tok",
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      haptic() {},
      onJumpToSlide() {},
      onUpdateSlideSettings() {},
      onOpened() {},
    });

    drawer.setDrawerPane("notes");
    assert.equal(notesTab.getAttribute("aria-selected"), "true");
    assert.equal(doc.getElementById("slides-pager-track").style.transform, "translateX(-50%)");
    assert.equal(doc.getElementById("drawer-pane-slides").inert, true);
    assert.equal(doc.getElementById("drawer-pane-notes").inert, false);

    drawer.syncNotesUi({
      deck_id: 7,
      current_slide: 2,
      total_slides: 5,
      current_notes: "Highlight latency drop",
    });
    assert.equal(doc.getElementById("notes-slide-badge").textContent, "Slide 2 / 5");
    assert.equal(doc.getElementById("speaker-notes-body").textContent, "Highlight latency drop");
    assert.equal(doc.getElementById("notes-tab-dot").hidden, false);
  });
});

describe("remote_pad.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("hides touchpad on host desktop, enables desktop mouse on remote laptops, and supports mobile touch", () => {
    const { doc } = installDomEnv();
    let isTouch = false;
    let openedModal = null;
    const laserModal = doc.getElementById("laser-modal");
    laserModal.hidden = true;

    const ctrl = createPointerController({
      sendWs: () => false,
      isWsOpen: () => false,
      postJson: async () => ({}),
      postFastMouse: async () => true,
      setStatus() {},
      haptic() {},
      openModal: (m) => {
        openedModal = m;
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      isTouchDevice: () => isTouch,
    });

    const panel = doc.getElementById("pointer-panel");
    const kbdBtn = doc.getElementById("kbd-toggle-btn");
    const kbdDrawer = doc.getElementById("kbd-drawer");

    // Host desktop (loopback) hides touchpad & keyboard
    ctrl.applyConfig({ pointer_mode: true, is_host_client: true, scroll_mode: "natural" });
    assert.equal(panel.hidden, true);
    assert.equal(kbdBtn.hidden, true);
    assert.equal(kbdDrawer.hidden, true);
    assert.equal(ctrl.isEnabled(), false);

    // Non-host remote laptop/desktop enables remote pointer & keyboard control (N63)
    ctrl.applyConfig({ pointer_mode: true, is_host_client: false, scroll_mode: "natural" });
    assert.equal(panel.hidden, false);
    assert.equal(kbdBtn.hidden, false);
    assert.equal(ctrl.isEnabled(), true);

    ctrl.applyConfig({ pointer_mode: false, is_host_client: false, scroll_mode: "natural" });
    ctrl.openLaserModal(null);
    assert.equal(openedModal, null);
    assert.equal(laserModal.hidden, true);

    isTouch = true;
    ctrl.applyConfig({ pointer_mode: true, is_host_client: false, scroll_mode: "natural" });
    assert.equal(panel.hidden, false);
    assert.equal(kbdBtn.hidden, false);
    assert.equal(ctrl.isEnabled(), true);

    ctrl.applyConfig({ pointer_mode: false, is_host_client: false, scroll_mode: "natural" });
    ctrl.openLaserModal(null);
    assert.equal(laserModal.hidden, false);
    assert.equal(ctrl.isEnabled(), true);
  });
});

describe("admin_modals.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("opens transfer prompt only for matching target client and closes on clear", () => {
    const { doc } = installDomEnv();
    const transferModal = doc.getElementById("transfer-modal");
    transferModal.hidden = true;
    const passInput = doc.getElementById("transfer-pass-input");

    const modals = createAdminModalsController({
      basePath: "/tok",
      isAdminRoute: false,
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      showToast() {},
      postAdmin: async () => null,
      onAdminAccepted() {},
      getMyClientIp: () => "192.168.1.44",
    });

    // Different client IP -> stays closed
    modals.handleTransferPrompt({
      id: "t1",
      from_ip: "192.168.1.10",
      target_ip: "192.168.1.99",
      expires_in_s: 20,
      requires_password: true,
    });
    assert.equal(transferModal.hidden, true);

    // Matching client IP -> opens with password input required
    modals.handleTransferPrompt({
      id: "t2",
      from_ip: "192.168.1.10",
      target_ip: "192.168.1.44",
      expires_in_s: 20,
      requires_password: true,
    });
    assert.equal(transferModal.hidden, false);
    assert.equal(passInput.hidden, false);
    assert.equal(passInput.required, true);

    // Clearing pending transfer closes prompt and stops countdown timer
    modals.handleTransferPrompt(null);
    assert.equal(transferModal.hidden, true);
  });

  it("opens reusable confirmation dialog and resolves true on confirm and false on cancel", async () => {
    const { doc } = installDomEnv();
    const confirmModal = doc.getElementById("confirm-modal");
    confirmModal.hidden = true;
    const okBtn = doc.getElementById("confirm-ok-btn");
    const cancelBtn = doc.getElementById("confirm-cancel-btn");
    const titleEl = doc.getElementById("confirm-modal-title");

    const modals = createAdminModalsController({
      basePath: "/tok",
      isAdminRoute: () => true,
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      showToast() {},
      postAdmin: async () => null,
      onAdminAccepted() {},
      getMyClientIp: () => "127.0.0.1",
    });

    const p1 = modals.confirmAction({
      title: "Clear server logs?",
      description: "Cannot be undone.",
      confirmLabel: "Clear Logs",
    });
    assert.equal(confirmModal.hidden, false);
    assert.equal(titleEl.textContent, "Clear server logs?");
    assert.equal(okBtn.textContent, "Clear Logs");
    okBtn.click();
    assert.equal(await p1, true);
    assert.equal(confirmModal.hidden, true);

    const p2 = modals.confirmAction({ title: "Clear server logs?" });
    assert.equal(confirmModal.hidden, false);
    cancelBtn.click();
    assert.equal(await p2, false);
    assert.equal(confirmModal.hidden, true);
  });
});
