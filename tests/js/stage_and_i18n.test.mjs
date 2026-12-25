import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { installDomEnv } from "./_dom_mock.mjs";
import { getLocale, isRtlLocale, isRtlText, setLocale, t } from "../../src/slider/web/i18n.js";
import {
  applyColorTheme,
  createStageUiController,
  detectDeepLinkView,
} from "../../src/slider/web/stage_ui.js";

describe("Stage interactivity, themes, and i18n", () => {
  it("supports multi-language bundles and RTL direction toggling", () => {
    const { doc } = installDomEnv();
    doc.documentElement = { lang: "en", dir: "ltr", dataset: {} };
    doc.querySelectorAll = () => [];

    setLocale("ar");
    assert.equal(getLocale(), "ar");
    assert.equal(isRtlLocale("ar"), true);
    assert.equal(doc.documentElement.dir, "rtl");
    assert.equal(t("settings"), "الإعدادات");

    setLocale("en");
    assert.equal(doc.documentElement.dir, "ltr");
    assert.equal(t("settings"), "Settings");

    assert.equal(isRtlText("مرحبا بالعالم"), true);
    assert.equal(isRtlText("שלום"), true);
    assert.equal(isRtlText("Hello world"), false);
  });

  it("detects deep-link views and persists light/dark/system themes", () => {
    const { doc, storage } = installDomEnv();
    doc.documentElement = { lang: "en", dir: "ltr", dataset: {} };
    doc.querySelector = () => null;

    assert.equal(detectDeepLinkView("/tok/qa"), "qa");
    assert.equal(detectDeepLinkView("/tok/confidence/"), "confidence");
    assert.equal(detectDeepLinkView("/tok/captions"), "captions");
    assert.equal(detectDeepLinkView("/tok/", "?view=confidence"), "confidence");
    assert.equal(detectDeepLinkView("/tok/"), "presenter");

    applyColorTheme("light");
    assert.equal(doc.documentElement.dataset.theme, "light");
    assert.equal(storage.get("slider_theme"), "light");

    applyColorTheme("dark");
    assert.equal(doc.documentElement.dataset.theme, "dark");
  });

  it("renders stage handoff banner and ephemeral reactions counters", () => {
    const { doc } = installDomEnv();
    doc.documentElement = { lang: "en", dir: "ltr", dataset: {} };
    doc.querySelector = () => null;
    doc.querySelectorAll = () => [];

    const reactionsBar = doc.getElementById("reactions-bar");
    const btnUp = doc.createElement("button");
    btnUp.setAttribute("data-reaction", "thumbs_up");
    const cntUp = doc.createElement("span");
    cntUp.setAttribute("data-reaction-count", "thumbs_up");
    cntUp.textContent = "0";
    btnUp.appendChild(cntUp);
    reactionsBar.appendChild(btnUp);

    const ctrl = createStageUiController({
      basePath: "/tok",
      isAdminRoute: () => false,
      showToast() {},
      haptic() {},
      getMyClientIp: () => "10.0.0.1",
      getIsAdmin: () => true,
    });

    ctrl.renderReactions({ enabled: true, counts: { thumbs_up: 7 } });
    assert.equal(cntUp.textContent, "7");
    assert.equal(btnUp.classList.contains("has-pulses"), true);

    ctrl.renderHandoff({
      enabled: true,
      peer_count: 2,
      active_ip: "10.0.0.1",
      active_name: "Host",
      next_ip: "10.0.0.2",
      next_name: "Alice",
      queue: [{ ip: "10.0.0.2", name: "Alice", note: "" }],
    });
    const banner = doc.getElementById("handoff-banner");
    const bannerText = doc.getElementById("handoff-banner-text");
    assert.equal(banner.hidden, false);
    assert.match(bannerText.textContent, /Alice/);
  });
});
