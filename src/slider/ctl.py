"""Detached background server launcher and second-terminal CLI control client."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
from typing import IO, Any
from urllib.parse import urlencode

from ._security import const_eq, format_host_for_url, sanitize_terminal_text
from .config import MODE_ALIASES
from .instance_lock import SingleInstanceLock
from .log_buffer import LOG_LEVELS
from .network import render_terminal_qr
from .session_file import (
    LocalSessionInfo,
    default_daemon_log_path,
    default_session_path,
    is_pid_alive,
    read_session_file,
    remove_session_if_pid,
    terminate_pid,
)
from .tui import run_tui_loop

CONTROL_SUBCOMMANDS: tuple[str, ...] = (
    "ctl",
    "status",
    "qr",
    "logs",
    "clients",
    "mode",
    "mute",
    "unmute",
    "kick",
    "ban",
    "unban",
    "policy",
    "unlock",
    "attach",
    "stop",
)


class ControlError(RuntimeError):
    """Raised when no live local server session exists or an admin RPC fails."""


def _der_sha256_colon(der_cert: bytes) -> str:
    digest = hashlib.sha256(der_cert).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def read_active_session(*, session_path: Path | None = None) -> LocalSessionInfo:
    """Return the active local ``LocalSessionInfo``, clearing stale crashed session files."""
    info = read_session_file(path=session_path)
    if info is None:
        raise ControlError("No running Slider session found. Start one or use '--background'.")
    if not is_pid_alive(info.pid):
        remove_session_if_pid(info.pid, path=session_path)
        raise ControlError(
            f"Found stale session file for exited PID {info.pid}; cleaned it up. Start Slider again."
        )
    return info


class LoopbackControlClient:
    """Authenticated HTTP/TLS-pinned client for controlling a running local Slider instance."""

    def __init__(self, session: LocalSessionInfo, *, timeout: float = 4.0) -> None:
        self.session = session
        self.timeout = timeout

    def _open_connection(self) -> http.client.HTTPConnection:
        host = self.session.connect_host or "127.0.0.1"
        if not self.session.is_tls:
            return http.client.HTTPConnection(host, self.session.port, timeout=self.timeout)

        if not self.session.tls_sha256:
            raise ControlError(
                "Refusing TLS control connection without a pinned certificate fingerprint."
            )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        conn = http.client.HTTPSConnection(host, self.session.port, timeout=self.timeout, context=ctx)
        conn.connect()
        sock = conn.sock
        der = sock.getpeercert(binary_form=True) if sock is not None else None
        if not der:
            conn.close()
            raise ControlError("Server did not present a TLS certificate.")
        actual_fp = _der_sha256_colon(der)
        if not const_eq(actual_fp, self.session.tls_sha256):
            conn.close()
            raise ControlError("Server TLS fingerprint mismatch; refusing control request.")
        return conn

    def _request_json(
        self,
        method: str,
        api_subpath: str,
        *,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        path = f"/{self.session.token}/{api_subpath.lstrip('/')}"
        headers = {
            "X-Slider-Ctl": self.session.ctl_secret,
            "Accept": "application/json",
        }
        raw_body: bytes | None = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        conn: http.client.HTTPConnection | None = None
        try:
            conn = self._open_connection()
            conn.request(method, path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except ControlError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise ControlError(f"Could not reach Slider control endpoint: {exc}") from exc
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ControlError(f"Invalid JSON response (HTTP {resp.status}).") from exc
        if resp.status >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            raise ControlError(str(err or f"HTTP {resp.status}"))
        if not isinstance(data, dict):
            raise ControlError("Unexpected non-object JSON payload.")
        return data

    def get_state(self) -> dict[str, Any]:
        return self._request_json("GET", "api/admin/state")

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 250,
    ) -> dict[str, Any]:
        params = urlencode(
            {
                "since": since,
                "before": before,
                "from_start": "1" if from_start else "0",
                "level": level,
                "q": query,
                "search_mode": "fuzzy" if fuzzy else "regular",
                "limit": limit,
            }
        )
        return self._request_json("GET", f"api/admin/logs?{params}")

    def get_logs(
        self, *, since: int = 0, level: str = "ALL", limit: int = 200
    ) -> tuple[list[dict[str, Any]], int]:
        data = self.get_logs_page(since=since, level=level, limit=limit)
        entries = data.get("entries")
        latest = int(data.get("latest_seq", since))
        return (entries if isinstance(entries, list) else []), latest

    def clear_logs(self) -> int:
        data = self._request_json("POST", "api/admin/logs/clear", body={})
        return int(data.get("cleared", 0))

    def get_invite(self) -> dict[str, Any]:
        return self._request_json("GET", "api/admin/invite")

    def set_mode(self, mode: str) -> str:
        resolved = MODE_ALIASES.get(mode.strip().lower(), mode.strip().lower())
        data = self._request_json("POST", "api/admin/mode", body={"mode": resolved})
        return str(data.get("mode", resolved))

    def set_join_policy(self, policy: str) -> str:
        data = self._request_json("POST", "api/admin/policy", body={"policy": policy.strip().lower()})
        return str(data.get("join_policy", policy))

    def set_client_muted(self, target: str, muted: bool) -> str:
        cleaned = target.strip()
        if cleaned.lower() == "all":
            self._request_json("POST", "api/admin/clients/mute-all", body={"muted": muted})
            return f"All clients {'muted' if muted else 'unmuted'}"
        self._request_json("POST", "api/admin/clients/mute", body={"ip": cleaned, "muted": muted})
        return f"{cleaned} {'muted' if muted else 'unmuted'}"

    def set_client_banned(self, ip: str, banned: bool) -> str:
        cleaned = ip.strip()
        self._request_json("POST", "api/admin/clients/ban", body={"ip": cleaned, "banned": banned})
        return f"{cleaned} {'banned' if banned else 'unbanned'}"

    def kick_client(self, ip: str) -> str:
        cleaned = ip.strip()
        self._request_json("POST", "api/admin/clients/kick", body={"ip": cleaned})
        return f"{cleaned} kicked"

    def set_client_paint_blocked(self, ip: str, blocked: bool) -> str:
        cleaned = ip.strip()
        self._request_json(
            "POST", "api/admin/clients/paint-block", body={"ip": cleaned, "blocked": blocked}
        )
        return f"{cleaned} drawing {'blocked' if blocked else 'allowed'}"

    def set_lock_ip(self, locked: bool) -> bool:
        data = self._request_json("POST", "api/admin/ip-lock", body={"lock_ip": bool(locked)})
        return bool(data.get("lock_ip", locked))

    def reset_admin_claim(self) -> str | None:
        data = self._request_json("POST", "api/admin/reset-admin", body={})
        prev = data.get("previous_admin")
        return str(prev) if prev else None

    def _request_bytes(self, method: str, subpath: str) -> bytes:
        path = f"/{self.session.token}/{subpath.lstrip('/')}"
        headers = {"X-Slider-Ctl": self.session.ctl_secret}
        conn = self._open_connection()
        try:
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise ControlError(f"Could not reach running Slider server: {exc}") from exc
        finally:
            with contextlib.suppress(Exception):
                conn.close()
        if resp.status >= 400:
            raise ControlError(f"HTTP {resp.status}")
        return raw

    def release_ip_lock(self) -> str | None:
        data = self._request_json("POST", "api/admin/ip-lock/release", body={})
        rel = data.get("released")
        return str(rel) if rel else None

    def create_one_use_invite(
        self, *, role: str = "presenter", ttl_seconds: float = 120.0
    ) -> dict[str, Any]:
        data = self._request_json(
            "POST",
            "api/admin/invites",
            body={
                "ttl_seconds": max(30.0, min(86400.0, float(ttl_seconds))),
                "max_uses": 1,
                "role": role,
                "view": "qa" if role == "viewer" else "presenter",
            },
        )
        return data

    def delete_annotation_stroke(self, stroke_id: str, *, slide_key: str | None = None) -> bool:
        body: dict[str, Any] = {"stroke_id": str(stroke_id)}
        if slide_key is not None:
            body["slide_key"] = str(slide_key)
        data = self._request_json("POST", "api/admin/annotations/delete-stroke", body=body)
        return bool(data.get("deleted", data.get("ok", False)))

    def toggle_join_pin(self) -> dict[str, Any]:
        snap = self.get_state()
        raw_sec = snap.get("security")
        sec: dict[str, Any] = raw_sec if isinstance(raw_sec, dict) else {}
        raw_pin = sec.get("pin")
        pin_info: dict[str, Any] = raw_pin if isinstance(raw_pin, dict) else {}
        currently = bool(pin_info.get("enabled"))
        data = self._request_json("POST", "api/admin/security/pin", body={"enabled": not currently})
        pin_out = data.get("pin")
        return pin_out if isinstance(pin_out, dict) else {"enabled": not currently}

    def rotate_token(self, *, kick_guests: bool = False) -> dict[str, Any]:
        data = self._request_json(
            "POST",
            "api/admin/security/rotate-token",
            body={"grace_seconds": 0.0 if kick_guests else 60.0, "kick_guests": kick_guests},
        )
        new_base = str(data.get("new_base_path") or "").strip("/")
        new_tok = str(data.get("new_token") or data.get("token") or new_base or "")
        if new_tok:
            self.session.token = new_tok
            if data.get("invite_url"):
                self.session.invite_url = str(data["invite_url"])
        return data

    def panic_clear_overlay(self) -> int:
        data = self._request_json("POST", "api/admin/annotations/clear-client", body={"all": True})
        return int(data.get("removed", data.get("cleared", 0)))

    def set_feature(self, feature: str, enabled: bool) -> dict[str, Any]:
        routes: dict[str, tuple[str, dict[str, Any]]] = {
            "rehearsal": ("api/admin/rehearsal", {"action": "enable" if enabled else "disable"}),
            "handoff": ("api/admin/handoff/toggle", {"enabled": enabled}),
            "qa": ("api/admin/qa/toggle", {"enabled": enabled}),
            "qa_mod": ("api/admin/qa/moderation", {"enabled": enabled}),
            "reactions": ("api/admin/reactions/toggle", {"enabled": enabled}),
            "paint": ("api/admin/paint/toggle", {"enabled": enabled}),
            "audio": ("api/admin/audio/toggle", {"enabled": enabled}),
            "clipboard": ("api/admin/clipboard/toggle", {"enabled": enabled}),
            "mdns": ("api/admin/mdns/toggle", {"enabled": enabled}),
            "mod_delegate": ("api/admin/clients/moderator-delegation", {"enabled": enabled}),
            "privacy_audio": ("api/admin/privacy", {"mute_audio": enabled}),
            "privacy_dnd": ("api/admin/privacy", {"dnd": enabled}),
            "mute_all": ("api/admin/clients/mute-all", {"muted": enabled}),
        }
        spec = routes.get(feature.strip().lower())
        if spec is None:
            raise ValueError(f"Unknown feature {feature!r}.")
        return self._request_json("POST", spec[0], body=spec[1])

    def set_monitor(self, monitor_id: str) -> str:
        data = self._request_json("POST", "api/monitor", body={"monitor": monitor_id})
        return str(data.get("monitor", monitor_id))

    def set_auto_title_mode(self, mode: str) -> str:
        data = self._request_json("POST", "api/admin/auto-title", body={"mode": mode})
        return str(data.get("auto_title_mode", mode))

    def set_client_role(self, ip: str, role: str) -> str:
        clean_role = role.strip().lower()
        self._request_json("POST", "api/admin/clients/role", body={"ip": ip.strip(), "role": clean_role})
        return f"{ip.strip()} role set to {clean_role}"

    def set_trusted_mac(self, mac: str, trusted: bool, label: str = "") -> str:
        clean_mac = mac.strip()
        self._request_json(
            "POST",
            "api/admin/trust",
            body={"mac": clean_mac, "trusted": trusted, "label": label},
        )
        return f"{'Trusted' if trusted else 'Removed trusted'} MAC {clean_mac}"

    def purge_session_now(self) -> dict[str, Any]:
        data = self._request_json("POST", "api/admin/retention/purge", body={})
        res = data.get("purge_result")
        return res if isinstance(res, dict) else data

    def export_report(
        self,
        *,
        fmt: str = "md",
        scope: str = "combined",
        redact_pii: bool = True,
        output_path: str = "",
    ) -> Path:
        params = urlencode({"format": fmt, "scope": scope, "redact": "1" if redact_pii else "0"})
        raw = self._request_bytes("GET", f"api/admin/reports/export?{params}")
        if output_path.strip():
            dest = Path(output_path.strip()).expanduser()
        else:
            stamp = time.strftime("%Y-%m-%d-%H%M")
            suffix = f"-{scope}" if scope != "combined" else ""
            dest = Path.cwd() / f"slider-report{suffix}-{stamp}.{fmt}"
        dest.write_bytes(raw)
        return dest

    def shutdown(self) -> dict[str, Any]:
        return self._request_json("POST", "api/admin/shutdown", body={})


class HttpDaemonSource:
    """``TuiDataSource`` adapter talking to a running background server over loopback HTTP/TLS."""

    def __init__(self, client: LoopbackControlClient, *, no_qr: bool = False) -> None:
        self.client = client
        self._no_qr = no_qr

    @property
    def supports_detach(self) -> bool:
        return True

    @property
    def remote_url(self) -> str:
        sess = self.client.session
        scheme = "https" if sess.is_tls else "http"
        host = format_host_for_url(sess.connect_host or "127.0.0.1")
        return sess.invite_url or f"{scheme}://{host}:{sess.port}/{sess.token}/"

    @property
    def admin_url(self) -> str:
        return f"{self.remote_url.rstrip('/')}/admin"

    @property
    def no_qr(self) -> bool:
        return self._no_qr

    def get_snapshot(self) -> dict[str, Any]:
        snap = self.client.get_state()
        if not snap.get("invite_url"):
            snap["invite_url"] = self.remote_url
        if not snap.get("tls_sha256") and self.client.session.tls_sha256:
            snap["tls_sha256"] = self.client.session.tls_sha256
        return snap

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 250,
    ) -> dict[str, Any]:
        return self.client.get_logs_page(
            since=since,
            before=before,
            from_start=from_start,
            level=min_level,
            query=query,
            fuzzy=fuzzy,
            limit=limit,
        )

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]:
        return self.client.get_logs(since=since, level=min_level, limit=limit)

    def clear_logs(self) -> int:
        return self.client.clear_logs()

    def set_mode(self, mode: str) -> str:
        return self.client.set_mode(mode)

    def set_join_policy(self, policy: str) -> str:
        return self.client.set_join_policy(policy)

    def set_client_muted(self, target: str, muted: bool) -> str:
        return self.client.set_client_muted(target, muted)

    def set_client_banned(self, ip: str, banned: bool) -> str:
        return self.client.set_client_banned(ip, banned)

    def kick_client(self, ip: str) -> str:
        return self.client.kick_client(ip)

    def set_lock_ip(self, locked: bool) -> bool:
        return self.client.set_lock_ip(locked)

    def reset_admin_claim(self) -> str | None:
        return self.client.reset_admin_claim()

    def release_ip_lock(self) -> str | None:
        return self.client.release_ip_lock()

    def create_one_use_invite(self, *, role: str = "presenter") -> str:
        res = self.client.create_one_use_invite(role=role)
        return str(res.get("url") or "") if isinstance(res, dict) else str(res or "")

    def toggle_join_pin(self) -> dict[str, Any]:
        return self.client.toggle_join_pin()

    def rotate_token(self, *, kick_guests: bool = False) -> dict[str, Any]:
        return self.client.rotate_token(kick_guests=kick_guests)

    def panic_clear_overlay(self) -> int:
        return self.client.panic_clear_overlay()

    def set_feature(self, feature: str, enabled: bool) -> dict[str, Any]:
        return self.client.set_feature(feature, enabled)

    def set_monitor(self, monitor_id: str) -> str:
        return self.client.set_monitor(monitor_id)

    def set_auto_title_mode(self, mode: str) -> str:
        return self.client.set_auto_title_mode(mode)

    def set_client_role(self, ip: str, role: str) -> str:
        return self.client.set_client_role(ip, role)

    def set_trusted_mac(self, mac: str, trusted: bool, label: str = "") -> str:
        return self.client.set_trusted_mac(mac, trusted, label=label)

    def purge_session_now(self) -> dict[str, Any]:
        return self.client.purge_session_now()

    def export_report(
        self,
        *,
        fmt: str = "md",
        scope: str = "combined",
        redact_pii: bool = True,
        output_path: str = "",
    ) -> Path:
        return self.client.export_report(
            fmt=fmt, scope=scope, redact_pii=redact_pii, output_path=output_path
        )

    def request_shutdown(self) -> None:
        self.client.shutdown()


_DAEMON_SKIP_FLAGS = frozenset({"-d", "--background", "--gui", "--no-gui", "--tui", "--_daemon-child"})
_VALUE_TAKING_FLAGS = frozenset(
    {
        "-c",
        "--config",
        "-m",
        "--mode",
        "-b",
        "--backend",
        "--host",
        "--port",
        "--token",
        "--title",
        "--deck",
        "--slide",
        "--monitor",
        "--jump-mode",
        "--target-minutes",
        "--mdns-name",
        "--admin-mode",
        "--admin-password",
        "--join-pin",
        "--transfer-password",
        "--transfer-timeout",
        "--join-policy",
        "--trust-proxy",
        "--webhook",
        "--webhook-secret",
        "--trust-store",
        "--tls-cert",
        "--tls-key",
        "--log-file",
        "--log-level",
    }
)
_DAEMON_SECRET_FLAG_ENV: dict[str, str] = {
    "--token": "SLIDER_TOKEN",
    "--admin-password": "SLIDER_ADMIN_PASSWORD",
    "--transfer-password": "SLIDER_TRANSFER_PASSWORD",
}


def split_daemon_secret_flags(argv: Sequence[str]) -> tuple[list[str], dict[str, str]]:
    """Move secret CLI flag values out of *argv* into ``SLIDER_*`` environment variables."""
    cleaned: list[str] = []
    secret_env: dict[str, str] = {}
    idx = 0
    n = len(argv)
    while idx < n:
        tok = argv[idx]
        if tok == "--":
            cleaned.extend(argv[idx:])
            break
        if tok in _DAEMON_SECRET_FLAG_ENV and idx + 1 < n:
            secret_env[_DAEMON_SECRET_FLAG_ENV[tok]] = argv[idx + 1]
            idx += 2
            continue
        matched_eq = False
        for flag, env_key in _DAEMON_SECRET_FLAG_ENV.items():
            prefix = f"{flag}="
            if tok.startswith(prefix):
                secret_env[env_key] = tok[len(prefix) :]
                matched_eq = True
                break
        if matched_eq:
            idx += 1
            continue
        cleaned.append(tok)
        if tok in _VALUE_TAKING_FLAGS and idx + 1 < n:
            cleaned.append(argv[idx + 1])
            idx += 2
            continue
        idx += 1
    return cleaned, secret_env


def build_daemon_child_argv(
    raw_argv: Sequence[str],
    *,
    executable: str | None = None,
    frozen: bool | None = None,
) -> list[str]:
    """Translate user CLI flags into detached background child command arguments."""
    filtered: list[str] = []
    idx = 0
    n = len(raw_argv)
    while idx < n:
        tok = raw_argv[idx]
        if tok == "--":
            filtered.extend(raw_argv[idx:])
            break
        if tok in _DAEMON_SKIP_FLAGS:
            idx += 1
            continue
        filtered.append(tok)
        if tok in _VALUE_TAKING_FLAGS and idx + 1 < n:
            filtered.append(raw_argv[idx + 1])
            idx += 2
            continue
        idx += 1
    filtered.append("--_daemon-child")

    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    exe = executable or sys.executable
    if is_frozen:
        return [exe, *filtered]
    return [exe, "-m", "slider", *filtered]


def _read_log_tail(log_path: Path, max_lines: int = 25) -> str:
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-max_lines:])


def launch_background_server(
    raw_argv: Sequence[str],
    *,
    session_path: Path | None = None,
    log_path: Path | None = None,
    no_qr: bool = False,
    quiet: bool = False,
    wait_timeout_s: float = 12.0,
    out: IO[str] | None = None,
) -> int:
    """Launch Slider detached in the background, optionally print connection info/QR, and return."""
    stream = out if out is not None else sys.stdout
    sess_file = session_path or default_session_path()
    existing = read_session_file(path=sess_file)
    if existing is not None and is_pid_alive(existing.pid):
        print(
            f"Slider is already running (PID {existing.pid}, {existing.invite_url}).\n"
            "Run 'slider status', 'slider attach', or 'slider stop' first.",
            file=sys.stderr,
        )
        return 1

    target_log = log_path or default_daemon_log_path()
    target_log.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(target_log.parent, 0o700)

    safe_argv, secret_env = split_daemon_secret_flags(raw_argv)
    cmd = build_daemon_child_argv(safe_argv)
    env = os.environ.copy()
    env.update(secret_env)
    repo_src = str(Path(__file__).resolve().parents[1])
    if not getattr(sys, "frozen", False):
        prev_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{repo_src}{os.pathsep}{prev_py}" if prev_py else repo_src

    creationflags = 0
    popen_extra: dict[str, Any] = {}
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | getattr(
            subprocess, "DETACHED_PROCESS", 0x08
        )
        popen_extra["creationflags"] = creationflags
    else:
        popen_extra["start_new_session"] = True

    open_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    log_fd = os.open(target_log, open_flags, 0o600)
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.fchmod(log_fd, 0o600)
    with os.fdopen(log_fd, "w", encoding="utf-8") as log_fp:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            env=env,
            close_fds=True,
            **popen_extra,
        )

    deadline = time.monotonic() + wait_timeout_s
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            tail = _read_log_tail(target_log)
            print(f"Background server failed to start (exit code {rc}).", file=sys.stderr)
            if tail:
                print(tail, file=sys.stderr)
            return rc if rc != 0 else 1

        info = read_session_file(path=sess_file)
        if info is not None and info.pid == proc.pid:
            if quiet:
                return 0
            url = info.invite_url
            print("=" * 56, file=stream)
            print(
                f"Slider running in background (PID {info.pid}) | Mode: {info.mode}",
                file=stream,
            )
            print("=" * 56, file=stream)
            print(f"Remote URL:    {url}", file=stream)
            print(f"Admin Console: {url.rstrip('/')}/admin", file=stream)
            if info.tls_sha256:
                print(f"TLS SHA-256:   {info.tls_sha256}", file=stream)
            print(f"Server log:    {target_log}", file=stream)
            if not no_qr:
                qr = render_terminal_qr(url)
                if qr:
                    print("\nScan QR code:", file=stream)
                    print(qr, file=stream)
            print(
                "\nControl commands: 'slider status', 'logs -f', 'attach', 'mode <name>', 'stop'",
                file=stream,
                flush=True,
            )
            return 0
        time.sleep(0.1)

    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.SubprocessError):
            proc.wait(timeout=2.0)
    print(
        f"Timed out waiting for background server (PID {proc.pid}) to write {sess_file}.\n"
        f"Check log: {target_log}",
        file=sys.stderr,
    )
    return 1


def build_ctl_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slider ctl",
        description="Inspect or control a running background Slider server.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show server URL, mode, security, and live counts.")
    p_status.add_argument("--json", action="store_true", help="Output raw admin state JSON.")

    sub.add_parser("qr", help="Display Remote URL, Admin URL, and scannable terminal QR code.")

    p_logs = sub.add_parser("logs", help="View or follow buffered server logs.")
    p_logs.add_argument("-f", "--follow", action="store_true", help="Stream new logs continuously.")
    p_logs.add_argument("--tail", type=int, default=50, help="Initial entries to show (default: 50).")
    p_logs.add_argument(
        "--level",
        choices=LOG_LEVELS,
        default="ALL",
        help="Minimum log level filter.",
    )

    p_clients = sub.add_parser("clients", help="List observed client devices.")
    p_clients.add_argument("--json", action="store_true", help="Output clients array as JSON.")

    p_mode = sub.add_parser("mode", help="Switch active mode live.")
    p_mode.add_argument("target_mode", help="presentation | remote | media | navigation | simple")

    p_mute = sub.add_parser("mute", help="Mute a client IP or 'all'.")
    p_mute.add_argument("target", help="Client IP address or 'all'.")

    p_unmute = sub.add_parser("unmute", help="Unmute a client IP or 'all'.")
    p_unmute.add_argument("target", help="Client IP address or 'all'.")

    p_kick = sub.add_parser("kick", help="Disconnect a client IP without permanently banning it.")
    p_kick.add_argument("ip", help="Client IP address.")

    p_ban = sub.add_parser("ban", help="Ban a client IP.")
    p_ban.add_argument("ip", help="Client IP address.")

    p_unban = sub.add_parser("unban", help="Unban a client IP.")
    p_unban.add_argument("ip", help="Client IP address.")

    p_policy = sub.add_parser("policy", help="Set default policy for newly joining clients.")
    p_policy.add_argument("value", choices=("allow", "viewer", "muted", "reject"))

    sub.add_parser("unlock", help="Release the current first-device IP lock.")

    sub.add_parser("attach", help="Attach the Interactive Terminal UI to the running server.")

    sub.add_parser("stop", help="Gracefully shut down the running background Slider server.")
    return parser


def _print_log_entry(entry: dict[str, Any], out: IO[str]) -> None:
    ts = sanitize_terminal_text(str(entry.get("ts", "")))
    lvl = sanitize_terminal_text(str(entry.get("level", "INFO")))
    mod = sanitize_terminal_text(str(entry.get("logger", "")))
    msg = sanitize_terminal_text(str(entry.get("message", "")))
    prefix = f"{mod}: " if mod else ""
    print(f"{ts} [{lvl}] {prefix}{msg}", file=out, flush=True)


def _ctl_status(
    client: LoopbackControlClient, sess: LocalSessionInfo, args: argparse.Namespace, stream: IO[str]
) -> int:
    snap = client.get_state()
    if args.json:
        out_payload = dict(snap)
        out_payload["status"] = "running"
        out_payload["running"] = True
        out_payload["standby"] = False
        out_payload["pid"] = sess.pid
        print(json.dumps(out_payload, indent=2), file=stream)
        return 0
    url = snap.get("invite_url") or sess.invite_url
    clients = [c for c in snap.get("clients", []) if c.get("role") != "host"]
    online = sum(1 for c in clients if c.get("online"))
    ver_label = snap.get("version_full") or snap.get("version")
    print(f"Slider v{ver_label} — Running (PID {sess.pid})", file=stream)
    print(f"  Mode:       {snap.get('mode')} | Backend: {snap.get('backend')}", file=stream)
    print(f"  Remote URL: {url}", file=stream)
    print(f"  Admin URL:  {str(url).rstrip('/')}/admin", file=stream)
    print(
        f"  Clients:    {online} online / {len(clients)} seen (WS: {snap.get('ws_clients', 0)})",
        file=stream,
    )
    lock_txt = (snap.get("authorized_ip") or "Waiting") if snap.get("lock_ip") else "Disabled"
    print(
        f"  Security:   IP Lock={lock_txt} | Policy={snap.get('join_policy')} | Admin={snap.get('admin_mode')}",
        file=stream,
    )
    if snap.get("tls_sha256"):
        print(f"  TLS PIN:    {snap.get('tls_sha256')}", file=stream)
    return 0


def _detect_standby_holder_pid(*, session_path: Path | None = None) -> int | None:
    """Return live PID holding ``slider.lock`` when the GUI is open in Standby without a server."""
    lock_path = (session_path.parent / "slider.lock") if session_path is not None else None
    lock = SingleInstanceLock(path=lock_path)
    holder = lock.holder_pid()
    if holder is None or holder == os.getpid() or not is_pid_alive(holder):
        return None
    if lock.try_acquire():
        lock.release()
        return None
    return holder


def _ctl_qr(
    client: LoopbackControlClient, sess: LocalSessionInfo, _args: argparse.Namespace, stream: IO[str]
) -> int:
    invite = client.get_invite()
    url = str(invite.get("url") or sess.invite_url)
    print(f"Remote URL:    {url}", file=stream)
    print(f"Admin Console: {url.rstrip('/')}/admin", file=stream)
    qr = render_terminal_qr(url)
    if qr:
        print(f"\n{qr}", file=stream)
    return 0


def _ctl_logs(
    client: LoopbackControlClient, _sess: LocalSessionInfo, args: argparse.Namespace, stream: IO[str]
) -> int:
    entries, latest = client.get_logs(since=0, level=args.level, limit=max(1, args.tail))
    for entry in entries:
        _print_log_entry(entry, stream)
    if not args.follow:
        return 0
    try:
        while True:
            time.sleep(0.4)
            more, latest = client.get_logs(since=latest, level=args.level, limit=200)
            for entry in more:
                _print_log_entry(entry, stream)
    except KeyboardInterrupt:
        return 0


def _ctl_clients(
    client: LoopbackControlClient, _sess: LocalSessionInfo, args: argparse.Namespace, stream: IO[str]
) -> int:
    snap = client.get_state()
    clients = snap.get("clients", [])
    if args.json:
        print(json.dumps(clients, indent=2), file=stream)
        return 0
    if not clients:
        print("No clients observed yet.", file=stream)
        return 0
    for c in clients:
        flags = (
            ",".join(
                f
                for f in (
                    "muted" if c.get("muted") else "",
                    "banned" if c.get("banned") else "",
                    "trusted" if c.get("trusted") else "",
                )
                if f
            )
            or "ok"
        )
        status = "ws" if c.get("ws") else ("online" if c.get("online") else "left")
        c_ip = sanitize_terminal_text(str(c.get("ip", "?")))
        c_host = sanitize_terminal_text(str(c.get("hostname") or "-"))
        c_mac = sanitize_terminal_text(str(c.get("mac") or "-"))
        c_role = sanitize_terminal_text(str(c.get("role", "client")))
        c_last = sanitize_terminal_text(str(c.get("last_action") or ""))
        print(
            f"{c_ip:15s} {c_host:16s} {c_mac:17s} {status:6s} {c_role:6s} [{flags}] {c_last}",
            file=stream,
        )
    return 0


def _ctl_stop(
    client: LoopbackControlClient,
    sess: LocalSessionInfo,
    *,
    session_path: Path | None,
    stream: IO[str],
    err_stream: IO[str],
) -> int:
    entered_standby = False
    try:
        resp = client.shutdown()
        entered_standby = bool(isinstance(resp, dict) and resp.get("standby"))
    except ControlError:
        terminate_pid(sess.pid)

    if entered_standby:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = read_session_file(path=session_path)
            if cur is None or cur.pid != sess.pid:
                break
            time.sleep(0.08)
        remove_session_if_pid(sess.pid, path=session_path)
        print(f"Stopped Slider server (PID {sess.pid}; GUI kept open in Standby).", file=stream)
        return 0

    for wait_s, should_signal in ((5.0, False), (2.0, True)):
        if should_signal and is_pid_alive(sess.pid):
            terminate_pid(sess.pid)
        deadline = time.monotonic() + wait_s
        while is_pid_alive(sess.pid) and time.monotonic() < deadline:
            time.sleep(0.1)
    if is_pid_alive(sess.pid):
        print(
            f"Slider (PID {sess.pid}) did not exit after stop signal; session file preserved.",
            file=err_stream,
        )
        return 1
    remove_session_if_pid(sess.pid, path=session_path)
    print(f"Stopped Slider (PID {sess.pid}).", file=stream)
    return 0


def _dispatch_ctl_command(
    client: LoopbackControlClient,
    sess: LocalSessionInfo,
    args: argparse.Namespace,
    *,
    session_path: Path | None,
    stream: IO[str],
    err_stream: IO[str],
) -> int:
    handlers: dict[
        str, Callable[[LoopbackControlClient, LocalSessionInfo, argparse.Namespace, IO[str]], int]
    ] = {
        "status": _ctl_status,
        "qr": _ctl_qr,
        "logs": _ctl_logs,
        "clients": _ctl_clients,
    }
    handler = handlers.get(args.command)
    if handler is not None:
        return handler(client, sess, args, stream)
    if args.command == "mode":
        print(f"Mode switched to '{client.set_mode(args.target_mode)}'.", file=stream)
    elif args.command in ("mute", "unmute"):
        print(client.set_client_muted(args.target, args.command == "mute"), file=stream)
    elif args.command == "kick":
        print(client.kick_client(args.ip), file=stream)
    elif args.command in ("ban", "unban"):
        print(client.set_client_banned(args.ip, args.command == "ban"), file=stream)
    elif args.command == "policy":
        print(f"Join policy set to '{client.set_join_policy(args.value)}'.", file=stream)
    elif args.command == "unlock":
        rel = client.release_ip_lock()
        print(f"Released IP lock ({rel or 'none'}).", file=stream)
    elif args.command == "attach":
        src = HttpDaemonSource(client)
        if run_tui_loop(src, silence_logging=False):
            print("Detached from Slider.", file=stream)
        else:
            # User stopped the server from inside the attached TUI: wait briefly for exit or standby.
            deadline = time.monotonic() + 4.0
            while is_pid_alive(sess.pid) and time.monotonic() < deadline:
                cur = read_session_file(path=session_path)
                if cur is None or cur.pid != sess.pid:
                    break
                time.sleep(0.08)
            if not is_pid_alive(sess.pid):
                remove_session_if_pid(sess.pid, path=session_path)
                print(f"Stopped Slider (PID {sess.pid}).", file=stream)
            else:
                print(f"Stopped Slider server (PID {sess.pid}; GUI kept open in Standby).", file=stream)
    elif args.command == "stop":
        return _ctl_stop(client, sess, session_path=session_path, stream=stream, err_stream=err_stream)
    return 0


def ctl_main(
    argv: Sequence[str],
    *,
    session_path: Path | None = None,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
) -> int:
    """Execute a CLI control command against the active background server."""
    stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    tokens = list(argv)
    if tokens and tokens[0] == "ctl":
        tokens = tokens[1:]
    if not tokens:
        build_ctl_parser().print_help(stream)
        return 0

    args = build_ctl_parser().parse_args(tokens)
    try:
        sess = read_active_session(session_path=session_path)
    except ControlError as exc:
        if args.command == "status":
            standby_pid = _detect_standby_holder_pid(session_path=session_path)
            if standby_pid is not None:
                if args.json:
                    print(
                        json.dumps(
                            {
                                "status": "standby",
                                "running": False,
                                "standby": True,
                                "pid": standby_pid,
                            },
                            indent=2,
                        ),
                        file=stream,
                    )
                else:
                    print(
                        f"Slider — Standby (GUI running, PID {standby_pid}; server stopped).",
                        file=stream,
                    )
                return 0
            if args.json:
                print(
                    json.dumps(
                        {"status": "stopped", "running": False, "standby": False, "pid": None},
                        indent=2,
                    ),
                    file=stream,
                )
                return 1
            print("Slider — Stopped (no running server or Standby GUI found).", file=stream)
            return 1
        print(str(exc), file=err_stream)
        return 1

    client = LoopbackControlClient(sess)
    try:
        return _dispatch_ctl_command(
            client, sess, args, session_path=session_path, stream=stream, err_stream=err_stream
        )
    except ControlError as exc:
        print(f"Control error: {exc}", file=err_stream)
        return 1
