import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  filterViewerNotes,
  formatSessionElapsed,
  formatViewerNotesMarkdown,
} from "../../src/slider/web/presenter_drawer.js";
import { computeClientPreviewTier } from "../../src/slider/web/presenter_stage.js";

const WEB_DIR = path.resolve(process.cwd(), "src/slider/web");
const INDEX_HTML = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
const I18N_JS = fs.readFileSync(path.join(WEB_DIR, "i18n.js"), "utf8");
const ADMIN_MODALS_JS = fs.readFileSync(path.join(WEB_DIR, "admin_modals.js"), "utf8");
const STYLE_CSS = fs.readFileSync(path.join(WEB_DIR, "style.css"), "utf8");

test("computeClientPreviewTier adapts to viewport width, DPR, and Paint/Inspect zoom", () => {
  assert.equal(computeClientPreviewTier(360, 1.0, 1), "low");
  assert.equal(computeClientPreviewTier(1024, 1.0, 1), "med");
  assert.equal(computeClientPreviewTier(1920, 1.0, 1), "high");
  // Phone zooming in (> 1.35x) promotes straight to crisp high tier
  assert.equal(computeClientPreviewTier(360, 1.6, 1), "high");
});

test("Viewer personal notes helpers format elapsed time, filter by scope/search, and export Markdown", () => {
  assert.equal(formatSessionElapsed(0), "00:00");
  assert.equal(formatSessionElapsed(125), "02:05");

  const sample = [
    { id: "1", scope: "presentation", slide: 1, elapsed: "00:15", tags: ["Key Point"], text: "Intro architecture" },
    { id: "2", scope: "slide", slide: 4, elapsed: "02:30", tags: ["Question"], text: "Check latency budget" },
    { id: "3", scope: "slide", slide: 7, elapsed: "05:00", tags: ["Action"], text: "Follow up on TLS" },
  ];

  assert.equal(filterViewerNotes(sample, { scope: "presentation", slideNum: 4 }).length, 3);
  assert.equal(filterViewerNotes(sample, { scope: "slide", slideNum: 4 }).length, 1);
  assert.equal(filterViewerNotes(sample, { scope: "slide", slideNum: 4, query: "tls" }).length, 1);
  assert.equal(filterViewerNotes(sample, { scope: "presentation", query: "#4" }).length, 1);

  const md = formatViewerNotesMarkdown(sample, "Q4 Roadmap");
  assert.match(md, /^# Q4 Roadmap/m);
  assert.match(md, /Slide 4 · 02:30.*\[Question\]: Check latency budget/);
});

test("Viewer personal notes DOM is strictly isolated from host Speaker Notes", () => {
  assert.match(INDEX_HTML, /id="drawer-tab-viewer-notes"/);
  assert.match(INDEX_HTML, /id="drawer-pane-viewer-notes"/);
  assert.match(INDEX_HTML, /id="vn-scope-seg"/);
  assert.match(INDEX_HTML, /id="vn-tag-chips"/);
  assert.match(STYLE_CSS, /body\.is-viewer-role #drawer-tab-notes,\s*body\.is-viewer-role #drawer-pane-notes/);
  assert.match(STYLE_CSS, /body\.is-viewer-role #drawer-tab-viewer-notes/);
});

test("Web Admin Console Share modal, Config morphing quality, and compact Logs toolbar markup", () => {
  // Share button renamed to Share and hidden by default (Single-Client mode)
  assert.match(INDEX_HTML, /id="admin-invite-btn"[^>]*data-i18n="share"[^>]*hidden>Share<\/button>/);
  // Share modal uses horizontal switcher (Role Links vs Viewer-only 1-Use Invite) and omits TLS fingerprint box
  assert.match(INDEX_HTML, /id="invite-mode-seg"/);
  assert.doesNotMatch(INDEX_HTML, /id="invite-tls-box"/);
  assert.doesNotMatch(INDEX_HTML, /id="admin-oneuse-invite-btn"/);
  assert.match(ADMIN_MODALS_JS, /role:\s*"viewer"/);
  // Config morphing Preview Quality pill + Reset to Auto button
  assert.match(INDEX_HTML, /id="admin-quality-morph"/);
  assert.match(INDEX_HTML, /id="admin-quality-auto-btn"/);
  // Logs toolbar uses compact icon buttons (Lock, Wrap, Export, Clear)
  assert.match(INDEX_HTML, /id="admin-logs-follow-btn"[^>]*logs-icon-btn/);
  assert.match(INDEX_HTML, /id="admin-logs-wrap-btn"[^>]*logs-icon-btn/);
  assert.match(INDEX_HTML, /id="admin-logs-export-btn"[^>]*logs-icon-btn/);
  assert.match(INDEX_HTML, /id="admin-logs-clear-btn"[^>]*logs-icon-btn/);
  // All 7 locales define the new share & my_notes keys
  const shareMatches = I18N_JS.match(/\bshare:\s*"/g) || [];
  const myNotesMatches = I18N_JS.match(/\bmy_notes:\s*"/g) || [];
  assert.equal(shareMatches.length, 7);
  assert.equal(myNotesMatches.length, 7);
});
