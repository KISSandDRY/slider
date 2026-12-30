import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { setLocale, t } from "../../src/slider/web/i18n.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(__dirname, "../../src/slider/web");

test("Role Link 'Automatic' replaces 'Default' across HTML and all 7 locales", () => {
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  assert.match(html, /data-i18n="invite_default"[^>]*>Automatic</);

  const expected = {
    en: "Automatic",
    es: "Automático",
    de: "Automatisch",
    fr: "Automatique",
    uk: "Автоматично",
    ar: "تلقائي",
    he: "אוטומטי",
  };
  for (const [lang, label] of Object.entries(expected)) {
    setLocale(lang);
    assert.equal(t("invite_default"), label, `Expected Automatic translation for ${lang}`);
  }
  setLocale("en");
});

test("Preview Quality goo-morphing slider, Admin Logs icon toolbar, and compact Notes badge markup", () => {
  const html = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
  const css = fs.readFileSync(path.join(WEB_DIR, "admin.css"), "utf8");
  const appJs = fs.readFileSync(path.join(WEB_DIR, "app.js"), "utf8");

  // Liquid SVG #goo quality slider with integrated pill/circle morph & circular reset button
  assert.match(html, /id="admin-quality-bar"[^>]*role="slider"/);
  assert.match(html, /<filter id="goo"/);
  assert.match(html, /id="admin-quality-fill"/);
  assert.match(html, /id="admin-quality-goo"/);
  assert.match(html, /id="admin-quality-pill"/);
  assert.match(html, /id="admin-quality-val"[^>]*class="admin-quality-svg-label"/);
  assert.match(html, /id="admin-quality-auto-btn"/);
  assert.match(css, /\.goo-fill\s*\{\s*filter:\s*url\(#goo\);/);
  assert.match(css, /\.admin-quality-reset-btn\s*\{[\s\S]*border-radius:\s*999px;/);

  // Admin Logs toolbar uses 4 crisp icon buttons instead of Actions dropdown
  assert.doesNotMatch(html, /id="admin-logs-actions-host"/);
  assert.match(html, /id="admin-logs-follow-btn"[^>]*logs-icon-btn/);
  assert.match(html, /id="admin-logs-wrap-btn"[^>]*logs-icon-btn/);
  assert.match(html, /id="admin-logs-export-btn"[^>]*logs-icon-btn/);
  assert.match(html, /id="admin-logs-clear-btn"[^>]*logs-icon-btn/);

  // Compact Notes slide counter integrated inside notes-card-wrap (no bulky notes-pane-meta row)
  assert.doesNotMatch(html, /class="notes-pane-meta"/);
  assert.match(html, /class="notes-card-wrap"/);
  assert.match(html, /id="notes-slide-badge"[^>]*is-compact/);

  // Real-time Standby (orange) -> Offline/Quit (red) transition with deduplicated single toast
  assert.match(appJs, /let standbyMissCount = 0;/);
  assert.match(appJs, /function notifyConnectionTransition\(/);
  assert.match(appJs, /function startOfflinePoll\(/);
});
