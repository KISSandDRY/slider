// Client list filtering/rendering, connected-device trust picker, and Trusted MAC store UI

import { el, enhanceSelectDropdown } from "./dom_utils.js";
import { t } from "./i18n.js";
import { matchesSearchQuery } from "./search_utils.js";

const ROLE_FILTERS = ["admin", "moderator", "presenter", "viewer"];
const ROLE_ORDER = { host: 0, admin: 1, moderator: 2, presenter: 3, client: 3, viewer: 4 };

export function formatDurationHuman(seconds) {
  const num = Number(seconds);
  if (!Number.isFinite(num) || num < 0) return "—";
  const sec = Math.floor(num);
  if (sec < 3) return "Just now";
  if (sec < 60) return `${sec}s ago`;
  const days = Math.floor(sec / 86400);
  const remD = sec % 86400;
  const hrs = Math.floor(remD / 3600);
  const remH = remD % 3600;
  const mins = Math.floor(remH / 60);
  const s = remH % 60;
  if (days > 0) return hrs > 0 ? `${days}d ${hrs}h ago` : `${days}d ago`;
  if (hrs > 0) return mins > 0 ? `${hrs}h ${mins}m ago` : `${hrs}h ago`;
  return s > 0 ? `${mins}m ${s}s ago` : `${mins}m ago`;
}

export function formatRemainingShort(seconds) {
  const sec = Math.max(0, Math.floor(Number(seconds) || 0));
  if (sec < 60) return `${sec}s`;
  const mins = Math.floor(sec / 60);
  const s = sec % 60;
  return s > 0 ? `${mins}m ${s}s` : `${mins}m`;
}

export function inferDeviceType(client) {
  if (client && typeof client.device_type === "string" && client.device_type) {
    return client.device_type;
  }
  const dev = String((client && client.device) || "").toLowerCase();
  if (dev.includes("ipad") || dev.includes("tablet")) return "tablet";
  if (dev.includes("android") || dev.includes("iphone") || dev.includes("ios") || dev.includes("mobile")) {
    return "mobile";
  }
  if (dev.includes("mac") || dev.includes("chromeos") || dev.includes("laptop")) return "laptop";
  if (dev.includes("windows") || dev.includes("linux") || dev.includes("desktop")) return "desktop";
  return "desktop";
}

function buildDeviceTypeIcon(deviceType) {
  const wrap = el("span", { className: `device-type-icon is-${deviceType}`, "aria-hidden": "true" });
  if (typeof document === "undefined" || typeof document.createElementNS !== "function") {
    return wrap;
  }
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  const add = (tag, attrs) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    svg.appendChild(n);
  };
  if (deviceType === "mobile") {
    add("rect", { x: 7, y: 2.5, width: 10, height: 19, rx: 2.5 });
    add("line", { x1: 11, y1: 18, x2: 13, y2: 18 });
  } else if (deviceType === "tablet") {
    add("rect", { x: 4, y: 3, width: 16, height: 18, rx: 2.5 });
    add("line", { x1: 11, y1: 17.5, x2: 13, y2: 17.5 });
  } else if (deviceType === "laptop") {
    add("rect", { x: 4, y: 4, width: 16, height: 11, rx: 2 });
    add("path", { d: "M2 19h20" });
  } else {
    add("rect", { x: 3, y: 4, width: 18, height: 12, rx: 2 });
    add("line", { x1: 8, y1: 20, x2: 16, y2: 20 });
    add("line", { x1: 12, y1: 16, x2: 12, y2: 20 });
  }
  wrap.appendChild(svg);
  return wrap;
}

export function sortClientsList(clients, sortBy = "last_active") {
  const arr = [...clients];
  arr.sort((a, b) => {
    const onlineDiff = Number(Boolean(b.online)) - Number(Boolean(a.online));
    if (sortBy === "requests") {
      return (Number(b.requests) || 0) - (Number(a.requests) || 0) || onlineDiff;
    }
    if (sortBy === "rate") {
      return (Number(b.action_rate) || 0) - (Number(a.action_rate) || 0) || onlineDiff;
    }
    if (sortBy === "name") {
      const na = String(a.display_name || a.hostname || a.ip || "");
      const nb = String(b.display_name || b.hostname || b.ip || "");
      return na.localeCompare(nb);
    }
    if (sortBy === "role") {
      const ra = ROLE_ORDER[a.role] ?? 5;
      const rb = ROLE_ORDER[b.role] ?? 5;
      return ra - rb || onlineDiff;
    }
    // Default: online first, then most recently active
    return onlineDiff || (Number(a.last_seen_ago_s) || 0) - (Number(b.last_seen_ago_s) || 0);
  });
  return arr;
}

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
    titleEl.textContent = `${t("trusted_macs", "Trusted MACs")} (${trustedDevices.length})`;
  }
  if (statusEl) {
    statusEl.className = `device-badge ${trustStoreEnabled ? "is-trusted" : "is-offline"}`;
    statusEl.textContent = trustStoreEnabled ? t("active", "Active") : t("disabled", "Disabled");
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
      text: t("untrust", "Untrust"),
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

function buildClientMetaEl(client) {
  const metaWrap = el("div", { className: "device-meta" });
  const vendorPart = client.vendor ? ` (${client.vendor})` : "";
  if (client.mac) {
    metaWrap.appendChild(el("span", { className: "device-meta-seg", text: `MAC: ${client.mac}${vendorPart}` }));
  } else {
    const macSpan = el("span", { className: "device-meta-seg device-meta-mac-na" });
    macSpan.appendChild(el("span", { text: "MAC: N/A" }));
    const reason =
      client.mac_unavailable_reason ||
      "MAC addresses are only visible on the same Layer-2 LAN subnet; routers, VPNs, or OS privacy controls hide remote MACs.";
    macSpan.appendChild(
      el("button", {
        type: "button",
        className: "help-tip-btn help-tip-inline",
        "aria-label": "Why MAC is unavailable",
        dataset: { help: reason },
        text: "?",
      })
    );
    metaWrap.appendChild(macSpan);
  }
  const actText = client.last_action ? `Last: ${client.last_action}` : "No actions yet";
  const rateVal = Number(client.action_rate) || 0;
  const strokeVal = Number(client.paint_strokes) || 0;
  const tail = [actText, `${client.requests ?? 0} reqs`];
  if (rateVal > 0) tail.push(`${rateVal}/min`);
  if (strokeVal > 0) tail.push(`${strokeVal} ${strokeVal === 1 ? "stroke" : "strokes"}`);
  tail.push(formatDurationHuman(client.last_seen_ago_s));
  metaWrap.appendChild(el("span", { className: "device-meta-seg", text: ` • ${tail.join(" • ")}` }));
  return metaWrap;
}

function buildClientBadges(client) {
  const badges = el("div", { className: "device-badges" });
  if (client.role !== "host") {
    badges.appendChild(
      el("span", {
        className: `device-badge ${client.online ? "is-online" : "is-offline"}`,
        text: client.online ? t("online", "Online") : t("left", "Left"),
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
    badges.appendChild(
      el("span", { className: "device-badge is-trusted", text: t("action_trust", "Trusted") })
    );
  }
  if (client.role && client.role !== "client") {
    const roleLabelMap = {
      host: t("role_host", "Host"),
      admin: t("role_admin", "Admin"),
      moderator: t("role_moderator", "Moderator"),
      presenter: t("role_presenter", "Presenter"),
      viewer: t("role_viewer", "Viewer"),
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
    const mutedTxt = t("filter_muted", "Muted");
    badges.appendChild(
      el("span", {
        className: "device-badge is-muted",
        text: remM > 0 ? `${mutedTxt} ${formatRemainingShort(remM)}` : mutedTxt,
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
    const bannedTxt = t("filter_banned", "Banned");
    badges.appendChild(
      el("span", {
        className: "device-badge is-banned",
        text: remB > 0 ? `${bannedTxt} ${formatRemainingShort(remB)}` : bannedTxt,
      })
    );
  }
  badges.appendChild(el("span", { className: "device-badge", text: client.device || "Browser" }));
  return badges;
}

let clientMenuCloserInstalled = false;

function closeAllClientMenus(exceptMenu = null) {
  if (typeof document === "undefined") {
    return;
  }
  document.querySelectorAll(".client-menu-pop:not([hidden])").forEach((menu) => {
    if (menu !== exceptMenu) {
      menu.hidden = true;
      const trig = menu.previousElementSibling;
      if (trig && typeof trig.setAttribute === "function") {
        trig.setAttribute("aria-expanded", "false");
      }
    }
  });
}

function ensureClientMenuCloser() {
  if (clientMenuCloserInstalled || typeof document === "undefined") {
    return;
  }
  clientMenuCloserInstalled = true;
  document.addEventListener("click", (e) => {
    const inside = e.target && e.target.closest ? e.target.closest(".client-menu-wrap") : null;
    if (!inside) {
      closeAllClientMenus();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeAllClientMenus();
    }
  });
}

function makeClientMenu(label, btnClass, items) {
  ensureClientMenuCloser();
  const wrap = el("div", { className: "client-menu-wrap" });
  const toggleBtn = el("button", {
    type: "button",
    className: `mini-btn client-action-btn ${btnClass || ""}`.trim(),
    text: label,
  });
  toggleBtn.setAttribute("aria-haspopup", "menu");
  toggleBtn.setAttribute("aria-expanded", "false");

  const pop = el("div", { className: "client-menu-pop", role: "menu" });
  pop.hidden = true;

  for (const item of items) {
    const mi = el("button", {
      type: "button",
      className: `client-menu-item${item.tone ? ` is-${item.tone}` : ""}`,
      role: "menuitem",
      text: item.label,
      disabled: Boolean(item.disabled),
      title: item.title || undefined,
    });
    mi.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeAllClientMenus();
      if (typeof item.onClick === "function") {
        item.onClick(toggleBtn);
      }
    });
    pop.appendChild(mi);
  }

  toggleBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const opening = pop.hidden;
    closeAllClientMenus(pop);
    pop.hidden = !opening;
    toggleBtn.setAttribute("aria-expanded", String(opening));
    if (opening && typeof toggleBtn.getBoundingClientRect === "function") {
      pop.classList.remove("is-open-up", "is-align-left");
      const trigRect = toggleBtn.getBoundingClientRect();
      const popRect = pop.getBoundingClientRect();
      const vh = typeof window !== "undefined" ? window.innerHeight || 640 : 640;
      const spaceBelow = vh - trigRect.bottom - 10;
      const spaceAbove = trigRect.top - 10;
      const popH = popRect.height || 140;
      if (spaceBelow < popH && spaceAbove > spaceBelow) {
        pop.classList.add("is-open-up");
      }
      if (popRect.left < 8) {
        pop.classList.add("is-align-left");
      }
    }
  });

  wrap.append(toggleBtn, pop);
  return wrap;
}

function buildClientCard(
  client,
  {
    pendingTransferState,
    adminMode,
    trustStoreEnabled,
    postAdmin,
    confirmAction,
    isSelf = false,
    viewerIsHost = false,
  }
) {
  const displayName = client.display_name || client.hostname || client.ip;
  const showIpSub = Boolean(client.ip && displayName !== client.ip);
  const isManageable =
    !isSelf &&
    client.role !== "host" &&
    (client.role === "client" ||
      client.role === "presenter" ||
      client.role === "moderator" ||
      client.role === "viewer" ||
      (viewerIsHost && client.role === "admin"));
  const strokeCount = Number(client.paint_strokes) || 0;
  const badges = buildClientBadges(client);
  if (isSelf) {
    badges.insertBefore(
      el("span", { className: "device-badge is-self", text: t("you_this_device", "You") }),
      badges.firstChild
    );
  }
  const normalizedRole =
    client.role === "client" ? "presenter" : client.role || "presenter";
  const roleCardClass =
    normalizedRole === "admin" ||
    normalizedRole === "moderator" ||
    normalizedRole === "presenter" ||
    normalizedRole === "viewer"
      ? ` role-card-${normalizedRole}`
      : "";
  const devType = inferDeviceType(client);
  const identEl = el(
    "div",
    { className: "device-identity" },
    buildDeviceTypeIcon(devType),
    el(
      "div",
      { className: "device-name-block" },
      el("span", {
        className: "device-ip",
        text: displayName,
        title: client.hostname ? `${client.hostname} — ${client.ip}` : client.ip,
      }),
      showIpSub ? el("span", { className: "device-ip-sub", text: client.ip }) : null
    )
  );
  const card = el(
    "div",
    {
      className: `device-card${isSelf ? " is-self-card" : ""}${roleCardClass}${!client.online && client.role !== "host" ? " is-offline-card" : ""}`,
      dataset: { clientIp: client.ip || "" },
    },
    el("div", { className: "device-row" }, identEl, badges),
    buildClientMetaEl(client)
  );

  if (client.role !== "host" && !isSelf) {
    const actionsRow = el("div", { className: "device-actions device-actions-compact" });

    if (isManageable) {
      const curRole =
        client.role === "admin" || client.role === "moderator" || client.role === "viewer"
          ? client.role
          : "presenter";
      const roleSelect = el("select", {
        className: "log-level-select client-role-select",
        "aria-label": `Role for ${client.display_name || client.ip}`,
      });
      const roleChoices =
        curRole === "admin"
          ? [
              ["admin", t("role_admin", "Admin")],
              ["presenter", t("role_presenter", "Presenter")],
              ["moderator", t("role_moderator", "Moderator")],
              ["viewer", t("role_viewer", "Viewer")],
            ]
          : [
              ["presenter", t("role_presenter", "Presenter")],
              ["moderator", t("role_moderator", "Moderator")],
              ["viewer", t("role_viewer", "Viewer")],
            ];
      for (const [rKey, rLabel] of roleChoices) {
        const opt = el("option", { value: rKey, text: rLabel });
        if (rKey === curRole) {
          opt.selected = true;
        }
        roleSelect.appendChild(opt);
      }
      roleSelect.value = curRole;
      roleSelect.addEventListener("change", () => {
        const nextRole = roleSelect.value;
        if (!nextRole || nextRole === curRole) {
          return;
        }
        postAdmin(
          "clients/role",
          { ip: client.ip, role: nextRole },
          `${client.display_name || client.ip} set to ${nextRole}`,
          roleSelect
        );
      });
      actionsRow.appendChild(roleSelect);
      enhanceSelectDropdown(roleSelect);

      if (curRole === "presenter" || curRole === "admin") {
        if (client.muted) {
          const unmuteBtn = el("button", {
            type: "button",
            className: "mini-btn client-action-btn primary",
            text: t("action_unmute", "Unmute"),
          });
          unmuteBtn.addEventListener("click", () => {
            postAdmin(
              "clients/mute",
              { ip: client.ip, muted: false },
              `Unmuted ${client.display_name || client.ip}`,
              unmuteBtn
            );
          });
          actionsRow.appendChild(unmuteBtn);
        } else {
          actionsRow.appendChild(
            makeClientMenu(`${t("action_mute", "Mute")} ▾`, "warn", [
              {
                label: t("action_mute", "Mute (until unmuted)"),
                tone: "warn",
                onClick: (btn) =>
                  postAdmin(
                    "clients/mute",
                    { ip: client.ip, muted: true },
                    `Muted ${client.display_name || client.ip}`,
                    btn
                  ),
              },
              {
                label: "Mute 2 min",
                tone: "warn",
                onClick: (btn) =>
                  postAdmin(
                    "clients/mute",
                    { ip: client.ip, muted: true, duration_s: 120 },
                    `Muted ${client.display_name || client.ip} for 2m`,
                    btn
                  ),
              },
              {
                label: "Mute 5 min",
                tone: "warn",
                onClick: (btn) =>
                  postAdmin(
                    "clients/mute",
                    { ip: client.ip, muted: true, duration_s: 300 },
                    `Muted ${client.display_name || client.ip} for 5m`,
                    btn
                  ),
              },
            ])
          );
        }
      }
    }

    const overflowItems = [];
    if (isManageable && strokeCount > 0) {
      overflowItems.push({
        label: `${t("action_clear_paints", "Clear Paints")} (${strokeCount})`,
        tone: "warn",
        onClick: (btn) =>
          postAdmin(
            "annotations/clear-client",
            { ip: client.ip },
            `Cleared paints for ${client.display_name || client.ip}`,
            btn
          ),
      });
    }
    if (
      isManageable &&
      adminMode === "first" &&
      !client.banned &&
      client.role !== "viewer" &&
      client.role !== "admin"
    ) {
      overflowItems.push({
        label:
          pendingTransferState && pendingTransferState.target_ip === client.ip
            ? `Transferring (${pendingTransferState.expires_in_s}s)`
            : t("action_transfer_admin", "Make Admin"),
        disabled: !client.online || Boolean(pendingTransferState),
        title: client.online ? "" : "Cannot transfer: client has left",
        onClick: (btn) =>
          postAdmin(
            "transfer/request",
            { ip: client.ip },
            `Transfer confirmation sent to ${client.display_name || client.ip}`,
            btn
          ),
      });
    }
    if (trustStoreEnabled && client.mac) {
      overflowItems.push({
        label: client.trusted ? t("untrust", "Untrust MAC") : t("trust_mac", "Trust MAC"),
        tone: client.trusted ? "" : "trust",
        onClick: (btn) =>
          postAdmin(
            "trust",
            { mac: client.mac, ip: client.ip, trusted: !client.trusted },
            `${client.trusted ? "Untrusted" : "Trusted"} ${client.mac}`,
            btn
          ),
      });
    }
    if (isManageable) {
      if (!client.banned) {
        const kickBtn = el("button", {
          type: "button",
          className: "mini-btn client-action-btn warn",
          text: t("action_kick", "Kick"),
        });
        kickBtn.addEventListener("click", async () => {
          if (typeof confirmAction === "function") {
            const ok = await confirmAction({
              title: `Kick ${client.display_name || client.ip}?`,
              message: `Disconnect ${client.display_name || client.ip} (${client.ip}) and revoke their current session cookie. They can reconnect unless muted or banned.`,
              confirmLabel: "Kick Client",
              danger: false,
              triggerEl: kickBtn,
            });
            if (!ok) return;
          }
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
        className: `mini-btn client-action-btn ${client.banned ? "primary" : "danger"}`,
        text: client.banned ? t("action_unban", "Unban") : t("action_ban", "Ban"),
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

      overflowItems.push({
        label: client.paint_blocked
          ? t("action_unblock_draw", "Allow Drawing")
          : t("action_block_draw", "Block Drawing"),
        tone: client.paint_blocked ? "" : "warn",
        onClick: (btn) =>
          postAdmin(
            "clients/paint-block",
            { ip: client.ip, blocked: !client.paint_blocked },
            `${client.paint_blocked ? "Allowed" : "Blocked"} drawing for ${client.display_name || client.ip}`,
            btn
          ),
      });
    }

    if (overflowItems.length > 0) {
      actionsRow.appendChild(makeClientMenu("Actions ▾", "", overflowItems));
    }

    if (actionsRow.children.length > 0) {
      card.appendChild(actionsRow);
    }
  }
  return card;
}

function clientCardStateSig(
  client,
  pendingTransferState,
  adminMode,
  trustStoreEnabled,
  isSelf = false,
  viewerIsHost = false
) {
  const pendTarget = pendingTransferState ? pendingTransferState.target_ip : "";
  const pendSec = pendingTransferState ? pendingTransferState.expires_in_s : "";
  return [
    client.ip || "",
    client.display_name || "",
    client.hostname || "",
    client.mac || "",
    client.device || "",
    client.device_type || "",
    client.role || "",
    isSelf ? 1 : 0,
    viewerIsHost ? 1 : 0,
    client.online ? 1 : 0,
    client.ws ? 1 : 0,
    client.trusted ? 1 : 0,
    client.muted ? 1 : 0,
    Number(client.mute_remaining_s) || 0,
    client.banned ? 1 : 0,
    Number(client.ban_remaining_s) || 0,
    client.paint_blocked ? 1 : 0,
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
  myClientIp = "",
  viewerIsHost = false,
  sortBy = "last_active",
  fuzzy = false,
}) {
  const query = (searchEl ? searchEl.value : "").trim();
  const isSelfClient = (client) => {
    if (!client) return false;
    if (myClientIp && client.ip === myClientIp) return true;
    return false;
  };
  const activeRoleFilters = ROLE_FILTERS.filter((r) => activeFilters.has(r));
  const scored = [];
  for (const client of clients) {
    if (activeFilters.has("online") && !client.online) continue;
    if (activeFilters.has("offline") && client.online) continue;
    if (activeRoleFilters.length > 0) {
      const cRole = client.role === "client" ? "presenter" : client.role || "";
      if (!activeRoleFilters.includes(cRole)) continue;
    }
    if (activeFilters.has("muted") && !client.muted) continue;
    if (activeFilters.has("unmuted") && (client.muted || client.banned)) continue;
    if (activeFilters.has("banned") && !client.banned) continue;
    let score = 0;
    if (query) {
      const hay = `${client.display_name || ""} ${client.ip || ""} ${client.hostname || ""} ${client.mac || ""} ${client.vendor || ""} ${client.device || ""} ${client.role || ""} ${client.last_action || ""}`;
      const match = matchesSearchQuery(query, hay, { fuzzy });
      if (!match.matched) continue;
      score = match.score;
    }
    scored.push({ client, score });
  }
  if (fuzzy && query) {
    scored.sort((a, b) => b.score - a.score);
  }
  const filtered =
    fuzzy && query ? scored.map((entry) => entry.client) : sortClientsList(scored.map((e) => e.client), sortBy);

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

  const selfList = filtered.filter(isSelfClient);
  const otherList = filtered.filter((c) => !isSelfClient(c));

  const appendCard = (client, isSelf) => {
    const ip = client.ip || "";
    const sig = clientCardStateSig(
      client,
      pendingTransferState,
      adminMode,
      trustStoreEnabled,
      isSelf,
      viewerIsHost
    );
    const prevCard = existingCards.get(ip);
    if (prevCard && prevCard.dataset.sig === sig) {
      const oldMeta = prevCard.querySelector(".device-meta");
      const newMeta = buildClientMetaEl(client);
      if (oldMeta && oldMeta.textContent !== newMeta.textContent) {
        oldMeta.replaceChildren(...Array.from(newMeta.childNodes));
      }
      desiredNodes.push(prevCard);
    } else {
      const card = buildClientCard(client, {
        pendingTransferState,
        adminMode,
        trustStoreEnabled,
        postAdmin,
        confirmAction,
        isSelf,
        viewerIsHost,
      });
      card.dataset.sig = sig;
      desiredNodes.push(card);
    }
  };

  for (const c of selfList) {
    appendCard(c, true);
  }
  for (const c of otherList) {
    appendCard(c, false);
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
