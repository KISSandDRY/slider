"""Environment diagnostics (--doctor / --json) and sanitized debug-bundle archive builder."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import contextlib
from datetime import UTC, datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
from typing import IO, Any
import zipfile

from . import __commit__, __version__, format_version
from ._security import mask_token_in_text, sanitize_terminal_text
from .backends import BackendError, detect_backend_name
from .backends.linux_ydotool import candidate_ydotool_sockets, is_unix_socket_alive
from .backends.macos import is_macos_accessibility_trusted
from .config import DEFAULT_HOST, DEFAULT_PORT
from .ctl import ControlError, LoopbackControlClient, read_active_session
from .errors import format_recovery_guide_text
from .firewall import detect_firewall_advice
from .gui_qt import detect_qt_capability
from .mdns import DEFAULT_MDNS_NAME, is_mdns_eligible_ip
from .network import detect_local_ip
from .overlay import detect_overlay_capability
from .session_file import default_daemon_log_path
from .tray import detect_tray_capability
from .window_info import WindowInspector


def collect_doctor_report(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> dict[str, Any]:
    """Collect a structured, secret-free environment diagnostics dictionary."""
    try:
        auto_backend = detect_backend_name()
        backend_error = ""
    except BackendError as exc:
        auto_backend = f"unavailable ({exc})"
        backend_error = str(exc)

    linux_info: dict[str, Any] | None = None
    if sys.platform.startswith("linux"):
        uinput = Path("/dev/uinput")
        uinput_rw = uinput.exists() and os.access(uinput, os.R_OK | os.W_OK)
        live_sockets = [str(s) for s in candidate_ydotool_sockets() if is_unix_socket_alive(s)]
        linux_info = {
            "session_type": os.environ.get("XDG_SESSION_TYPE", ""),
            "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
            "display": os.environ.get("DISPLAY", ""),
            "tools": {
                tool: shutil.which(tool)
                for tool in ("ydotool", "ydotoold", "xdotool", "wtype", "wl-copy", "xclip")
            },
            "uinput_rw": uinput_rw,
            "ydotoold_sockets": live_sockets,
        }

    tray_cap = detect_tray_capability()
    qt_cap = detect_qt_capability()
    overlay_cap = detect_overlay_capability()
    effective_port = port if port > 0 else DEFAULT_PORT
    advice = detect_firewall_advice(host, effective_port)
    inspector = WindowInspector()
    win_source = inspector.detect_source_name()
    win = inspector.get_active_window(force_refresh=True)

    preview_info: dict[str, Any]
    if sys.platform.startswith("linux"):
        preview_info = {
            "grim": shutil.which("grim") is not None,
            "import": shutil.which("import") is not None,
        }
    elif sys.platform == "win32":
        preview_info = {"backend": "win32_bitblt"}
    elif sys.platform == "darwin":
        preview_info = {"screencapture": shutil.which("screencapture") is not None}
    else:
        preview_info = {"backend": "unsupported"}

    lan_ip = detect_local_ip()
    report: dict[str, Any] = {
        "version": __version__,
        "commit": __commit__,
        "version_full": format_version(),
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "os": {"system": platform.system(), "release": platform.release(), "platform": sys.platform},
        "lan_ip": lan_ip,
        "mdns": {
            "builtin": True,
            "default_hostname": f"{DEFAULT_MDNS_NAME}.local",
            "lan_eligible": is_mdns_eligible_ip(lan_ip),
        },
        "auto_backend": auto_backend,
        "backend_error": backend_error,
        "qr": {
            "builtin": True,
            "qrcode": importlib.util.find_spec("qrcode") is not None,
            "qrencode": shutil.which("qrencode") is not None,
        },
        "tray": {
            "display": tray_cap.has_display,
            "pystray": tray_cap.has_pystray,
            "pillow": tray_cap.has_pillow,
            "tkinter": tray_cap.has_tkinter,
            "pyside6": qt_cap.has_pyside6,
            "qt_version": qt_cap.qt_version,
        },
        "tls": {
            "openssl": shutil.which("openssl"),
            "cryptography": importlib.util.find_spec("cryptography") is not None,
        },
        "firewall": (
            None
            if advice is None
            else {"manager": advice.manager, "state": advice.state, "message": advice.message}
        ),
        "window_tracker": {
            "source": win_source,
            "app_id": win.app_id,
            "title": win.title[:70] if win.title else "",
        },
        "preview": preview_info,
        "overlay": {
            "backend": overlay_cap.backend,
            "ready": overlay_cap.ready,
            "detail": overlay_cap.detail,
        },
    }
    if linux_info is not None:
        report["linux"] = linux_info
    if sys.platform == "darwin":
        report["macos_accessibility_trusted"] = is_macos_accessibility_trusted()
    return report


def run_doctor(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    as_json: bool = False,
    out: IO[str] | None = None,
) -> int:
    """Print an environment & readiness diagnostic report (human text or JSON)."""
    stream = out if out is not None else sys.stdout
    report = collect_doctor_report(host=host, port=port)
    if as_json:
        print(json.dumps(report, indent=2), file=stream)
        return 0

    print(f"Slider v{report['version_full']} Diagnostics", file=stream)
    print("-" * 48, file=stream)
    py_info = report["python"]
    os_info = report["os"]
    print(f"Python:          {py_info['version']} ({py_info['executable']})", file=stream)
    print(
        f"OS / Platform:   {os_info['system']} {os_info['release']} ({os_info['platform']})",
        file=stream,
    )
    print(f"LAN IP:          {report['lan_ip']}", file=stream)
    print(f"Auto backend:    {report['auto_backend']}", file=stream)

    linux_info = report.get("linux")
    if isinstance(linux_info, dict):
        print(f"Session type:    {linux_info['session_type'] or '<unset>'}", file=stream)
        print(f"WAYLAND_DISPLAY: {linux_info['wayland_display'] or '<unset>'}", file=stream)
        print(f"DISPLAY:         {linux_info['display'] or '<unset>'}", file=stream)
        for tool, path in linux_info["tools"].items():
            print(f"Tool {tool:10s}  {path or 'not found'}", file=stream)
        uinput_txt = "accessible (rw)" if linux_info["uinput_rw"] else "missing or no rw permission"
        print(f"/dev/uinput:     {uinput_txt}", file=stream)
        sockets = linux_info["ydotoold_sockets"]
        print(
            f"ydotoold socket: {', '.join(sockets) if sockets else 'none active (will auto-start)'}",
            file=stream,
        )

    qr_info = report["qr"]
    print(
        f"QR support:      built-in=True, qrcode={qr_info['qrcode']}, qrencode={qr_info['qrencode']}",
        file=stream,
    )
    tray_info = report["tray"]
    print(
        f"Desktop tray:    display={tray_info['display']}, pystray={tray_info['pystray']}, "
        f"pillow={tray_info['pillow']}, tkinter={tray_info['tkinter']}, "
        f"pyside6={tray_info.get('pyside6', False)}",
        file=stream,
    )
    openssl_bin = report["tls"]["openssl"]
    has_crypto = bool(report["tls"].get("cryptography"))
    tls_note = openssl_bin or ("cryptography (in-process)" if has_crypto else "not found")
    print(
        f"TLS support:     openssl={openssl_bin or 'not found'}, cryptography={has_crypto} "
        f"(auto --tls: {'ready via ' + tls_note if (openssl_bin or has_crypto) else 'install slider[tls] or openssl'})",
        file=stream,
    )

    fw = report["firewall"]
    if fw is None:
        print("Firewall:        no blocking firewall detected (or port already open)", file=stream)
    else:
        print(f"Firewall:        {fw['manager']} ({fw['state']})", file=stream)
        print(fw["message"], file=stream)

    wt = report["window_tracker"]
    win_desc = (
        f"{wt['app_id'] or '?'} | {wt['title']}"
        if wt["title"] or wt["app_id"]
        else "no active window detected"
    )
    print(f"Window tracker:  {wt['source']} ({win_desc[:70]})", file=stream)
    if "macos_accessibility_trusted" in report:
        granted = "granted" if report["macos_accessibility_trusted"] else "NOT granted"
        print(f"macOS Access.:   {granted}", file=stream)

    prev = report["preview"]
    if "grim" in prev:
        print(f"Live preview:    grim={prev['grim']}, import={prev['import']}", file=stream)
    elif prev.get("backend") == "win32_bitblt":
        print("Live preview:    win32 BitBlt/StretchBlt (built-in)", file=stream)
    elif "screencapture" in prev:
        print(f"Live preview:    screencapture={prev['screencapture']}", file=stream)
    ov = report["overlay"]
    print(f"Screen overlay:  {ov['backend']} ({ov['detail']})", file=stream)
    mdns_info = report["mdns"]
    mdns_state = "ready on LAN" if mdns_info["lan_eligible"] else "loopback only (skipped)"
    print(f"mDNS discovery:  {mdns_info['default_hostname']} ({mdns_state})", file=stream)
    print("-" * 48, file=stream)
    print(
        "Diagnostics complete (no server started). Run without --doctor to start and display the URL + QR code.",
        file=stream,
    )
    return 0


_URL_TOKEN_RE = re.compile(r"(https?://[^\s/]+/)[A-Za-z0-9._~-]{4,}(/|\b)")
_HOTSPOT_PW_RE = re.compile(r"(Password:\s*)(?:'[^']*'|\"[^\"]*\"|\S+)")
_QR_BLOCK_LINE_RE = re.compile(r"^[\s█▀▄░▒▓#]{16,}$")


def _scrub_debug_log_text(raw: str, token: str = "") -> str:
    """Scrub URL secret tokens, hotspot passwords, and QR blocks even when server is stopped."""
    masked = mask_token_in_text(raw, token) if token else raw
    masked = _URL_TOKEN_RE.sub(r"\1<token>\2", masked)
    masked = _HOTSPOT_PW_RE.sub(r"\1<redacted>", masked)
    out_lines: list[str] = []
    qr_skipped = False
    for line in masked.splitlines():
        if _QR_BLOCK_LINE_RE.match(line):
            if not qr_skipped:
                out_lines.append("<qr-redacted>")
                qr_skipped = True
            continue
        qr_skipped = False
        out_lines.append(line)
    return sanitize_terminal_text("\n".join(out_lines))


def _sanitize_debug_state(snapshot: dict[str, Any], token: str) -> dict[str, Any]:
    """Strip secret URL tokens and sensitive fields from an Admin state snapshot."""
    clean = dict(snapshot)
    for key in ("invite_url", "mdns_url"):
        if isinstance(clean.get(key), str):
            val = mask_token_in_text(clean[key], token) if token else clean[key]
            clean[key] = _URL_TOKEN_RE.sub(r"\1<token>\2", val)
    raw_role_links = clean.get("role_links")
    if isinstance(raw_role_links, dict):
        clean["role_links"] = {str(role): "<redacted>" for role in raw_role_links}
    clean.pop("ctl_secret", None)
    raw_sec = clean.get("security")
    if isinstance(raw_sec, dict):
        sec_copy = dict(raw_sec)
        raw_pin = sec_copy.get("pin")
        if isinstance(raw_pin, dict):
            pin_copy = dict(raw_pin)
            if pin_copy.get("pin"):
                pin_copy["pin"] = "<redacted>"
            sec_copy["pin"] = pin_copy
        if isinstance(sec_copy.get("invites"), list):
            sec_copy["invites"] = [
                {
                    **{k: v for k, v in inv.items() if k not in ("code", "url")},
                    "code": "<redacted>",
                }
                if isinstance(inv, dict)
                else inv
                for inv in sec_copy["invites"]
            ]
        clean["security"] = sec_copy
    raw_qa = clean.get("qa")
    if isinstance(raw_qa, dict):
        qa_copy = dict(raw_qa)
        raw_items = qa_copy.get("items")
        if isinstance(raw_items, list):
            qa_copy["items"] = [
                {k: v for k, v in item.items() if k != "client_id"} if isinstance(item, dict) else item
                for item in raw_items
            ]
        clean["qa"] = qa_copy
    raw_tel = clean.get("telemetry")
    if isinstance(raw_tel, dict):
        tel_copy = dict(raw_tel)
        raw_pc = tel_copy.get("per_client_rtt")
        if isinstance(raw_pc, dict):
            tel_copy["per_client_rtt"] = {
                f"client-{idx}": dict(val) if isinstance(val, dict) else val
                for idx, val in enumerate(raw_pc.values(), start=1)
            }
        clean["telemetry"] = tel_copy
    return clean


def _write_debug_bundle_zip(
    zf: zipfile.ZipFile,
    *,
    doctor: dict[str, Any],
    server_state: dict[str, Any],
    log_lines: list[str],
    daemon_log_tail: str,
) -> None:
    zf.writestr("doctor.json", json.dumps(doctor, indent=2) + "\n")
    zf.writestr("server_state.json", json.dumps(server_state, indent=2) + "\n")
    zf.writestr("logs.txt", ("\n".join(log_lines) + "\n") if log_lines else "(no live server logs)\n")
    zf.writestr("RECOVERY.txt", format_recovery_guide_text())
    if daemon_log_tail:
        zf.writestr("daemon_server.log", daemon_log_tail)


def create_debug_bundle_bytes(
    *,
    live_state: Any = None,
    session_path: Path | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> bytes:
    """Build a sanitized diagnostics ``.zip`` archive in memory (safe for Web/GUI downloads)."""
    doctor = collect_doctor_report(host=host, port=port)
    server_state: dict[str, Any] = {"running": False}
    log_lines: list[str] = []
    session_token = ""

    if live_state is not None:
        session_token = str(getattr(live_state.config, "token", "") or "")
        raw_snap = live_state.get_admin_snapshot()
        server_state = {"running": True, "state": _sanitize_debug_state(raw_snap, session_token)}
        page = live_state.log_buffer.snapshot_page(since=0, limit=500)
        for entry in page.get("entries") or []:
            ts = sanitize_terminal_text(str(entry.get("ts", "")))
            lvl = sanitize_terminal_text(str(entry.get("level", "INFO")))
            mod = sanitize_terminal_text(str(entry.get("logger", "")))
            msg = sanitize_terminal_text(
                mask_token_in_text(str(entry.get("message", "")), session_token)
            )
            log_lines.append(f"{ts} [{lvl}] {mod}: {msg}")
    else:
        try:
            sess = read_active_session(session_path=session_path)
            session_token = sess.token
            client = LoopbackControlClient(sess)
            raw_snap = client.get_state()
            server_state = {"running": True, "state": _sanitize_debug_state(raw_snap, session_token)}
            entries, _latest = client.get_logs(since=0, level="ALL", limit=500)
            for entry in entries:
                ts = sanitize_terminal_text(str(entry.get("ts", "")))
                lvl = sanitize_terminal_text(str(entry.get("level", "INFO")))
                mod = sanitize_terminal_text(str(entry.get("logger", "")))
                msg = sanitize_terminal_text(
                    mask_token_in_text(str(entry.get("message", "")), session_token)
                )
                log_lines.append(f"{ts} [{lvl}] {mod}: {msg}")
        except ControlError as exc:
            server_state = {"running": False, "note": str(exc)}

    daemon_log_tail = ""
    daemon_log = default_daemon_log_path()
    if daemon_log.is_file():
        with contextlib.suppress(OSError):
            raw_tail = daemon_log.read_text(encoding="utf-8", errors="replace")[-65536:]
            daemon_log_tail = _scrub_debug_log_text(raw_tail, session_token)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_debug_bundle_zip(
            zf,
            doctor=doctor,
            server_state=server_state,
            log_lines=log_lines,
            daemon_log_tail=daemon_log_tail,
        )
    return buf.getvalue()


def create_debug_bundle(
    output_path: str | Path | None = None,
    *,
    live_state: Any = None,
    session_path: Path | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> Path:
    """Create a sanitized ``.zip`` bug-report bundle with doctor report, state, and redacted logs."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    target = (
        Path(output_path).expanduser()
        if output_path is not None
        else Path.cwd() / f"slider-debug-{stamp}.zip"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    raw_zip = create_debug_bundle_bytes(
        live_state=live_state, session_path=session_path, host=host, port=port
    )
    target.write_bytes(raw_zip)
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
    return target


def debug_bundle_main(
    argv: Sequence[str],
    *,
    session_path: Path | None = None,
    out: IO[str] | None = None,
) -> int:
    """CLI handler for ``slider debug-bundle [-o path.zip]``."""
    stream = out if out is not None else sys.stdout
    parser = argparse.ArgumentParser(
        prog="slider debug-bundle",
        description="Create a sanitized ZIP archive with environment diagnostics, state, and redacted logs.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output ZIP path (default: ./slider-debug-YYYYMMDD-HHMMSS.zip).",
    )
    args = parser.parse_args(list(argv))
    archive_path = create_debug_bundle(args.output, session_path=session_path)
    print(f"Created sanitized debug bundle: {archive_path}", file=stream)
    return 0
