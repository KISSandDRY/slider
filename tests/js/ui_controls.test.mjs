import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { installDomEnv } from "./_dom_mock.mjs";
import { formatDurationHuman } from "../../src/slider/web/admin_status.js";
import { attachSheetSwipeToClose, enhanceSelectDropdown } from "../../src/slider/web/dom_utils.js";
import { extractNoteCues } from "../../src/slider/web/presenter_drawer.js";
import { isPalmContact } from "../../src/slider/web/remote_pad.js";

describe("UI controls and touch utilities", () => {
  it("formats admin uptime into compact human durations", () => {
    assert.equal(formatDurationHuman(0), "0s");
    assert.equal(formatDurationHuman(42.7), "42s");
    assert.equal(formatDurationHuman(1145), "19m 05s");
    assert.equal(formatDurationHuman(8040), "2h 14m");
    assert.equal(formatDurationHuman(90000), "1d 1h");
  });

  it("extracts section/cue jump markers from speaker notes", () => {
    const notes = [
      "Intro line",
      "[Live Demo]",
      "Explain architecture",
      "## Architecture Deep Dive",
      "Q&A: invite audience questions",
    ].join("\n");
    const cues = extractNoteCues(notes);
    assert.equal(cues.length, 3);
    assert.equal(cues[0].label, "Live Demo");
    assert.equal(cues[1].label, "Architecture Deep Dive");
    assert.equal(cues[2].label, "invite audience questions");
  });

  it("detects palm contacts by contact radius and edge inset", () => {
    const rect = { left: 0, top: 0, width: 320, height: 240 };
    assert.equal(isPalmContact({ clientX: 160, clientY: 120, radiusX: 12, radiusY: 12 }, rect), false);
    assert.equal(isPalmContact({ clientX: 160, clientY: 120, radiusX: 40, radiusY: 14 }, rect), true);
    assert.equal(isPalmContact({ clientX: 6, clientY: 120, radiusX: 10, radiusY: 10 }, rect), true);
  });

  it("enhances native select into a synced portal dropdown", () => {
    const { doc } = installDomEnv();
    const parent = doc.createElement("div");
    doc.body.appendChild(parent);
    const select = doc.createElement("select");
    select.setAttribute("aria-label", "Jump mode");
    const opt1 = doc.createElement("option");
    opt1.value = "digits_enter";
    opt1.textContent = "Jump to # (Slides)";
    const opt2 = doc.createElement("option");
    opt2.value = "relative_steps";
    opt2.textContent = "Step Arrows (PDF)";
    select.append(opt1, opt2);
    select.options = [opt1, opt2];
    select.value = "digits_enter";
    parent.appendChild(select);

    const api = enhanceSelectDropdown(select);
    const trigger = parent.querySelector(".custom-select-trigger");
    assert.ok(trigger, "custom trigger created");
    assert.equal(trigger.querySelector(".custom-select-label").textContent, "Jump to # (Slides)");

    let changedVal = "";
    select.addEventListener("change", () => {
      changedVal = select.value;
    });
    trigger.dispatchEvent({ type: "click", stopPropagation() {} });
    const menu = doc.body.querySelector(".custom-select-menu");
    assert.ok(menu, "portal menu mounted on document.body");
    const opts = menu.querySelectorAll(".custom-select-option");
    assert.equal(opts.length, 2);
    opts[1].dispatchEvent({ type: "click", stopPropagation() {} });
    assert.equal(select.value, "relative_steps");
    assert.equal(changedVal, "relative_steps");
    api.close();
  });

  it("attaches centralized swipe-to-close with velocity/distance threshold (touch & mouse)", () => {
    const { doc } = installDomEnv();
    const modal = doc.createElement("div");
    modal.hidden = false;
    const backdrop = doc.createElement("div");
    backdrop.className = "modal-backdrop";
    const sheet = doc.createElement("div");
    sheet.className = "modal-sheet";
    const handle = doc.createElement("div");
    handle.className = "drawer-handle";
    sheet.append(handle);
    modal.append(backdrop, sheet);

    let closeCount = 0;
    let lastFromDrag = false;
    attachSheetSwipeToClose(modal, {
      direction: "down",
      onClose(_m, opts) {
        closeCount += 1;
        lastFromDrag = Boolean(opts && opts.fromDrag);
      },
    });
    // Touch swipe anywhere on sheet
    sheet.dispatchEvent({
      type: "pointerdown",
      pointerId: 1,
      pointerType: "touch",
      clientX: 100,
      clientY: 100,
      target: sheet,
    });
    sheet.dispatchEvent({
      type: "pointermove",
      pointerId: 1,
      pointerType: "touch",
      clientX: 100,
      clientY: 195,
      cancelable: true,
      preventDefault() {},
    });
    sheet.dispatchEvent({ type: "pointerup", pointerId: 1, pointerType: "touch" });
    assert.equal(closeCount, 1);
    assert.equal(lastFromDrag, true);

    // Mouse drag on .drawer-handle
    sheet.dispatchEvent({
      type: "pointerdown",
      pointerId: 2,
      pointerType: "mouse",
      button: 0,
      clientX: 100,
      clientY: 100,
      target: handle,
    });
    sheet.dispatchEvent({
      type: "pointermove",
      pointerId: 2,
      pointerType: "mouse",
      clientX: 100,
      clientY: 195,
      cancelable: true,
      preventDefault() {},
    });
    sheet.dispatchEvent({ type: "pointerup", pointerId: 2, pointerType: "mouse" });
    assert.equal(closeCount, 2);
  });
});
