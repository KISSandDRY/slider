// Client list filtering/rendering and Trusted MAC store UI for Admin Console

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
    const disabledMsg = document.createElement("div");
    disabledMsg.className = "device-meta";
    disabledMsg.textContent = "Trust store is disabled (--no-trust-store).";
    listEl.replaceChildren(disabledMsg);
    return sig;
  }
  if (trustedDevices.length === 0) {
    const emptyMsg = document.createElement("div");
    emptyMsg.className = "device-meta";
    emptyMsg.textContent = "No trusted MACs yet. Add one above or tap Trust MAC on a client card.";
    listEl.replaceChildren(emptyMsg);
    return sig;
  }
  const frag = document.createDocumentFragment();
  trustedDevices.forEach((dev) => {
    const row = document.createElement("div");
    row.className = "device-card";
    const top = document.createElement("div");
    top.className = "device-row";
    const title = document.createElement("span");
    title.className = "device-ip";
    title.textContent = dev.label ? `${dev.label} (${dev.mac})` : dev.mac;
    const untrustBtn = document.createElement("button");
    untrustBtn.type = "button";
    untrustBtn.className = "mini-btn client-action-btn danger";
    untrustBtn.textContent = "Untrust";
    untrustBtn.addEventListener("click", () => {
      postAdmin(
        "trust",
        { mac: dev.mac, trusted: false },
        `Removed trust for ${dev.mac}`,
        untrustBtn
      );
    });
    top.appendChild(title);
    top.appendChild(untrustBtn);
    row.appendChild(top);
    if (dev.trusted_at) {
      const meta = document.createElement("div");
      meta.className = "device-meta";
      meta.textContent = `Trusted at: ${dev.trusted_at}`;
      row.appendChild(meta);
    }
    frag.appendChild(row);
  });
  listEl.replaceChildren(frag);
  return sig;
}

function buildClientCard(client, { pendingTransferState, adminMode, trustStoreEnabled, postAdmin }) {
  const card = document.createElement("div");
  card.dataset.clientIp = client.ip || "";
  card.className = `device-card${!client.online && client.role !== "host" ? " is-offline-card" : ""}`;

  const topRow = document.createElement("div");
  topRow.className = "device-row";
  const ipEl = document.createElement("span");
  ipEl.className = "device-ip";
  ipEl.textContent = client.hostname ? `${client.hostname} (${client.ip})` : client.ip;

  const badges = document.createElement("div");
  badges.className = "device-badges";
  if (client.role !== "host") {
    const connBadge = document.createElement("span");
    connBadge.className = `device-badge ${client.online ? "is-online" : "is-offline"}`;
    connBadge.textContent = client.online ? "Online" : "Left";
    badges.appendChild(connBadge);
    if (client.online) {
      const txBadge = document.createElement("span");
      txBadge.className = `device-badge ${client.ws ? "is-ws" : "is-http"}`;
      txBadge.textContent = client.ws ? "WS" : "HTTP";
      badges.appendChild(txBadge);
    }
  }
  if (client.trusted) {
    const trustBadge = document.createElement("span");
    trustBadge.className = "device-badge is-trusted";
    trustBadge.textContent = "Trusted";
    badges.appendChild(trustBadge);
  }
  if (client.role && client.role !== "client") {
    const roleBadge = document.createElement("span");
    roleBadge.className = `device-badge role-${client.role}`;
    roleBadge.textContent = client.role === "host" ? "Host" : "Admin";
    badges.appendChild(roleBadge);
  }
  if (client.muted) {
    const muteBadge = document.createElement("span");
    muteBadge.className = "device-badge is-muted";
    muteBadge.textContent = "Muted";
    badges.appendChild(muteBadge);
  }
  if (client.banned) {
    const banBadge = document.createElement("span");
    banBadge.className = "device-badge is-banned";
    banBadge.textContent = "Banned";
    badges.appendChild(banBadge);
  }
  const badge = document.createElement("span");
  badge.className = "device-badge";
  badge.textContent = client.device || "Browser";
  badges.appendChild(badge);

  topRow.appendChild(ipEl);
  topRow.appendChild(badges);
  card.appendChild(topRow);

  const meta = document.createElement("div");
  meta.className = "device-meta";
  const macText = client.mac ? `MAC: ${client.mac}` : "MAC: unavailable";
  const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
  meta.textContent = `${macText} • ${actText} • ${client.requests} reqs • ${client.last_seen_ago_s}s ago`;
  card.appendChild(meta);

  if (client.role !== "host") {
    const actionsRow = document.createElement("div");
    actionsRow.className = "device-actions";

    if (client.role === "client") {
      const muteBtn = document.createElement("button");
      muteBtn.type = "button";
      muteBtn.className = `mini-btn client-action-btn${client.muted ? "" : " warn"}`;
      muteBtn.textContent = client.muted ? "Unmute" : "Mute";
      muteBtn.addEventListener("click", () => {
        postAdmin(
          "clients/mute",
          { ip: client.ip, muted: !client.muted },
          `${client.muted ? "Unmuted" : "Muted"} ${client.ip}`,
          muteBtn
        );
      });
      actionsRow.appendChild(muteBtn);

      if (adminMode === "first" && !client.banned) {
        const makeAdminBtn = document.createElement("button");
        makeAdminBtn.type = "button";
        makeAdminBtn.className = "mini-btn client-action-btn";
        const hasPending = Boolean(pendingTransferState);
        makeAdminBtn.disabled = !client.online || hasPending;
        makeAdminBtn.textContent =
          pendingTransferState && pendingTransferState.target_ip === client.ip
            ? `Waiting (${pendingTransferState.expires_in_s}s)`
            : "Make Admin";
        if (!client.online) {
          makeAdminBtn.title = "Cannot transfer: client has left";
        }
        makeAdminBtn.addEventListener("click", () => {
          postAdmin(
            "transfer/request",
            { ip: client.ip },
            `Transfer confirmation sent to ${client.ip}`,
            makeAdminBtn
          );
        });
        actionsRow.appendChild(makeAdminBtn);
      }
    }

    if (trustStoreEnabled && client.mac) {
      const trustBtn = document.createElement("button");
      trustBtn.type = "button";
      trustBtn.className = `mini-btn client-action-btn${client.trusted ? "" : " trust"}`;
      trustBtn.textContent = client.trusted ? "Untrust MAC" : "Trust MAC";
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

    if (client.role === "client") {
      const banBtn = document.createElement("button");
      banBtn.type = "button";
      banBtn.className = `mini-btn client-action-btn${client.banned ? "" : " danger"}`;
      banBtn.textContent = client.banned ? "Unban" : "Ban";
      banBtn.addEventListener("click", () => {
        postAdmin(
          "clients/ban",
          { ip: client.ip, banned: !client.banned },
          `${client.banned ? "Unbanned" : "Banned"} ${client.ip}`,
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
    client.hostname || "",
    client.mac || "",
    client.device || "",
    client.role || "",
    client.online ? 1 : 0,
    client.ws ? 1 : 0,
    client.trusted ? 1 : 0,
    client.muted ? 1 : 0,
    client.banned ? 1 : 0,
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
}) {
  const query = (searchEl ? searchEl.value : "").trim().toLowerCase();
  const filtered = clients.filter((client) => {
    if (activeFilters.has("online") && !client.online) return false;
    if (activeFilters.has("offline") && client.online) return false;
    if (activeFilters.has("muted") && !client.muted) return false;
    if (activeFilters.has("unmuted") && (client.muted || client.banned)) return false;
    if (activeFilters.has("banned") && !client.banned) return false;
    if (query) {
      const hay = `${client.ip || ""} ${client.hostname || ""} ${client.mac || ""} ${client.device || ""} ${client.role || ""} ${client.last_action || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const existingCards = new Map();
  let existingPendingBar = null;
  Array.from(listEl.children).forEach((el) => {
    if (el.classList.contains("device-card") && el.dataset.clientIp) {
      existingCards.set(el.dataset.clientIp, el);
    } else if (el.classList.contains("transfer-pending-bar")) {
      existingPendingBar = el;
    }
  });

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
      const pendingBar = document.createElement("div");
      pendingBar.className = "transfer-pending-bar";
      const txt = document.createElement("span");
      txt.textContent = barText;
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "mini-btn client-action-btn danger";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        postAdmin("transfer/cancel", {}, "Transfer cancelled", cancelBtn);
      });
      pendingBar.appendChild(txt);
      pendingBar.appendChild(cancelBtn);
      desiredNodes.push(pendingBar);
    }
  }

  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "device-meta";
    empty.textContent =
      clients.length === 0
        ? "No clients recorded yet."
        : "No clients match the selected filter.";
    desiredNodes.push(empty);
    listEl.replaceChildren(...desiredNodes);
    return;
  }

  filtered.forEach((client) => {
    const ip = client.ip || "";
    const sig = clientCardStateSig(client, pendingTransferState, adminMode, trustStoreEnabled);
    const macText = client.mac ? `MAC: ${client.mac}` : "MAC: unavailable";
    const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
    const metaText = `${macText} • ${actText} • ${client.requests} reqs • ${client.last_seen_ago_s}s ago`;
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
      });
      card.dataset.sig = sig;
      desiredNodes.push(card);
    }
  });

  // Remove stale nodes (including initial "Loading..." text nodes) not in desiredNodes,
  // then ensure exact order without detaching retained cards.
  const desiredSet = new Set(desiredNodes);
  Array.from(listEl.childNodes).forEach((child) => {
    if (!desiredSet.has(child)) {
      child.remove();
    }
  });
  desiredNodes.forEach((node, idx) => {
    const cur = listEl.childNodes[idx];
    if (cur !== node) {
      listEl.insertBefore(node, cur || null);
    }
  });
}
