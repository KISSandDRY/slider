import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  buildStatusSections,
  syncJoinPolicyUi,
  syncModeSwitchUi,
  updateStatusCardsInPlace,
} from "../../src/slider/web/admin_status.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

describe("admin_status.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("builds overview and desktop sections and updates values in-place", () => {
    const container = new FakeNode("div");
    const baseData = {
      mode: "presentation",
      backend: "ydotool",
      platform: "linux",
      commit: "abc1234",
      admin_mode: "first",
      uptime_s: 10,
      lock_ip: true,
      authorized_ip: "192.168.1.50",
      ws_clients: 1,
      sse_subscribers: 2,
      muted_count: 0,
      banned_count: 0,
      log_count: 15,
      window_source: "sway",
      window: { app_id: "impress", title: "Talk.odp" },
      presentation: { current_slide: 2, total_slides: 10, jump_mode: "digits_enter", deck: "Talk.odp" },
    };

    const opts = {
      clientsMuted: false,
      currentJoinPolicy: "allow",
      trustStoreEnabled: true,
      trustedCount: 1,
      onToggleMuteAll() {},
      onReleaseIpLock() {},
      onJumpToTrusted() {},
    };

    const sections1 = buildStatusSections(
      { ...baseData, host_health: { cpu_pct: 12.5, ram_used_gb: 4.2, ram_total_gb: 16.0, ram_pct: 26 } },
      opts
    );
    assert.deepEqual(
      sections1.map((s) => s.key),
      ["overview"]
    );
    const key1 = updateStatusCardsInPlace(container, sections1, "");
    assert.equal(container.children.length, 1);
    const overviewEl = container.children[0];

    // Second render with changed uptime updates text in-place without recreating section DOM
    const sections2 = buildStatusSections(
      { ...baseData, uptime_s: 42, host_health: { cpu_pct: 18.0, ram_used_gb: 4.5, ram_total_gb: 16.0, ram_pct: 28 } },
      { ...opts, clientsMuted: true }
    );
    const key2 = updateStatusCardsInPlace(container, sections2, key1);
    assert.equal(key2, key1);
    assert.equal(container.children[0], overviewEl);
    const values = overviewEl.querySelectorAll(".admin-v").map((el) => el.textContent);
    assert.ok(values.includes("42s"));
    assert.ok(values.includes("Muted"));
    assert.ok(values.includes("18.0%"));
  });

  it("syncs mode switch and join policy segmented controls", () => {
    const modeRow = new FakeNode("div");
    for (const m of ["presentation", "remote", "media"]) {
      const b = new FakeNode("button");
      b.setAttribute("data-mode", m);
      modeRow.appendChild(b);
    }
    syncModeSwitchUi(modeRow, ["presentation", "remote"], "remote");
    assert.equal(modeRow.children[0].hidden, false);
    assert.equal(modeRow.children[1].classList.contains("active"), true);
    assert.equal(modeRow.children[2].hidden, true);

    const policyRow = new FakeNode("div");
    for (const p of ["allow", "muted", "reject"]) {
      const b = new FakeNode("button");
      b.setAttribute("data-join-policy", p);
      policyRow.appendChild(b);
    }
    syncJoinPolicyUi(policyRow, "reject");
    assert.equal(policyRow.children[0].getAttribute("aria-pressed"), "false");
    assert.equal(policyRow.children[2].getAttribute("aria-pressed"), "true");
  });
});
