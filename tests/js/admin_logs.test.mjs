import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  appendLogsIncremental,
  prependLogsWithAnchor,
  renderFilteredLogs,
} from "../../src/slider/web/admin_logs.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

describe("admin_logs.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("filters logs by query and renders empty messages cleanly", () => {
    const feedEl = new FakeNode("div");
    const searchEl = new FakeNode("input");
    const logs = [
      { seq: 1, ts: "12:00:00", level: "INFO", logger: "server", message: "Connected phone" },
      { seq: 2, ts: "12:00:01", level: "ERROR", logger: "firewall", message: "Port blocked" },
    ];

    renderFilteredLogs({ feedEl, searchEl, logs });
    assert.equal(feedEl.children.length, 2);
    assert.equal(feedEl.children[0].dataset.seq, "1");

    searchEl.value = "FIREWALL";
    renderFilteredLogs({ feedEl, searchEl, logs });
    assert.equal(feedEl.children.length, 1);
    assert.equal(feedEl.children[0].dataset.seq, "2");

    searchEl.value = "nonexistent";
    renderFilteredLogs({ feedEl, searchEl, logs });
    assert.equal(feedEl.children.length, 0);
    assert.match(feedEl.textContent, /match your filter/i);
  });

  it("enforces bounded DOM window on incremental append and anchored prepend", () => {
    const feedEl = new FakeNode("div");
    feedEl.clientHeight = 100;
    feedEl.scrollTop = 0;

    const initialTrimmed = appendLogsIncremental({
      feedEl,
      newEntries: [4, 5, 6].map((seq) => ({
        seq,
        ts: "12:00:00",
        level: "INFO",
        logger: "srv",
        message: `m${seq}`,
      })),
      maxDomNodes: 4,
    });
    assert.equal(initialTrimmed, 0);
    assert.equal(feedEl.children.length, 3);

    const topTrimmed = appendLogsIncremental({
      feedEl,
      newEntries: [7, 8].map((seq) => ({
        seq,
        ts: "12:00:01",
        level: "INFO",
        logger: "srv",
        message: `m${seq}`,
      })),
      maxDomNodes: 4,
    });
    assert.equal(topTrimmed, 1);
    assert.equal(feedEl.children.length, 4);
    assert.equal(feedEl.children[0].dataset.seq, "5");
    assert.equal(feedEl.children[3].dataset.seq, "8");

    feedEl.scrollTop = 10;
    const bottomTrimmed = prependLogsWithAnchor({
      feedEl,
      olderEntries: [2, 3].map((seq) => ({
        seq,
        ts: "11:59:59",
        level: "WARNING",
        logger: "srv",
        message: `m${seq}`,
      })),
      maxDomNodes: 4,
    });
    assert.equal(bottomTrimmed, 2);
    assert.equal(feedEl.children.length, 4);
    assert.equal(feedEl.children[0].dataset.seq, "2");
    assert.equal(feedEl.scrollTop, 50);
  });
});
