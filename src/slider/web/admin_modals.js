// Admin Console modals: Share QR Invite, Admin Role Transfer prompt, and Confirmation dialog

import { enhanceSelectDropdown, isModalVisible } from "./dom_utils.js";
import { t } from "./i18n.js";

export function createAdminModalsController({
  basePath,
  isAdminRoute,
  isAdmin = () => true,
  openModal,
  closeModal,
  showToast,
  postAdmin,
  onAdminAccepted,
  getMyClientIp,
}) {
  const checkAdminRoute =
    typeof isAdminRoute === "function" ? isAdminRoute : () => Boolean(isAdminRoute);
  const checkIsAdmin = typeof isAdmin === "function" ? isAdmin : () => Boolean(isAdmin);

  const adminInviteBtn = document.getElementById("admin-invite-btn");
  const inviteModal = document.getElementById("invite-modal");
  const inviteLockBanner = document.getElementById("invite-lock-banner");
  const inviteUnlockBtn = document.getElementById("invite-unlock-btn");
  const inviteModeSeg = document.getElementById("invite-mode-seg");
  const invitePresetBar = document.getElementById("invite-preset-bar");
  const inviteRoleHint = document.getElementById("invite-role-hint");
  const inviteAdminClaimedBanner = document.getElementById("invite-admin-claimed-banner");
  const inviteResetAdminBtn = document.getElementById("invite-reset-admin-btn");
  const inviteOneUseRow = document.getElementById("invite-oneuse-row");
  const inviteOneUseTtlSelect = document.getElementById("invite-oneuse-ttl-select");
  const inviteOneUseTtlDropdown = enhanceSelectDropdown(inviteOneUseTtlSelect);
  const inviteOneUseMintBtn = document.getElementById("invite-oneuse-mint-btn");
  const inviteQrFrame = document.getElementById("invite-qr-frame");
  const inviteUrlInput = document.getElementById("invite-url-input");
  const inviteCopyBtn = document.getElementById("invite-copy-btn");
  const inviteMdnsRow = document.getElementById("invite-mdns-row");
  const inviteMdnsInput = document.getElementById("invite-mdns-input");
  const inviteMdnsCopyBtn = document.getElementById("invite-mdns-copy-btn");

  const transferModal = document.getElementById("transfer-modal");
  const transferModalDesc = document.getElementById("transfer-modal-desc");
  const transferAcceptForm = document.getElementById("transfer-accept-form");
  const transferPassInput = document.getElementById("transfer-pass-input");
  const transferError = document.getElementById("transfer-error");
  const transferAcceptBtn = document.getElementById("transfer-accept-btn");
  const transferDeclineBtn = document.getElementById("transfer-decline-btn");

  const confirmModal = document.getElementById("confirm-modal");
  const confirmBackdrop = document.getElementById("confirm-modal-backdrop");
  const confirmTitleEl = document.getElementById("confirm-modal-title");
  const confirmDescEl = document.getElementById("confirm-modal-desc");
  const confirmCancelBtn = document.getElementById("confirm-cancel-btn");
  const confirmOkBtn = document.getElementById("confirm-ok-btn");

  let activePromptTransferId = null;
  let dismissedTransferId = null;
  let transferCountdownTimer = null;
  let transferExpiresAtMs = 0;
  let pendingConfirmResolve = null;

  function settleConfirm(result, { fromPopstate = false } = {}) {
    const resolve = pendingConfirmResolve;
    pendingConfirmResolve = null;
    if (confirmModal && !confirmModal.hidden) {
      if (closeModal) {
        closeModal(confirmModal, { fromPopstate });
      } else {
        confirmModal.hidden = true;
      }
    }
    if (typeof resolve === "function") {
      resolve(Boolean(result));
    }
  }

  function confirmAction({
    title = "Confirm action",
    description = "",
    message = "",
    confirmLabel = "Confirm",
    danger = true,
    triggerEl = null,
  } = {}) {
    if (!confirmModal) {
      return Promise.resolve(true);
    }
    if (pendingConfirmResolve) {
      pendingConfirmResolve(false);
      pendingConfirmResolve = null;
    }
    if (confirmTitleEl) {
      confirmTitleEl.textContent = title;
    }
    if (confirmDescEl) {
      confirmDescEl.textContent = description || message;
    }
    if (confirmOkBtn) {
      confirmOkBtn.textContent = confirmLabel;
      confirmOkBtn.className = `mini-btn client-action-btn ${danger ? "danger" : "primary"}`;
    }
    return new Promise((resolve) => {
      pendingConfirmResolve = resolve;
      if (openModal) {
        openModal(confirmModal, triggerEl);
      } else {
        confirmModal.hidden = false;
      }
    });
  }

  if (confirmCancelBtn) {
    confirmCancelBtn.addEventListener("click", () => settleConfirm(false));
  }
  if (confirmBackdrop) {
    confirmBackdrop.addEventListener("click", () => settleConfirm(false));
  }
  if (confirmOkBtn) {
    confirmOkBtn.addEventListener("click", () => settleConfirm(true));
  }

  let activeInviteMode = "roles"; // "roles" | "oneuse"
  let activeInviteKind = "preset";
  let activeInviteVal = "presenter";
  let lastInviteAdminClaimed = false;

  function syncInviteRoleHint() {
    const isOneUse = activeInviteMode === "oneuse";
    if (inviteRoleHint) {
      inviteRoleHint.hidden = isOneUse;
      if (!isOneUse) {
        if (activeInviteKind === "preset") {
          inviteRoleHint.textContent = t(
            "invite_hint_auto",
            "First device claims Admin; additional devices join under the room's Join Policy."
          );
        } else if (activeInviteVal === "admin") {
          inviteRoleHint.textContent = t(
            "invite_hint_admin",
            "Grants Admin to the first scanner only — blocked for other devices until Reset Admin."
          );
        } else if (activeInviteVal === "presenter") {
          inviteRoleHint.textContent = t(
            "invite_hint_copres",
            "Joins directly as Co-Presenter (slides, pointer, and stage handoff)."
          );
        } else if (activeInviteVal === "moderator") {
          inviteRoleHint.textContent = t(
            "invite_hint_mod",
            "Joins directly as Moderator (Live Q&A approval and drawing moderation)."
          );
        } else {
          inviteRoleHint.textContent = t(
            "invite_hint_viewer",
            "Joins directly as read-only Viewer with Live Q&A access."
          );
        }
      }
    }
    if (inviteAdminClaimedBanner) {
      inviteAdminClaimedBanner.hidden = !(
        !isOneUse &&
        activeInviteKind === "role" &&
        activeInviteVal === "admin" &&
        lastInviteAdminClaimed
      );
    }
  }

  function renderInviteQr(qrSvg, altText = "QR code to join remote") {
    if (!inviteQrFrame) {
      return;
    }
    inviteQrFrame.replaceChildren();
    if (qrSvg) {
      const qrImg = document.createElement("img");
      qrImg.id = "invite-qr-img";
      qrImg.className = "invite-qr-img";
      qrImg.alt = altText;
      qrImg.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(qrSvg)}`;
      inviteQrFrame.appendChild(qrImg);
      inviteQrFrame.hidden = false;
    } else {
      inviteQrFrame.hidden = true;
    }
  }

  function syncInviteModeUi() {
    const isOneUse = activeInviteMode === "oneuse";
    if (inviteModeSeg) {
      inviteModeSeg.querySelectorAll("[data-invite-mode]").forEach((btn) => {
        const match = btn.getAttribute("data-invite-mode") === activeInviteMode;
        btn.classList.toggle("active", match);
        btn.setAttribute("aria-selected", String(match));
      });
    }
    if (inviteResetAdminBtn) {
    inviteResetAdminBtn.addEventListener("click", async () => {
      const ok = await confirmAction({
        title: "Reset Admin claim?",
        message: "Releases the current Admin so another device can claim Admin with the new QR.",
        confirmLabel: "Reset Admin",
        danger: true,
        triggerEl: inviteResetAdminBtn,
      });
      if (!ok) return;
      await postAdmin("reset-admin", {}, "Admin claim reset", inviteResetAdminBtn);
      loadInvitePayload({ open: false });
    });
  }

  if (invitePresetBar) {
      invitePresetBar.hidden = isOneUse;
    }
    if (inviteOneUseRow) {
      inviteOneUseRow.hidden = !isOneUse;
    }
    if (inviteOneUseTtlDropdown) {
      inviteOneUseTtlDropdown.sync();
    }
    syncInviteRoleHint();
  }

  async function mintViewerOneUseInvite({ open = false, triggerEl = null } = {}) {
    const ttl = Math.max(30, Number(inviteOneUseTtlSelect && inviteOneUseTtlSelect.value) || 120);
    const res = await postAdmin(
      "invites",
      { ttl_seconds: ttl, max_uses: 1, role: "viewer", view: "presenter", bypass_pin: true },
      "Created 1-use Viewer invite",
      triggerEl || inviteOneUseMintBtn
    );
    if (res && res.url) {
      if (inviteUrlInput) inviteUrlInput.value = res.url;
      if (inviteMdnsRow) inviteMdnsRow.hidden = true;
      renderInviteQr(res.qr_svg, "One-use Viewer QR invite");
      if (open) {
        if (openModal) {
          openModal(inviteModal, triggerEl || adminInviteBtn);
        } else if (inviteModal) {
          inviteModal.hidden = false;
        }
      }
    }
  }

  async function loadInvitePayload({ open = false } = {}) {
    if (!inviteModal || !checkIsAdmin()) {
      return;
    }
    syncInviteModeUi();
    if (activeInviteMode === "oneuse") {
      await mintViewerOneUseInvite({ open });
      return;
    }
    const qs =
      activeInviteKind === "role"
        ? `?role=${encodeURIComponent(activeInviteVal)}`
        : `?preset=${encodeURIComponent(activeInviteVal)}`;
    try {
      const resp = await fetch(`${basePath}/api/admin/invite${qs}`);
      const data = await resp.json().catch(() => ({}));
      if (!checkAdminRoute() || !checkIsAdmin()) {
        return;
      }
      if (!resp.ok) {
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      if (inviteUrlInput) {
        inviteUrlInput.value = data.url || "";
      }
      if (inviteMdnsRow && inviteMdnsInput) {
        const mdnsVal = data.mdns_url || "";
        inviteMdnsInput.value = mdnsVal;
        inviteMdnsRow.hidden = !mdnsVal;
      }
      renderInviteQr(data.qr_svg, "QR code to join remote");
      lastInviteAdminClaimed = Boolean(data.admin_claimed);
      syncInviteRoleHint();
      if (inviteLockBanner) {
        inviteLockBanner.hidden = !data.lock_ip;
      }
      if (open) {
        if (openModal) {
          openModal(inviteModal, adminInviteBtn);
        } else {
          inviteModal.hidden = false;
        }
      }
    } catch (_) {
      showToast("Failed to load share QR");
    }
  }

  async function openInviteModal() {
    activeInviteMode = "roles";
    await loadInvitePayload({ open: true });
  }

  if (inviteModeSeg) {
    inviteModeSeg.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-invite-mode]") : null;
      if (!btn) return;
      const nextMode = btn.getAttribute("data-invite-mode") === "oneuse" ? "oneuse" : "roles";
      if (nextMode === activeInviteMode) {
        return;
      }
      activeInviteMode = nextMode;
      loadInvitePayload({ open: false });
    });
  }

  if (inviteOneUseMintBtn) {
    inviteOneUseMintBtn.addEventListener("click", () => {
      activeInviteMode = "oneuse";
      syncInviteModeUi();
      mintViewerOneUseInvite({ open: false, triggerEl: inviteOneUseMintBtn });
    });
  }

  if (inviteResetAdminBtn) {
    inviteResetAdminBtn.addEventListener("click", async () => {
      const ok = await confirmAction({
        title: "Reset Admin claim?",
        message: "Releases the current Admin so another device can claim Admin with the new QR.",
        confirmLabel: "Reset Admin",
        danger: true,
        triggerEl: inviteResetAdminBtn,
      });
      if (!ok) return;
      await postAdmin("reset-admin", {}, "Admin claim reset", inviteResetAdminBtn);
      loadInvitePayload({ open: false });
    });
  }

  if (invitePresetBar) {
    invitePresetBar.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-invite-kind]") : null;
      if (!btn) return;
      activeInviteMode = "roles";
      activeInviteKind = btn.getAttribute("data-invite-kind") || "preset";
      activeInviteVal = btn.getAttribute("data-invite-val") || "presenter";
      for (const chip of invitePresetBar.querySelectorAll("[data-invite-kind]")) {
        const active =
          chip.getAttribute("data-invite-kind") === activeInviteKind &&
          chip.getAttribute("data-invite-val") === activeInviteVal;
        chip.classList.toggle("active", active);
        chip.setAttribute("aria-pressed", String(active));
      }
      loadInvitePayload({ open: false });
    });
  }

  function closeAllAdminModals() {
    settleConfirm(false, { fromPopstate: true });
    if (inviteModal && !inviteModal.hidden) {
      if (closeModal) {
        closeModal(inviteModal, { fromPopstate: true });
      } else {
        inviteModal.hidden = true;
      }
    }
    if (inviteUrlInput) inviteUrlInput.value = "";
    if (inviteMdnsInput) inviteMdnsInput.value = "";
    if (inviteQrFrame) inviteQrFrame.replaceChildren();
  }

  function closeTransferPrompt({ fromPopstate = false, dismissed = false } = {}) {
    clearInterval(transferCountdownTimer);
    transferCountdownTimer = null;
    if (dismissed && activePromptTransferId !== null) {
      dismissedTransferId = activePromptTransferId;
    }
    activePromptTransferId = null;
    if (transferModal && !transferModal.hidden) {
      if (closeModal) {
        closeModal(transferModal, { fromPopstate });
      } else {
        transferModal.hidden = true;
      }
    }
  }

  function updateTransferCountdownText() {
    if (!transferAcceptBtn) {
      return;
    }
    const rem = Math.max(0, Math.ceil((transferExpiresAtMs - Date.now()) / 1000));
    transferAcceptBtn.textContent = rem > 0 ? `Accept (${rem}s)` : "Accept";
    if (rem <= 0) {
      closeTransferPrompt();
    }
  }

  function handleTransferPrompt(pending) {
    if (!transferModal || checkAdminRoute()) {
      return;
    }
    const myClientIp = getMyClientIp ? getMyClientIp() : "";
    const isForMe = Boolean(
      pending && (pending.for_me || (myClientIp && pending.target_ip === myClientIp))
    );
    if (!isForMe) {
      dismissedTransferId = null;
      closeTransferPrompt();
      return;
    }
    const expiresSec = typeof pending.expires_in_s === "number" ? pending.expires_in_s : 20;
    if (expiresSec <= 0) {
      closeTransferPrompt();
      return;
    }
    if (dismissedTransferId !== null && dismissedTransferId === pending.id) {
      return;
    }
    transferExpiresAtMs = Date.now() + expiresSec * 1000;
    if (activePromptTransferId !== pending.id) {
      dismissedTransferId = null;
      activePromptTransferId = pending.id;
      if (transferModalDesc) {
        transferModalDesc.textContent = `${pending.from_ip || "Current Admin"} wants to transfer Admin rights to your device (${pending.target_ip}).`;
      }
      if (transferPassInput) {
        const needsPw = Boolean(pending.requires_password);
        transferPassInput.hidden = !needsPw;
        transferPassInput.required = needsPw;
        transferPassInput.value = "";
      }
      if (transferError) {
        transferError.hidden = true;
        transferError.textContent = "";
      }
      if (openModal) {
        openModal(transferModal);
      } else {
        transferModal.hidden = false;
      }
      clearInterval(transferCountdownTimer);
      transferCountdownTimer = setInterval(updateTransferCountdownText, 500);
    }
    updateTransferCountdownText();
  }

  async function submitTransferResponse(accept) {
    if (!transferAcceptBtn || !transferDeclineBtn) {
      return;
    }
    transferAcceptBtn.disabled = true;
    transferDeclineBtn.disabled = true;
    if (transferError) {
      transferError.hidden = true;
    }
    try {
      const resp = await fetch(`${basePath}/api/admin/transfer/respond`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          accept,
          password: transferPassInput && !transferPassInput.hidden ? transferPassInput.value : "",
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if ((resp.status === 403 || resp.status === 429) && transferError) {
          transferError.textContent = data.error || "Incorrect transfer password.";
          transferError.hidden = false;
          if (transferPassInput && !transferPassInput.hidden) {
            transferPassInput.focus();
          }
          return;
        }
        closeTransferPrompt();
        showToast(data.error || `HTTP ${resp.status}`);
        return;
      }
      closeTransferPrompt();
      if (data.accepted && data.is_admin) {
        if (onAdminAccepted) {
          onAdminAccepted();
        }
        showToast("Admin rights accepted");
      } else {
        showToast(data.message || "Admin transfer declined");
      }
    } catch (_) {
      showToast("Transfer request failed");
    } finally {
      transferAcceptBtn.disabled = false;
      transferDeclineBtn.disabled = false;
    }
  }

  if (adminInviteBtn) {
    adminInviteBtn.addEventListener("click", openInviteModal);
  }
  if (inviteUnlockBtn) {
    inviteUnlockBtn.addEventListener("click", async () => {
      const res = await postAdmin(
        "ip-lock",
        { lock_ip: false },
        "Multi-device access enabled",
        inviteUnlockBtn
      );
      if (res && inviteLockBanner) {
        const locked = res.state && typeof res.state.lock_ip === "boolean" ? res.state.lock_ip : res.lock_ip;
        inviteLockBanner.hidden = !locked;
      }
    });
  }

  function syncLockIp(locked) {
    if (adminInviteBtn) {
      adminInviteBtn.hidden = Boolean(locked);
    }
    if (inviteLockBanner) {
      inviteLockBanner.hidden = !locked;
    }
  }

  async function copyInputValue(inputEl, successMsg) {
    const val = inputEl ? inputEl.value : "";
    if (!val) {
      return;
    }
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(val);
        showToast(successMsg);
      } else {
        inputEl.focus();
        inputEl.setSelectionRange(0, val.length);
        const ok = typeof document.execCommand === "function" && document.execCommand("copy");
        showToast(ok ? successMsg : "Select & copy URL");
      }
    } catch (_) {
      inputEl.focus();
      inputEl.setSelectionRange(0, val.length);
      showToast("Select & copy URL");
    }
  }

  if (inviteCopyBtn && inviteUrlInput) {
    inviteCopyBtn.addEventListener("click", () => copyInputValue(inviteUrlInput, "Invite URL copied"));
  }
  if (inviteMdnsCopyBtn && inviteMdnsInput) {
    inviteMdnsCopyBtn.addEventListener("click", () =>
      copyInputValue(inviteMdnsInput, "mDNS URL copied")
    );
  }

  if (transferAcceptForm) {
    transferAcceptForm.addEventListener("submit", (e) => {
      e.preventDefault();
      submitTransferResponse(true);
    });
  }
  if (transferDeclineBtn) {
    transferDeclineBtn.addEventListener("click", () => {
      submitTransferResponse(false);
    });
  }

  function showCustomInvite({
    url = "",
    qrSvg = "",
    triggerEl = null,
  } = {}) {
    if (!inviteModal) return;
    activeInviteMode = "oneuse";
    syncInviteModeUi();
    if (inviteUrlInput) inviteUrlInput.value = url;
    if (inviteMdnsRow) inviteMdnsRow.hidden = true;
    renderInviteQr(qrSvg, "One-use Viewer QR invite");
    if (openModal) {
      openModal(inviteModal, triggerEl || adminInviteBtn);
    } else {
      inviteModal.hidden = false;
    }
  }

  return {
    showCustomInvite,
    syncLockIp,
    handleTransferPrompt,
    closeTransferPrompt,
    closeAllAdminModals,
    confirmAction,
    closeConfirmModal: (opts) => settleConfirm(false, opts),
    isModalOpen: () =>
      isModalVisible(transferModal) ||
      isModalVisible(inviteModal) ||
      isModalVisible(confirmModal),
    transferModalElement: transferModal,
    inviteModalElement: inviteModal,
    confirmModalElement: confirmModal,
  };
}
