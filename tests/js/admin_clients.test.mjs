import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  FILTER_CONFLICTS,
  renderFilteredClients,
  renderTrustedDevices,
  syncClientFilterButtons,
  syncTrustDevicePicker,
} from "../../src/slider/web/admin_clients.js";
import { FakeNode, installDomEnv } from "./_dom_mock.mjs";

describe("admin_clients.js", () => {
  beforeEach(() => {
    installDomEnv();
  });

  it("syncs filter toggle buttons and conflict map", () => {
    assert.deepEqual(FILTER_CONFLICTS.online, ["offline"]);
    const bar = new FakeNode("div");
    for (const key of ["all", "online", "muted"]) {
      const btn = new FakeNode("button");
      btn.setAttribute("data-client-filter", key);
      bar.appendChild(btn);
    }

    syncClientFilterButtons(bar, new Set());
    assert.equal(bar.children[0].classList.contains("active"), true);
    assert.equal(bar.children[1].classList.contains("active"), false);

    syncClientFilterButtons(bar, new Set(["online", "muted"]));
    assert.equal(bar.children[0].classList.contains("active"), false);
    assert.equal(bar.children[1].getAttribute("aria-pressed"), "true");
    assert.equal(bar.children[2].getAttribute("aria-pressed"), "true");
  });

  it("removes initial Loading text node, filters clients, and reuses unchanged cards in-place", () => {
    const listEl = new FakeNode("div");
    listEl.appendChild(globalThis.document.createTextNode("Loading..."));
    const searchEl = new FakeNode("input");
    const calls = [];
    const postAdmin = (path, body) => calls.push({ path, body });

    const clients = [
      {
        ip: "192.168.1.10",
        hostname: "phone-a",
        mac: "aa:bb:cc:dd:ee:01",
        device: "Android/Chrome",
        role: "admin",
        online: true,
        ws: true,
        trusted: true,
        muted: false,
        banned: false,
        requests: 12,
        last_seen_ago_s: 1,
      },
      {
        ip: "192.168.1.20",
        hostname: "phone-b",
        mac: "aa:bb:cc:dd:ee:02",
        device: "iPhone/Safari",
        role: "client",
        online: false,
        ws: false,
        trusted: false,
        muted: true,
        banned: false,
        requests: 4,
        last_seen_ago_s: 30,
      },
    ];

    renderFilteredClients({
      listEl,
      searchEl,
      clients,
      activeFilters: new Set(),
      pendingTransferState: null,
      adminMode: "first",
      trustStoreEnabled: true,
      postAdmin,
    });

    assert.equal(listEl.childNodes.length, 2);
    const firstCardRef = listEl.children[0];
    assert.equal(firstCardRef.dataset.clientIp, "192.168.1.10");

    // Re-rendering with only counter/timestamp changes reuses the exact same DOM card node
    clients[0].requests = 25;
    renderFilteredClients({
      listEl,
      searchEl,
      clients,
      activeFilters: new Set(),
      pendingTransferState: null,
      adminMode: "first",
      trustStoreEnabled: true,
      postAdmin,
    });
    assert.equal(listEl.children[0], firstCardRef);
    assert.match(firstCardRef.querySelector(".device-meta").textContent, /25 reqs/);

    // Filtering by muted + offline shows only phone-b
    renderFilteredClients({
      listEl,
      searchEl,
      clients,
      activeFilters: new Set(["offline", "muted"]),
      pendingTransferState: { target_ip: "192.168.1.20", expires_in_s: 15 },
      adminMode: "first",
      trustStoreEnabled: true,
      postAdmin,
    });
    assert.equal(listEl.children[0].classList.contains("transfer-pending-bar"), true);
    assert.equal(listEl.children[1].dataset.clientIp, "192.168.1.20");

    // Clicking Cancel on pending transfer bar calls transfer/cancel
    listEl.children[0].querySelector("button").click();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].path, "transfer/cancel");
  });

  it("renders trusted devices list and memoizes identical signatures", () => {
    const sectionEl = new FakeNode("div");
    const titleEl = new FakeNode("div");
    const statusEl = new FakeNode("span");
    const formEl = new FakeNode("form");
    const listEl = new FakeNode("div");
    const calls = [];
    const postAdmin = (path, body) => calls.push({ path, body });

    const devices = [{ mac: "aa:bb:cc:11:22:33", label: "Stage iPad", trusted_at: "2026-01-01" }];
    const sig1 = renderTrustedDevices({
      sectionEl,
      titleEl,
      statusEl,
      formEl,
      listEl,
      trustStoreEnabled: true,
      trustedDevices: devices,
      lastTrustedSig: "",
      postAdmin,
    });
    assert.equal(titleEl.textContent, "Trusted MACs (1)");
    assert.equal(listEl.children.length, 1);
    const firstRow = listEl.children[0];

    const sig2 = renderTrustedDevices({
      sectionEl,
      titleEl,
      statusEl,
      formEl,
      listEl,
      trustStoreEnabled: true,
      trustedDevices: devices,
      lastTrustedSig: sig1,
      postAdmin,
    });
    assert.equal(sig2, sig1);
    assert.equal(listEl.children[0], firstRow);

    firstRow.querySelector("button").click();
    assert.deepEqual(calls[0], {
      path: "trust",
      body: { mac: "aa:bb:cc:11:22:33", trusted: false },
    });
  });

  it("populates connected-device trust picker excluding already-trusted MACs and memoizes across polls", () => {
    const selectEl = new FakeNode("select");
    const clients = [
      { ip: "192.168.1.30", hostname: "tablet-b", mac: "aa:bb:cc:dd:ee:30", online: false },
      { ip: "192.168.1.10", hostname: "phone-a", mac: "aa:bb:cc:dd:ee:10", online: true },
      { ip: "192.168.1.20", hostname: "already", mac: "aa:bb:cc:dd:ee:20", online: true },
      { ip: "127.0.0.1", hostname: "localhost", mac: "", online: true },
    ];
    const trusted = [{ mac: "aa:bb:cc:dd:ee:20", label: "Already Trusted" }];

    syncTrustDevicePicker(selectEl, clients, trusted);
    assert.equal(selectEl.children.length, 3);
    assert.equal(selectEl.children[1].value, "aa:bb:cc:dd:ee:10");
    assert.equal(selectEl.children[1].dataset.label, "phone-a");
    assert.equal(selectEl.children[2].value, "aa:bb:cc:dd:ee:30");

    const optRef = selectEl.children[1];
    selectEl.value = "aa:bb:cc:dd:ee:10";
    syncTrustDevicePicker(selectEl, clients, trusted);
    assert.equal(selectEl.children[1], optRef);
    assert.equal(selectEl.value, "aa:bb:cc:dd:ee:10");
  });
});
