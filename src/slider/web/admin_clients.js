// Client list filtering/rendering, connected-device trust picker, and Trusted MAC store UI

import { el } from "./dom_utils.js";

export const FILTER_CONFLICTS = {
  online: ["offline"],
  offline: ["online"],
  muted: ["unmuted"],
  unmuted: ["muted", "banned"],
  banned: ["unmuted"],
};

export function syncClientFilterButtons(filtersEl, activeClientFilters) {
  if (!filtersEl) {
    return;
  }
  const isAll = activeClientFilters.size === 0;
  filtersEl.querySelectorAll("[data-client-filter]").forEach((btn) => {
    const key = btn.getAttribute("data-client-filter");
    const active = key === "all" ? isAll : activeClientFilters.has(key);
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
}

export function syncTrustDevicePicker(selectEl, clients, trustedDevices) {
  if (!selectEl) {
    return;
  }
  const trustedMacs = new Set(
    (Array.isArray(trustedDevices) ? trustedDevices : [])
      .map((d) => String(d.mac || "").trim().toLowerCase())
      .filter(Boolean)
  );
  const candidates = [];
  const seenMacs = new Set();
  for (const client of Array.isArray(clients) ? clients : []) {
    const mac = String(client.mac || "").trim().toLowerCase();
    if (!mac || seenMacs.has(mac) || trustedMacs.has(mac)) {
      continue;
    }
    seenMacs.add(mac);
    const label = client.hostname || client.device || client.ip || "";
    const status = client.online ? "Online" : "Left";
    const display = `${label ? `${label} (${client.ip})` : client.ip} — ${mac} [${status}]`;
    candidates.push({ mac, label, online: Boolean(client.online), ip: client.ip || "", display });
  }
  candidates.sort((a, b) => Number(b.online) - Number(a.online) || a.ip.localeCompare(b.ip));

  const sig = candidates.map((c) => `${c.mac}|${c.display}`).join("\n");
  if (selectEl.dataset.pickerSig === sig) {
    return;
  }
  const prevValue = selectEl.value || "";
  selectEl.dataset.pickerSig = sig;
  const frag = document.createDocumentFragment();
  frag.appendChild(
    el("option", {
      value: "",
      text:
        candidates.length > 0
          ? "Pick a connected device to trust…"
          : "No untrusted connected devices with MAC",
    })
  );
  for (const item of candidates) {
    frag.appendChild(
      el("option", {
        value: item.mac,
        text: item.display,
        dataset: { label: item.label },
      })
    );
  }
  selectEl.replaceChildren(frag);
  selectEl.value = candidates.some((c) => c.mac === prevValue) ? prevValue : "";
}

export function renderTrustedDevices({
  sectionEl,
  titleEl,
  statusEl,
  formEl,
  listEl,
  trustStoreEnabled,
  trustedDevices,
  lastTrustedSig,
  postAdmin,
}) {
  if (!sectionEl || !listEl) {
    return lastTrustedSig;
  }
  sectionEl.hidden = false;
  if (titleEl) {
    titleEl.textContent = `Trusted MACs (${trustedDevices.length})`;
  }
  if (statusEl) {
    statusEl.className = `device-badge ${trustStoreEnabled ? "is-trusted" : "is-offline"}`;
    statusEl.textContent = trustStoreEnabled ? "Active" : "Disabled";
  }
  if (formEl) {
    formEl.hidden = !trustStoreEnabled;
  }
  const sig = `${trustStoreEnabled ? 1 : 0}:${JSON.stringify(trustedDevices)}`;
  if (sig === lastTrustedSig) {
    return lastTrustedSig;
  }
  if (!trustStoreEnabled) {
    listEl.replaceChildren(
      el("div", { className: "device-meta", text: "Trust store is disabled (--no-trust-store)." })
    );
    return sig;
  }
  if (trustedDevices.length === 0) {
    listEl.replaceChildren(
      el("div", {
        className: "device-meta",
        text: "No trusted MACs yet. Pick a connected device or enter a MAC above.",
      })
    );
    return sig;
  }
  const frag = document.createDocumentFragment();
  for (const dev of trustedDevices) {
    const untrustBtn = el("button", {
      type: "button",
      className: "mini-btn client-action-btn danger",
      text: "Untrust",
    });
    untrustBtn.addEventListener("click", () => {
      postAdmin(
        "trust",
        { mac: dev.mac, trusted: false },
        `Removed trust for ${dev.mac}`,
        untrustBtn
      );
    });
    const row = el(
      "div",
      { className: "device-card" },
      el(
        "div",
        { className: "device-row" },
        el("span", {
          className: "device-ip",
          text: dev.label ? `${dev.label} (${dev.mac})` : dev.mac,
        }),
        untrustBtn
      ),
      dev.trusted_at
        ? el("div", { className: "device-meta", text: `Trusted at: ${dev.trusted_at}` })
        : null
    );
    frag.appendChild(row);
  }
  listEl.replaceChildren(frag);
  return sig;
}

function formatClientMeta(client) {
  const vendorPart = client.vendor ? ` (${client.vendor})` : "";
  const macText = client.mac
    ? `MAC: ${client.mac}${vendorPart}`
    : client.mac_unavailable_reason
      ? `MAC: unavailable (${client.mac_unavailable_reason})`
      : "MAC: unavailable (LAN L2 only)";
  const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
  const rateVal = Number(client.action_rate) || 0;
  const strokeVal = Number(client.paint_strokes) || 0;
  const parts = [macText, actText, `${client.requests} reqs`];
  if (rateVal > 0) {
    parts.push(`${rateVal}/min`);
  }
  if (strokeVal > 0) {
    parts.push(`${strokeVal} ${strokeVal === 1 ? "stroke" : "strokes"}`);
  }
  parts.push(`${client.last_seen_ago_s}s ago`);
  return parts.join(" • ");
}

function buildClientBadges(client) {
  const badges = el("div", { className: "device-badges" });
  if (client.role !== "host") {
    badges.appendChild(
      el("span", {
        className: `device-badge ${client.online ? "is-online" : "is-offline"}`,
        text: client.online ? "Online" : "Left",
      })
    );
    if (client.online) {
      badges.appendChild(
        el("span", {
          className: `device-badge ${client.ws ? "is-ws" : "is-http"}`,
          text: client.ws ? "WS" : "HTTP",
        })
      );
    }
  }
  if (client.trusted) {
    badges.appendChild(el("span", { className: "device-badge is-trusted", text: "Trusted" }));
  }
  if (client.role && client.role !== "client") {
    const roleLabelMap = {
      host: "Host",
      admin: "Admin",
      moderator: "Moderator",
      presenter: "Presenter",
      viewer: "Viewer",
    };
    const roleText = roleLabelMap[client.role] || client.role;
    badges.appendChild(
      el("span", {
        className: `device-badge role-${client.role}`,
        text: roleText,
      })
    );
  }
  if (client.muted && client.role !== "viewer" && client.role !== "moderator") {
    const remM = Number(client.mute_remaining_s) || 0;
    badges.appendChild(
      el("span", {
        className: "device-badge is-muted",
        text: remM > 0 ? `Muted ${remM}s` : "Muted",
      })
    );
  }
  if ((Number(client.action_rate) || 0) >= 30) {
    badges.appendChild(
      el("span", { className: "device-badge is-warn", text: `${client.action_rate}/m` })
    );
  }
  if (client.banned) {
    const remB = Number(client.ban_remaining_s) || 0;
    badges.appendChild(
      el("span", {
        className: "device-badge is-banned",
        text: remB > 0 ? `Banned ${remB}s` : "Banned",
      })
    );
  }
  badges.appendChild(el("span", { className: "device-badge", text: client.device || "Browser" }));
  return badges;
}

function buildClientCard(
  client,
  { pendingTransferState, adminMode, trustStoreEnabled, postAdmin, confirmAction }
) {
  const primaryLabel = client.display_name
    ? `${client.display_name} (${client.ip})`
    : client.hostname
      ? `${client.hostname} (${client.ip})`
      : client.ip;
  const isManageable =
    client.role === "client" ||
    client.role === "presenter" ||
    client.role === "moderator" ||
    client.role === "viewer";
  const strokeCount = Number(client.paint_strokes) || 0;
  const card = el(
    "div",
    {
      className: `device-card${!client.online && client.role !== "host" ? " is-offline-card" : ""}`,
      dataset: { clientIp: client.ip || "" },
    },
    el(
      "div",
      { className: "device-row" },
      el("span", {
        className: "device-ip",
        text: primaryLabel,
        title: client.hostname ? `${client.hostname} — ${client.ip}` : client.ip,
      }),
      buildClientBadges(client)
    ),
    el("div", { className: "device-meta", text: formatClientMeta(client) })
  );

  if (client.role !== "host") {
    const actionsRow = el("div", { className: "device-actions" });

    if (isManageable) {
      const curRole =
        client.role === "moderator" || client.role === "viewer" ? client.role : "presenter";
      const roleCycle = [
        ["presenter", "Presenter"],
        ["moderator", "Mod"],
        ["viewer", "Viewer"],
      ];
      for (const [rKey, rLabel] of roleCycle) {
        if (rKey === curRole) continue;
        const rBtn = el("button", {
          type: "button",
          className: `mini-btn client-action-btn${rKey === "moderator" ? " primary" : ""}`,
          text: `→ ${rLabel}`,
        });
        rBtn.addEventListener("click", () => {
          postAdmin(
            "clients/role",
            { ip: client.ip, role: rKey },
            `${client.display_name || client.ip} set to ${rKey}`,
            rBtn
          );
        });
        actionsRow.appendChild(rBtn);
      }

      if (curRole === "presenter") {
        const muteBtn = el("button", {
          type: "button",
          className: `mini-btn client-action-btn${client.muted ? "" : " warn"}`,
          text: client.muted ? "Unmute" : "Mute",
        });
        muteBtn.addEventListener("click", () => {
          postAdmin(
            "clients/mute",
            { ip: client.ip, muted: !client.muted },
            `${client.muted ? "Unmuted" : "Muted"} ${client.display_name || client.ip}`,
            muteBtn
          );
        });
        actionsRow.appendChild(muteBtn);

        if (!client.muted) {
          for (const [mins, label] of [
            [2, "Mute 2m"],
            [5, "Mute 5m"],
          ]) {
            const tmpBtn = el("button", {
              type: "button",
              className: "mini-btn client-action-btn warn",
              text: label,
            });
            tmpBtn.addEventListener("click", () => {
              postAdmin(
                "clients/mute",
                { ip: client.ip, muted: true, duration_s: mins * 60 },
                `Muted ${client.display_name || client.ip} for ${mins}m`,
                tmpBtn
              );
            });
            actionsRow.appendChild(tmpBtn);
          }
        }
      }

      if (strokeCount > 0) {
        const clearPaintBtn = el("button", {
          type: "button",
          className: "mini-btn client-action-btn warn",
          text: `Clear Paints (${strokeCount})`,
        });
        clearPaintBtn.addEventListener("click", () => {
          postAdmin(
            "annotations/clear-client",
            { ip: client.ip },
            `Cleared paints for ${client.display_name || client.ip}`,
            clearPaintBtn
          );
        });
        actionsRow.appendChild(clearPaintBtn);
      }

      if (adminMode === "first" && !client.banned && client.role !== "viewer") {
        const makeAdminBtn = el("button", {
          type: "button",
          className: "mini-btn client-action-btn",
          disabled: !client.online || Boolean(pendingTransferState),
          title: client.online ? undefined : "Cannot transfer: client has left",
          text:
            pendingTransferState && pendingTransferState.target_ip === client.ip
              ? `Waiting (${pendingTransferState.expires_in_s}s)`
              : "Make Admin",
        });
        makeAdminBtn.addEventListener("click", () => {
          postAdmin(
            "transfer/request",
            { ip: client.ip },
            `Transfer confirmation sent to ${client.display_name || client.ip}`,
            makeAdminBtn
          );
        });
        actionsRow.appendChild(makeAdminBtn);
      }
    }

    if (trustStoreEnabled && client.mac) {
      const trustBtn = el("button", {
        type: "button",
        className: `mini-btn client-action-btn${client.trusted ? "" : " trust"}`,
        text: client.trusted ? "Untrust MAC" : "Trust MAC",
      });
      trustBtn.addEventListener("click", () => {
        postAdmin(
          "trust",
          { mac: client.mac, ip: client.ip, trusted: !client.trusted },
          `${client.trusted ? "Untrusted" : "Trusted"} ${client.mac}`,
          trustBtn
        );
      });
      actionsRow.appendChild(trustBtn);
    }

    if (isManageable) {
      if (!client.banned) {
        const kickBtn = el("button", {
          type: "button",
          className: "mini-btn client-action-btn warn",
          text: "Kick",
        });
        kickBtn.addEventListener("click", () => {
          postAdmin(
            "clients/kick",
            { ip: client.ip },
            `Kicked ${client.display_name || client.ip}`,
            kickBtn
          );
        });
        actionsRow.appendChild(kickBtn);
      }

      const banBtn = el("button", {
        type: "button",
        className: `mini-btn client-action-btn${client.banned ? "" : " danger"}`,
        text: client.banned ? "Unban" : "Ban",
      });
      banBtn.addEventListener("click", async () => {
        if (!client.banned && typeof confirmAction === "function") {
          const ok = await confirmAction({
            title: `Ban ${client.display_name || client.ip}?`,
            message: `Disconnect ${client.display_name || client.ip} (${client.ip}) and block it from reconnecting until unbanned.`,
            confirmLabel: "Ban Client",
            danger: true,
            triggerEl: banBtn,
          });
          if (!ok) {
            return;
          }
        }
        postAdmin(
          "clients/ban",
          { ip: client.ip, banned: !client.banned },
          `${client.banned ? "Unbanned" : "Banned"} ${client.display_name || client.ip}`,
          banBtn
        );
      });
      actionsRow.appendChild(banBtn);
    }

    if (actionsRow.children.length > 0) {
      card.appendChild(actionsRow);
    }
  }
  return card;
}

function clientCardStateSig(client, pendingTransferState, adminMode, trustStoreEnabled) {
  const pendTarget = pendingTransferState ? pendingTransferState.target_ip : "";
  const pendSec = pendingTransferState ? pendingTransferState.expires_in_s : "";
  return [
    client.ip || "",
    client.display_name || "",
    client.hostname || "",
    client.mac || "",
    client.device || "",
    client.role || "",
    client.online ? 1 : 0,
    client.ws ? 1 : 0,
    client.trusted ? 1 : 0,
    client.muted ? 1 : 0,
    Number(client.mute_remaining_s) || 0,
    client.banned ? 1 : 0,
    Number(client.ban_remaining_s) || 0,
    Number(client.paint_strokes) || 0,
    (Number(client.action_rate) || 0) >= 30 ? 1 : 0,
    adminMode,
    trustStoreEnabled ? 1 : 0,
    pendTarget,
    pendTarget === client.ip ? pendSec : "",
  ].join("|");
}

export function renderFilteredClients({
  listEl,
  searchEl,
  clients,
  activeFilters,
  pendingTransferState,
  adminMode,
  trustStoreEnabled,
  postAdmin,
  confirmAction,
}) {
  const query = (searchEl ? searchEl.value : "").trim().toLowerCase();
  const filtered = clients.filter((client) => {
    if (activeFilters.has("online") && !client.online) return false;
    if (activeFilters.has("offline") && client.online) return false;
    if (activeFilters.has("viewer") && client.role !== "viewer") return false;
    if (activeFilters.has("muted") && !client.muted) return false;
    if (activeFilters.has("unmuted") && (client.muted || client.banned)) return false;
    if (activeFilters.has("banned") && !client.banned) return false;
    if (query) {
      const hay = `${client.display_name || ""} ${client.ip || ""} ${client.hostname || ""} ${client.mac || ""} ${client.vendor || ""} ${client.device || ""} ${client.role || ""} ${client.last_action || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const existingCards = new Map();
  let existingPendingBar = null;
  for (const node of Array.from(listEl.children)) {
    if (node.classList.contains("device-card") && node.dataset.clientIp) {
      existingCards.set(node.dataset.clientIp, node);
    } else if (node.classList.contains("transfer-pending-bar")) {
      existingPendingBar = node;
    }
  }

  const desiredNodes = [];
  if (pendingTransferState) {
    const barText = `Waiting for ${pendingTransferState.target_ip} to accept (${pendingTransferState.expires_in_s}s)…`;
    if (existingPendingBar) {
      const txtEl = existingPendingBar.querySelector("span");
      if (txtEl && txtEl.textContent !== barText) {
        txtEl.textContent = barText;
      }
      desiredNodes.push(existingPendingBar);
    } else {
      const cancelBtn = el("button", {
        type: "button",
        className: "mini-btn client-action-btn danger",
        text: "Cancel",
      });
      cancelBtn.addEventListener("click", () => {
        postAdmin("transfer/cancel", {}, "Transfer cancelled", cancelBtn);
      });
      desiredNodes.push(
        el("div", { className: "transfer-pending-bar" }, el("span", { text: barText }), cancelBtn)
      );
    }
  }

  if (filtered.length === 0) {
    desiredNodes.push(
      el("div", {
        className: "device-meta",
        text:
          clients.length === 0
            ? "No clients recorded yet."
            : "No clients match the selected filter.",
      })
    );
    listEl.replaceChildren(...desiredNodes);
    return;
  }

  for (const client of filtered) {
    const ip = client.ip || "";
    const sig = clientCardStateSig(client, pendingTransferState, adminMode, trustStoreEnabled);
    const metaText = formatClientMeta(client);
    const prevCard = existingCards.get(ip);
    if (prevCard && prevCard.dataset.sig === sig) {
      const metaEl = prevCard.querySelector(".device-meta");
      if (metaEl && metaEl.textContent !== metaText) {
        metaEl.textContent = metaText;
      }
      desiredNodes.push(prevCard);
    } else {
      const card = buildClientCard(client, {
        pendingTransferState,
        adminMode,
        trustStoreEnabled,
        postAdmin,
        confirmAction,
      });
      card.dataset.sig = sig;
      desiredNodes.push(card);
    }
  }

  const desiredSet = new Set(desiredNodes);
  for (const child of Array.from(listEl.childNodes)) {
    if (!desiredSet.has(child)) {
      child.remove();
    }
  }
  desiredNodes.forEach((node, idx) => {
    const cur = listEl.childNodes[idx];
    if (cur !== node) {
      listEl.insertBefore(node, cur || null);
    }
  });
}
