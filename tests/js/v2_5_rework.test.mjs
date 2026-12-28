import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import { installDomEnv } from "./_dom_mock.mjs";
import { createPresenterDrawerController } from "../../src/slider/web/presenter_drawer.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const webDir = path.resolve(__dirname, "../../src/slider/web");

describe("v2.5 Web fixes: Slides/Notes drawer persistence & Paint slideshow guard", () => {
  it("remembers the Notes tab across close/reopen and updates notes live", () => {
    const { doc } = installDomEnv();
    const modal = doc.registerElement("slides-modal", doc.createElement("div"));
    modal.hidden = true;
    const tabs = doc.registerElement("slides-drawer-tabs", doc.createElement("div"));
    const tabSlides = doc.registerElement("drawer-tab-slides", doc.createElement("button"));
    tabSlides.setAttribute("data-drawer-pane", "slides");
    const tabNotes = doc.registerElement("drawer-tab-notes", doc.createElement("button"));
    tabNotes.setAttribute("data-drawer-pane", "notes");
    tabs.appendChild(tabSlides);
    tabs.appendChild(tabNotes);
    const track = doc.registerElement("slides-pager-track", doc.createElement("div"));
    const paneSlides = doc.registerElement("drawer-pane-slides", doc.createElement("div"));
    const paneNotes = doc.registerElement("drawer-pane-notes", doc.createElement("div"));
    const notesBadge = doc.registerElement("notes-slide-badge", doc.createElement("span"));
    const notesBody = doc.registerElement("speaker-notes-body", doc.createElement("div"));
    const grid = doc.registerElement("slides-grid", doc.createElement("div"));
    const jumpSelect = doc.registerElement("jump-mode-select", doc.createElement("select"));
    jumpSelect.value = "digits_enter";

    const ctrl = createPresenterDrawerController({
      basePath: "/tok",
      openModal: (m) => {
        m.hidden = false;
      },
      closeModal: (m) => {
        m.hidden = true;
      },
      haptic: () => {},
      onJumpToSlide: async () => true,
      onUpdateSlideSettings: () => {},
      onOpened: () => {},
    });

    const state1 = {
      deck_id: 1,
      current_slide: 1,
      total_slides: 5,
      current_notes: "Opening talking points",
      slides: [{ number: 1, title: "Intro", notes: "Opening talking points" }],
    };

    // Open initially -> defaults to "slides", switch to "notes", close, and reopen
    ctrl.open(null, state1);
    assert.equal(tabSlides.classList.contains("active"), true);
    ctrl.setDrawerPane("notes");
    assert.equal(tabNotes.classList.contains("active"), true);
    assert.equal(track.style.transform, "translateX(-50%)");

    ctrl.closeIfOpen();
    assert.equal(modal.hidden, true);

    const state2 = {
      deck_id: 1,
      current_slide: 2,
      total_slides: 5,
      current_notes: "Live slide 2 speaker note",
      slides: [{ number: 2, title: "Demo", notes: "Live slide 2 speaker note" }],
    };
    ctrl.open(null, state2);
    assert.equal(tabNotes.classList.contains("active"), true, "Reopening drawer must preserve Notes tab");
    assert.equal(track.style.transform, "translateX(-50%)");
    assert.equal(notesBody.textContent, "Live slide 2 speaker note");
    assert.equal(notesBadge.textContent, "Slide 2 / 5");

    // Live state sync while open updates notes immediately
    ctrl.syncSlideControls({
      ...state2,
      current_slide: 3,
      current_notes: "Real-time slide 3 update",
    });
    assert.equal(notesBody.textContent, "Real-time slide 3 update");
    assert.equal(notesBadge.textContent, "Slide 3 / 5");
  });

  it("gates the Paint button strictly to active fullscreen slideshow (presenting)", () => {
    const appSrc = fs.readFileSync(path.join(webDir, "app.js"), "utf8");
    const presSrc = fs.readFileSync(path.join(webDir, "presenter.js"), "utf8");
    assert.match(appSrc, /function isSlideshowPresenting\(\)\s*\{\s*return currentPresentationPhase === "presenting";\s*\}/);
    assert.match(appSrc, /const shouldShow = Boolean\(isPres && !isViewer && effectiveCanPaint && inSlideshow\);/);
    assert.match(appSrc, /isSlideshowPresenting\(\)/);
    assert.match(presSrc, /function openSlidesModal\(triggerEl, pane = null\)/);
  });
});
