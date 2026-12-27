import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import { createAnimatedDropdownMenu } from "../../src/slider/web/dom_utils.js";
import { drawFloatingAuthorTags } from "../../src/slider/web/presenter_annotate.js";
import { installDomEnv } from "./_dom_mock.mjs";

test("drawFloatingAuthorTags hides local client own pill while showing remote drawers", () => {
  const texts = [];
  const ctx = {
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    arcTo() {},
    closePath() {},
    fill() {},
    stroke() {},
    measureText: (s) => ({ width: s.length * 8 }),
    fillText(text) {
      texts.push(text);
    },
  };
  const drawers = [
    { client_id: "192.168.0.10", client_name: "Fox", color: "#ef4444", x: 0.2, y: 0.3 },
    { client_id: "192.168.0.20", client_name: "Owl", color: "#38bdf8", x: 0.6, y: 0.5 },
  ];
  drawFloatingAuthorTags(ctx, drawers, 800, 450, 450, "192.168.0.10");
  assert.deepEqual(texts, ["Owl"]);
});

test("createAnimatedDropdownMenu opens portal menu, toggles aria-expanded, and dispatches click", () => {
  installDomEnv();
  let clicked = 0;
  const wrap = createAnimatedDropdownMenu({
    label: "Actions",
    btnClass: "client-action-btn",
    items: [
      {
        label: "Trust MAC",
        tone: "trust",
        onClick() {
          clicked += 1;
        },
      },
    ],
  });
  document.body.appendChild(wrap);
  const trigger = wrap.querySelector(".custom-select-trigger");
  assert.ok(trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(trigger.querySelector(".custom-select-chevron"));

  trigger.dispatchEvent({ type: "click", stopPropagation() {} });
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  const menu = document.body.querySelector(".custom-select-menu");
  assert.ok(menu);
  const opt = menu.querySelector(".custom-select-option");
  assert.ok(opt);
  opt.dispatchEvent({ type: "click", stopPropagation() {} });
  assert.equal(clicked, 1);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
});

test("index.html separates Sort label and wraps Slide Paint moderation bar in responsive workspace", () => {
  const html = fs.readFileSync(path.resolve("src/slider/web/index.html"), "utf8");
  assert.match(html, /class="clients-sort-group"[\s\S]*class="clients-sort-label"/);
  assert.doesNotMatch(html, /<option value="last_active">Sort:/);
  assert.match(html, /class="annotate-workspace"[\s\S]*id="annotate-mod-bar"[\s\S]*class="annotate-stage-wrap"/);
});
