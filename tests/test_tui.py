"""Unit tests for the cross-platform Interactive Terminal UI (TUI)."""

from __future__ import annotations

import io
import logging
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.server import SliderHTTPServer
from slider.state import ServerState
from slider.tui import (
    DirectStateSource,
    SliderTUI,
    _ConsoleIO,
    _display_width,
    _PagedLogWindow,
    _SilencedStreamHandlers,
    _strip_ansi,
    run_tui_loop,
)


class _FakeSource:
    """In-memory TuiDataSource for unit-testing SliderTUI and run_tui_loop."""

    def __init__(self, *, supports_detach: bool = False, no_qr: bool = False) -> None:
        self._supports_detach = supports_detach
        self._no_qr = no_qr
        self.mode = "presentation"
        self.policy = "allow"
        self.muted_calls: list[tuple[str, bool]] = []
        self.banned_calls: list[tuple[str, bool]] = []
        self.kicked_calls: list[str] = []
        self.lock_ip_calls: list[bool] = []
        self.reset_admin_called = False
        self.unlocked = False
        self.shutdown_called = False
        self.fail_snapshot = False
        self.logs: list[dict[str, object]] = [
            {"id": 1, "ts": "12:00:00", "level": "INFO", "logger": "server", "message": "Started"},
            {"id": 2, "ts": "12:00:01", "level": "WARNING", "logger": "auth", "message": "Warn line"},
            {"id": 3, "ts": "12:00:02", "level": "ERROR", "logger": "ws", "message": "Err line"},
        ]
        self.snap: dict[str, object] = {
            "mode": "presentation",
            "backend": "mock",
            "ws_clients": 1,
            "lock_ip": True,
            "authorized_ip": "",
            "join_policy": "allow",
            "admin_mode": "first",
            "tls_sha256": "AA:BB:CC",
            "invite_url": "https://192.168.1.5:41458/tok",
            "presentation": {"current_slide": 2, "total_slides": 10, "deck": "demo.pptx"},
            "window": {"title": "Demo Presentation"},
            "clients": [
                {
                    "ip": "192.168.1.20",
                    "hostname": "phone-a",
                    "mac": "aa:bb:cc:dd:ee:01",
                    "role": "admin",
                    "online": True,
                    "ws": True,
                    "muted": False,
                    "banned": False,
                    "trusted": True,
                    "last_action": "next",
                },
                {
                    "ip": "192.168.1.21",
                    "hostname": "phone-b",
                    "mac": "aa:bb:cc:dd:ee:02",
                    "role": "client",
                    "online": False,
                    "ws": False,
                    "muted": True,
                    "banned": False,
                    "trusted": False,
                    "last_action": "",
                },
            ],
            "log_count": 3,
        }

    @property
    def supports_detach(self) -> bool:
        return self._supports_detach

    @property
    def remote_url(self) -> str:
        return "https://192.168.1.5:41458/tok"

    @property
    def admin_url(self) -> str:
        return "https://192.168.1.5:41458/tok/admin"

    @property
    def no_qr(self) -> bool:
        return self._no_qr

    def get_snapshot(self) -> dict[str, object]:
        if self.fail_snapshot:
            raise OSError("daemon lost")
        return dict(self.snap)

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, object]], int]:
        rows = list(self.logs)
        if min_level != "ALL":
            rows = [r for r in rows if r["level"] == min_level]
        rows = [r for r in rows if int(r["id"]) > since]  # type: ignore[call-overload]
        return rows[-limit:], len(self.logs)

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        limit: int = 250,
    ) -> dict[str, object]:
        rows = list(self.logs)
        if min_level != "ALL":
            rows = [r for r in rows if r["level"] == min_level]
        if query:
            q = query.lower()
            rows = [r for r in rows if q in str(r.get("message", "")).lower()]
        if since > 0:
            rows = [r for r in rows if int(r["id"]) > since]  # type: ignore[call-overload]
        elif before > 0:
            rows = [r for r in rows if int(r["id"]) < before]  # type: ignore[call-overload]
        page = rows[:limit] if from_start else rows[-limit:]
        return {
            "entries": page,
            "total": len(self.logs),
            "oldest_seq": int(page[0]["id"]) if page else 0,  # type: ignore[call-overload]
            "newest_seq": int(page[-1]["id"]) if page else 0,  # type: ignore[call-overload]
            "has_older": False,
            "has_newer": False,
        }

    def clear_logs(self) -> int:
        count = len(self.logs)
        self.logs.clear()
        return count

    def set_mode(self, mode: str) -> str:
        if mode not in ("presentation", "remote", "media", "navigation", "simple"):
            raise ValueError(f"Unknown mode {mode}")
        self.mode = mode
        self.snap["mode"] = mode
        return mode

    def set_join_policy(self, policy: str) -> str:
        if policy not in ("allow", "viewer", "muted", "reject"):
            raise ValueError(f"Invalid policy {policy}")
        self.policy = policy
        self.snap["join_policy"] = policy
        return policy

    def set_client_muted(self, target: str, muted: bool) -> str:
        self.muted_calls.append((target, muted))
        return f"{target} {'muted' if muted else 'unmuted'}"

    def set_client_banned(self, ip: str, banned: bool) -> str:
        self.banned_calls.append((ip, banned))
        return f"{ip} {'banned' if banned else 'unbanned'}"

    def kick_client(self, ip: str) -> str:
        self.kicked_calls.append(ip)
        return f"{ip} kicked"

    def set_lock_ip(self, locked: bool) -> bool:
        self.lock_ip_calls.append(locked)
        self.snap["lock_ip"] = locked
        return locked

    def reset_admin_claim(self) -> str | None:
        self.reset_admin_called = True
        return "192.168.1.20"

    def release_ip_lock(self) -> str | None:
        self.unlocked = True
        prev = str(self.snap.get("authorized_ip") or "") or None
        self.snap["authorized_ip"] = ""
        return prev

    def request_shutdown(self) -> None:
        self.shutdown_called = True


class _FakeConsole:
    """In-memory console test double for run_tui_loop."""

    def __init__(self, keys: list[str], *, size: tuple[int, int] = (100, 38)) -> None:
        self.out = io.StringIO()
        self._keys = list(keys)
        self._size = size
        self.resized = False
        self.entered = False
        self.exited = False

    def __enter__(self) -> _FakeConsole:
        self.entered = True
        return self

    def __exit__(self, *_args: object) -> None:
        self.exited = True

    def consume_resize(self) -> bool:
        was = self.resized
        self.resized = False
        return was

    def terminal_size(self) -> tuple[int, int]:
        return self._size

    def read_key(self, timeout: float = 0.08) -> str | None:
        if self._keys:
            return self._keys.pop(0)
        return None


class DirectStateSourceTests(unittest.TestCase):
    def test_direct_source_wraps_server_state(self) -> None:
        cfg = RemoteConfig(
            mode="presentation",
            host="127.0.0.1",
            port=0,
            lock_ip=True,
            token="secret123456",
        )
        state = ServerState(cfg, MockBackend())
        server = SliderHTTPServer(("127.0.0.1", 0), state)
        quit_called = False

        def _on_quit() -> None:
            nonlocal quit_called
            quit_called = True

        try:
            source = DirectStateSource(
                server,
                remote_url=f"http://127.0.0.1:{server.server_address[1]}/secret123456",
                tls_fingerprint="DE:AD:BE:EF",
                on_quit=_on_quit,
            )
            self.assertFalse(source.supports_detach)
            self.assertTrue(source.admin_url.endswith("/admin"))

            snap = source.get_snapshot()
            self.assertEqual(snap["tls_sha256"], "DE:AD:BE:EF")
            self.assertEqual(source.set_mode("touchpad"), "remote")
            self.assertEqual(source.set_join_policy("muted"), "muted")
            self.assertIn("muted", source.set_client_muted("10.0.0.2", True))
            self.assertIn("unmuted", source.set_client_muted("all", False))
            self.assertIn("banned", source.set_client_banned("10.0.0.3", True))
            self.assertIsNone(source.release_ip_lock())

            logs, latest_id = source.get_logs()
            self.assertGreaterEqual(latest_id, len(logs))
            source.clear_logs()

            source.request_shutdown()
            self.assertTrue(quit_called)
            self.assertTrue(state._stop_event.is_set())
        finally:
            server.server_close()
            state.close()


class ConsoleIOTests(unittest.TestCase):
    def test_parse_posix_keys_sequences_utf8_and_pasted_commands(self) -> None:
        raw = (
            b":mode remote\r"
            b"\x1b[A\x1b[B\x1b[C\x1b[D\x1b[Z\x1b[5~\x1b[6~\x1b[H\x1b[F\x1b[1~\x1b[4~"
            b"\x1bOC\x1bOD\x1b[1;5D\x1b\t\x15\x04\x02\x06\x7f" + "ж".encode()
        )
        keys = _ConsoleIO.parse_posix_keys(raw)
        self.assertEqual(keys[:12], list(":mode remote"))
        self.assertEqual(keys[12], "ENTER")
        self.assertEqual(
            keys[13:],
            [
                "UP",
                "DOWN",
                "RIGHT",
                "LEFT",
                "SHIFT_TAB",
                "PGUP",
                "PGDN",
                "HOME",
                "END",
                "HOME",
                "END",
                "RIGHT",
                "LEFT",
                "ESC",
                "TAB",
                "CTRL_U",
                "CTRL_D",
                "CTRL_B",
                "CTRL_F",
                "BACKSPACE",
                "ж",
            ],
        )

    def test_read_key_windows_mocked_msvcrt(self) -> None:
        fake_msvcrt = types.ModuleType("msvcrt")
        seq = iter(
            [
                "a",
                "\r",
                "\x08",
                "\x1b",
                "\t",
                "\x15",
                "\x04",
                "\xe0",
                "H",
                "\xe0",
                "K",
                "\xe0",
                "M",
                "\x00",
                "Q",
                "\x03",
            ]
        )
        fake_msvcrt.kbhit = lambda: True  # type: ignore[attr-defined]
        fake_msvcrt.getwch = lambda: next(seq)  # type: ignore[attr-defined]

        console = _ConsoleIO(out=io.StringIO(), platform="win32")
        with patch("slider.tui_console.importlib.import_module", return_value=fake_msvcrt):
            self.assertEqual(console.read_key(0.05), "a")
            self.assertEqual(console.read_key(0.05), "ENTER")
            self.assertEqual(console.read_key(0.05), "BACKSPACE")
            self.assertEqual(console.read_key(0.05), "ESC")
            self.assertEqual(console.read_key(0.05), "TAB")
            self.assertEqual(console.read_key(0.05), "CTRL_U")
            self.assertEqual(console.read_key(0.05), "CTRL_D")
            self.assertEqual(console.read_key(0.05), "UP")
            self.assertEqual(console.read_key(0.05), "LEFT")
            self.assertEqual(console.read_key(0.05), "RIGHT")
            self.assertEqual(console.read_key(0.05), "PGDN")
            with self.assertRaises(KeyboardInterrupt):
                console.read_key(0.05)

        fake_msvcrt.kbhit = lambda: False  # type: ignore[attr-defined]
        with patch("slider.tui_console.importlib.import_module", return_value=fake_msvcrt):
            self.assertIsNone(console.read_key(0.01))

    def test_windows_vt_console_context_setup_and_restore(self) -> None:
        out = io.StringIO()
        fake_kernel32 = MagicMock()
        fake_kernel32.GetStdHandle.return_value = 7
        fake_kernel32.GetConsoleMode.return_value = 1

        console = _ConsoleIO(out=out, platform="win32")
        import ctypes

        with patch.object(ctypes, "WinDLL", create=True, return_value=fake_kernel32), console:
            pass
        written = out.getvalue()
        self.assertIn("\x1b[?1049h", written)
        self.assertIn("\x1b[?1049l", written)
        self.assertTrue(fake_kernel32.SetConsoleMode.called)


class TuiWidgetAndLoopTests(unittest.TestCase):
    def test_render_info_logs_clients_and_small_qr_fallback(self) -> None:
        src = _FakeSource()
        tui = SliderTUI(src, unicode_blocks=True)

        # Tall wide terminal fits side-by-side cards (Session + Scan on Phone QR)
        frame = _strip_ansi(tui.render_frame(width=130, height=45, snap=src.snap, logs=src.logs))
        self.assertIn("https://192.168.1.5:41458/tok", frame)
        self.assertIn("TLS SHA-256: AA:BB:CC", frame)
        self.assertIn("Slide 2/10 — Demo Presentation", frame)
        self.assertIn("Scan on Phone", frame)
        self.assertIn("█", frame)

        # Narrow stacked layout also fits full QR + visible multi-role QR selector bar
        narrow = _strip_ansi(tui.render_frame(width=82, height=45, snap=src.snap, logs=src.logs))
        self.assertIn("Scan on Phone", narrow)
        self.assertIn("QR Roles:", narrow)
        self.assertIn("[Admin]", narrow)
        self.assertIn("[Co-Pres]", narrow)

        # Short terminal triggers fallback instead of truncating QR modules
        small = _strip_ansi(tui.render_frame(width=90, height=14, snap=src.snap, logs=src.logs))
        self.assertIn("Terminal height too small for full QR", small)

        # Connect & lock toast triggers when IP transitions to locked
        src.snap["authorized_ip"] = "192.168.1.20"
        toast_frame = _strip_ansi(tui.render_frame(width=100, height=45, snap=src.snap, logs=src.logs))
        self.assertIn("Device connected & locked: 192.168.1.20", toast_frame)

        # Logs view rendering + scrollback + filter
        tui.view = "logs"
        tui.handle_key("PGUP")
        logs_frame = _strip_ansi(tui.render_frame(width=100, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("Server Logs", logs_frame)
        self.assertIn("Err line", logs_frame)

        # Clients view rendering + selection + mute/ban toggles
        tui.view = "clients"
        clients = list(src.snap["clients"])  # type: ignore[arg-type]
        self.assertTrue(tui.handle_key("DOWN", clients_count=len(clients), selected_client=clients[0]))
        self.assertEqual(tui.selected_client_idx, 1)
        self.assertTrue(tui.handle_key("m", clients_count=len(clients), selected_client=clients[1]))
        self.assertEqual(src.muted_calls[-1], ("192.168.1.21", False))
        self.assertTrue(tui.handle_key("x", clients_count=len(clients), selected_client=clients[1]))
        self.assertIsNotNone(tui.pending_confirm)
        self.assertEqual(src.banned_calls, [])
        self.assertTrue(tui.handle_key("y"))
        self.assertIsNone(tui.pending_confirm)
        self.assertEqual(src.banned_calls[-1], ("192.168.1.21", True))
        clients_frame = _strip_ansi(tui.render_frame(width=100, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("192.168.1.20", clients_frame)
        self.assertIn("TRUSTED", clients_frame)
        self.assertIn("MUTED", clients_frame)

    def test_execute_commands_and_key_navigation(self) -> None:
        src = _FakeSource(supports_detach=False, no_qr=True)
        opened: list[str] = []
        copied: list[str] = []
        tui = SliderTUI(
            src,
            browser_opener=opened.append,
            clipboard_fn=lambda text: copied.append(text) or True,
            unicode_blocks=False,
        )

        self.assertIn("Commands:", tui.execute_command("help"))
        self.assertIn("Info & QR", tui.execute_command("info"))
        self.assertIn("DEBUG", tui.execute_command("logs DEBUG"))
        self.assertIn("Unknown log level", tui.execute_command("logs TRACE"))
        self.assertIn("Clients view", tui.execute_command("clients"))
        self.assertIn("Mode: presentation", tui.execute_command("status"))
        self.assertIn("Mode switched", tui.execute_command("mode media"))
        self.assertIn("Join policy", tui.execute_command("policy reject"))
        self.assertIn("muted", tui.execute_command("mute 192.168.1.20"))
        self.assertIn("banned", tui.execute_command("ban 192.168.1.20"))
        self.assertIn("Released IP lock", tui.execute_command("unlock"))
        self.assertIn("Opened", tui.execute_command("open"))
        self.assertIn("Opened", tui.execute_command("admin"))
        self.assertEqual(len(opened), 2)
        self.assertIn("Copied", tui.execute_command("copy"))
        self.assertEqual(copied, [src.remote_url])
        self.assertIn("Cleared 3", tui.execute_command("clear"))
        self.assertIn("only applies", tui.execute_command("detach"))
        self.assertIn("Unknown command", tui.execute_command("foobar"))
        self.assertIn("Parse error", tui.execute_command('"unterminated'))

        tui.execute_command("info")
        no_qr_frame = _strip_ansi(tui.render_frame(width=80, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("QR display disabled", no_qr_frame)

    def test_vim_keys_arrow_tabs_and_log_search_filter(self) -> None:
        src = _FakeSource()
        opened: list[str] = []
        tui = SliderTUI(src, browser_opener=opened.append, unicode_blocks=True)

        # Arrow, Tab, and Vim h/l cycle cleanly across all 4 tabs (info, logs, clients, controls)
        self.assertEqual(tui.view, "info")
        self.assertTrue(tui.handle_key("RIGHT"))
        self.assertEqual(tui.view, "logs")
        self.assertTrue(tui.handle_key("TAB"))
        self.assertEqual(tui.view, "clients")
        self.assertTrue(tui.handle_key("l"))
        self.assertEqual(tui.view, "controls")
        self.assertTrue(tui.handle_key("l"))
        self.assertEqual(tui.view, "info")
        self.assertTrue(tui.handle_key("LEFT"))
        self.assertEqual(tui.view, "controls")
        self.assertTrue(tui.handle_key("LEFT"))
        self.assertEqual(tui.view, "clients")
        self.assertTrue(tui.handle_key("SHIFT_TAB"))
        self.assertEqual(tui.view, "logs")
        self.assertTrue(tui.handle_key("h"))
        self.assertEqual(tui.view, "info")

        # Hotkey 'a' opens admin console URL
        self.assertTrue(tui.handle_key("a"))
        self.assertEqual(opened, [src.admin_url])

        # Vim scrolling in Logs view (k/j/CTRL_U/CTRL_D/g/G) + /search prompt
        tui.handle_key("2")
        tui.handle_key("k")
        self.assertEqual(tui.log_scroll_offset, 1)
        tui.handle_key("CTRL_U")
        self.assertEqual(tui.log_scroll_offset, 11)
        tui.handle_key("CTRL_D")
        self.assertEqual(tui.log_scroll_offset, 1)
        tui.handle_key("j")
        self.assertEqual(tui.log_scroll_offset, 0)
        tui.handle_key("g")
        self.assertGreater(tui.log_scroll_offset, 0)
        tui.handle_key("G")
        self.assertEqual(tui.log_scroll_offset, 0)

        for key in [*"/Warn", "ENTER"]:
            tui.handle_key(key)
        self.assertEqual(tui.log_query, "Warn")
        filtered = _strip_ansi(tui.render_frame(width=100, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("Warn line", filtered)
        self.assertNotIn("Err line", filtered)

        # ESC clears active search filter inside logs view
        self.assertTrue(tui.handle_key("ESC"))
        self.assertEqual(tui.log_query, "")

        # Vim navigation inside Clients view (j/k/g/G)
        tui.handle_key("RIGHT")
        self.assertEqual(tui.view, "clients")
        self.assertTrue(tui.handle_key("j", clients_count=2))
        self.assertEqual(tui.selected_client_idx, 1)
        self.assertTrue(tui.handle_key("k", clients_count=2))
        self.assertEqual(tui.selected_client_idx, 0)
        self.assertTrue(tui.handle_key("G", clients_count=2))
        self.assertEqual(tui.selected_client_idx, 1)
        self.assertTrue(tui.handle_key("g", clients_count=2))
        self.assertEqual(tui.selected_client_idx, 0)

    def test_frame_width_never_exceeds_margin_and_handles_wide_chars(self) -> None:
        src = _FakeSource()
        src.snap["window"] = {"title": "日本語タイトル 🔥 Test Deck"}
        tui = SliderTUI(src, unicode_blocks=True)
        tui.command_active = True
        tui.command_buf = "help"
        rendered = tui.render_frame(width=80, height=32, snap=src.snap, logs=src.logs)
        body = rendered.removeprefix("\x1b[H").removesuffix("\x1b[J")
        for raw_line in body.split("\n"):
            visible = _strip_ansi(raw_line.removesuffix("\x1b[K"))
            self.assertLessEqual(
                _display_width(visible),
                78,
                f"Line overflowed 2-col safety cushion at width=80: {visible!r}",
            )
        plain = _strip_ansi(body.replace("\x1b[K", ""))
        self.assertIn(":help", plain)
        self.assertIn("< h/l >", plain)
        self.assertNotIn("Switch Tabs", plain)

    def test_logs_full_module_name_wrap_and_horizontal_pan(self) -> None:
        src = _FakeSource()
        src.logs = [
            {
                "id": 1,
                "ts": "12:00:00",
                "level": "INFO",
                "logger": "backends.linux_ydotool",
                "message": "Auto-started daemon at /tmp/ydotool-sock with parameters alpha bravo charlie END_TAIL_MARKER",
            }
        ]
        tui = SliderTUI(src, initial_view="logs", unicode_blocks=True)

        # Wrap ON by default: full module name + tail of long message are both visible
        wrapped_frame = _strip_ansi(tui.render_frame(width=80, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("backends.linux_ydotool", wrapped_frame)
        self.assertIn("END_TAIL_MARKER", wrapped_frame)
        self.assertIn("WRAP", wrapped_frame)

        # Press ']' to disable wrap and pan right so long single-line tail becomes visible
        self.assertTrue(tui.handle_key("]"))
        self.assertFalse(tui.log_wrap)
        self.assertEqual(tui.log_x_offset, 16)
        self.assertTrue(tui.handle_key("]"))
        self.assertTrue(tui.handle_key("]"))
        self.assertTrue(tui.handle_key("]"))
        panned_frame = _strip_ansi(tui.render_frame(width=80, height=24, snap=src.snap, logs=src.logs))
        self.assertIn("backends.linux_ydotool", panned_frame)
        self.assertIn("PAN+64", panned_frame)
        self.assertIn("END_TAIL_MARKER", panned_frame)

        # Press '[' to pan left and 'w' to restore wrap
        self.assertTrue(tui.handle_key("["))
        self.assertEqual(tui.log_x_offset, 48)
        self.assertTrue(tui.handle_key("w"))
        self.assertTrue(tui.log_wrap)
        self.assertEqual(tui.log_x_offset, 0)

    def test_silenced_stream_handlers_preserves_file_handler(self) -> None:
        lg = logging.getLogger("slider.test_silence")
        parent = logging.getLogger("slider")
        stream_h = logging.StreamHandler(sys.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            file_h = logging.FileHandler(Path(tmp) / "t.log", encoding="utf-8")
            parent.addHandler(stream_h)
            parent.addHandler(file_h)
            try:
                with _SilencedStreamHandlers([]):
                    self.assertNotIn(stream_h, parent.handlers)
                    self.assertIn(file_h, parent.handlers)
                self.assertIn(stream_h, parent.handlers)
                self.assertIsNotNone(lg)
            finally:
                parent.removeHandler(stream_h)
                parent.removeHandler(file_h)
                file_h.close()

    def test_confirmation_dialog_for_quit_clear_ban_and_force_commands(self) -> None:
        src = _FakeSource()
        tui = SliderTUI(src, unicode_blocks=True)

        # Pressing 'q' opens confirmation dialog and ignores stray extra 'q'/'ENTER'
        self.assertTrue(tui.handle_key("q"))
        self.assertIsNotNone(tui.pending_confirm)
        self.assertFalse(src.shutdown_called)
        self.assertFalse(tui.handle_key("q"))
        self.assertFalse(tui.handle_key("ENTER"))
        self.assertFalse(src.shutdown_called)

        # Overlay renders cleanly within draw width budget
        rendered = tui.render_frame(width=80, height=28, snap=src.snap, logs=src.logs)
        body = rendered.removeprefix("\x1b[H").removesuffix("\x1b[J")
        for line in body.split("\n"):
            self.assertLessEqual(_display_width(_strip_ansi(line.removesuffix("\x1b[K"))), 78)
        plain = _strip_ansi(body.replace("\x1b[K", ""))
        self.assertIn("Confirm Quit", plain)
        self.assertIn("[n / Esc] Cancel", plain)

        # Esc cancels cleanly
        self.assertTrue(tui.handle_key("ESC"))
        self.assertIsNone(tui.pending_confirm)
        self.assertIn("cancelled", tui.status_message)

        # Confirming with 'y' shuts down
        tui.handle_key("q")
        self.assertTrue(tui.handle_key("y"))
        self.assertTrue(src.shutdown_called)

        # ':q!' forces exit immediately without confirmation dialog
        src2 = _FakeSource()
        tui2 = SliderTUI(src2, unicode_blocks=False)
        for ch in [*":q!", "ENTER"]:
            tui2.handle_key(ch)
        self.assertIsNone(tui2.pending_confirm)
        self.assertTrue(src2.shutdown_called)

        # ':unlock' and ':mute all' require confirmation unless forced
        src3 = _FakeSource()
        tui3 = SliderTUI(src3, unicode_blocks=False)
        for ch in [*":unlock", "ENTER"]:
            tui3.handle_key(ch)
        self.assertIsNotNone(tui3.pending_confirm)
        self.assertFalse(src3.unlocked)
        tui3.handle_key("y")
        self.assertTrue(src3.unlocked)

        for ch in [*":mute all", "ENTER"]:
            tui3.handle_key(ch)
        self.assertIsNotNone(tui3.pending_confirm)
        tui3.handle_key("n")
        self.assertEqual(src3.muted_calls, [])

    def test_run_tui_loop_interactive_command_and_detach(self) -> None:
        src = _FakeSource()
        keys = [*":mode remote", "ENTER", "2", "f", "x", "y", "q", "y"]
        console = _FakeConsole(keys)
        ticks = 0

        def _tick() -> None:
            nonlocal ticks
            ticks += 1

        detached = run_tui_loop(
            src,
            console=console,  # type: ignore[arg-type]
            tick_fn=_tick,
            silence_logging=False,
            refresh_interval_s=10.0,
        )
        self.assertFalse(detached)
        self.assertEqual(src.mode, "remote")
        self.assertTrue(src.shutdown_called)
        self.assertGreaterEqual(ticks, 1)
        self.assertTrue(console.entered)
        self.assertTrue(console.exited)

        # Detach mode exits cleanly without stopping daemon
        attach_src = _FakeSource(supports_detach=True)
        attach_console = _FakeConsole(["d"])
        detached_attach = run_tui_loop(
            attach_src,
            console=attach_console,  # type: ignore[arg-type]
            silence_logging=False,
        )
        self.assertTrue(detached_attach)
        self.assertFalse(attach_src.shutdown_called)

        # Persistent snapshot error in attach mode exits cleanly without claiming server is still running
        err_src = _FakeSource(supports_detach=True)
        err_src.fail_snapshot = True
        err_console = _FakeConsole([])
        self.assertFalse(
            run_tui_loop(
                err_src,
                console=err_console,  # type: ignore[arg-type]
                silence_logging=False,
                refresh_interval_s=0.0,
            )
        )

    def test_paged_log_window_handles_more_than_300_logs_with_bounded_ram(self) -> None:
        from slider.log_buffer import LogBufferHandler

        buf = LogBufferHandler(maxlen=25, spool_max_bytes=65536)
        state = ServerState(RemoteConfig(port=0, token="tui-tok"), MockBackend(), log_buffer=buf)
        srv = SliderHTTPServer(("127.0.0.1", 0), state)
        try:
            for idx in range(1, 121):
                buf.emit(
                    logging.LogRecord(
                        "slider.paging", logging.INFO, __file__, idx, f"Entry number {idx}", (), None
                    )
                )
            src = DirectStateSource(srv, remote_url="http://127.0.0.1/tui-tok/")
            tui = SliderTUI(src, initial_view="logs", unicode_blocks=True)
            win = _PagedLogWindow(window_size=40, page_size=20)

            # Initial sync pulls latest 20 while total retained is 120
            entries = win.sync(src, tui)
            self.assertEqual(len(entries), 20)
            self.assertEqual([e["seq"] for e in entries], list(range(101, 121)))
            self.assertTrue(tui.log_has_older)
            self.assertFalse(tui.log_has_newer)
            self.assertEqual(tui.log_total_count, 120)

            # Render once so viewport metrics populate, then simulate scrolling up near top repeatedly
            tui.render_frame(width=100, height=20, snap=src.get_snapshot(), logs=entries)
            tui.log_scroll_offset = 100  # forces next sync to load older page
            entries = win.sync(src, tui)
            self.assertEqual(len(entries), 40)
            self.assertEqual(entries[0]["seq"], 81)

            # Load yet another older page -> bounded window drops newest end cleanly and enables has_newer
            tui.render_frame(width=100, height=20, snap=src.get_snapshot(), logs=entries)
            tui.log_scroll_offset = 100
            entries = win.sync(src, tui)
            self.assertEqual(len(entries), 40)
            self.assertEqual(entries[0]["seq"], 61)
            self.assertTrue(tui.log_has_newer)

            # Pressing 'g' sets top nav request -> jumps straight to entry #1 cleanly in O(1) window
            tui.handle_key("g")
            entries = win.sync(src, tui)
            self.assertEqual(entries[0]["seq"], 1)
            self.assertFalse(tui.log_has_older)
            self.assertTrue(tui.log_has_newer)

            # Scrolling back down loads newer forward cleanly, and 'G' snaps back to live
            tui.render_frame(width=100, height=20, snap=src.get_snapshot(), logs=entries)
            tui.log_scroll_offset = 0
            entries = win.sync(src, tui)
            self.assertGreater(entries[-1]["seq"], 20)
            tui.handle_key("G")
            entries = win.sync(src, tui)
            self.assertEqual(entries[-1]["seq"], 120)
            self.assertFalse(tui.log_has_newer)
        finally:
            srv.server_close()

    def test_room_access_mode_contextual_controls_and_adaptive_layout(self) -> None:
        from slider.tui_views import build_control_rows

        src = _FakeSource(supports_detach=True)
        # Single-Client hides New Joiners Policy; Presentation shows presentation tools & hides remote audio/clipboard
        src.snap["lock_ip"] = True
        src.snap["mode"] = "presentation"
        pres_keys = [r.item_id for r in build_control_rows(src.snap, supports_detach=True)]
        self.assertIn("room_access", pres_keys)
        self.assertNotIn("policy", pres_keys)
        self.assertIn("qa", pres_keys)
        self.assertIn("paint", pres_keys)
        self.assertNotIn("audio", pres_keys)
        self.assertNotIn("clipboard", pres_keys)
        self.assertIn("stop_server", pres_keys)

        # Multi-Client reveals New Joiners Policy; Remote mode shows Audio/Clipboard and hides Presentation tools
        src.snap["lock_ip"] = False
        src.snap["mode"] = "remote"
        remote_keys = [r.item_id for r in build_control_rows(src.snap, supports_detach=True)]
        self.assertIn("policy", remote_keys)
        self.assertIn("audio", remote_keys)
        self.assertIn("clipboard", remote_keys)
        self.assertNotIn("qa", remote_keys)
        self.assertNotIn("paint", remote_keys)

        # Media mode hides both Presentation and Remote-only tools
        src.snap["mode"] = "media"
        media_keys = [r.item_id for r in build_control_rows(src.snap, supports_detach=False)]
        self.assertNotIn("qa", media_keys)
        self.assertNotIn("audio", media_keys)
        self.assertNotIn("stop_server", media_keys)

        # :single and :multi commands update Room Access cleanly
        tui = SliderTUI(src, unicode_blocks=True)
        for ch in [*":single", "ENTER"]:
            tui.handle_key(ch)
        self.assertEqual(src.lock_ip_calls[-1], True)
        for ch in [*":multi", "ENTER"]:
            tui.handle_key(ch)
        self.assertEqual(src.lock_ip_calls[-1], False)

        # Adaptive width rendering across compact (50), medium (80), and wide (120) on all 4 views
        for width, height in ((50, 22), (80, 24), (120, 32)):
            for view in ("info", "logs", "clients", "controls"):
                tui.view = view
                rendered = tui.render_frame(width=width, height=height, snap=src.snap, logs=src.logs)
                body = rendered.removeprefix("\x1b[H").removesuffix("\x1b[J")
                for raw_line in body.split("\n"):
                    vis = _strip_ansi(raw_line.removesuffix("\x1b[K"))
                    self.assertLessEqual(
                        _display_width(vis),
                        width - 2,
                        f"Overflow in view={view} at {width}x{height}: {vis!r}",
                    )

    def test_live_search_scrollable_help_kick_and_stop_daemon_hotkey(self) -> None:
        src = _FakeSource(supports_detach=True)
        tui = SliderTUI(src, unicode_blocks=True)

        # Pressing '/' from Info switches to Logs and updates log_query on EVERY character live
        tui.view = "info"
        self.assertTrue(tui.handle_key("/"))
        self.assertEqual(tui.view, "logs")
        self.assertTrue(tui.search_active)
        tui.handle_key("W")
        self.assertEqual(tui.log_query, "W")
        tui.handle_key("a")
        self.assertEqual(tui.log_query, "Wa")
        tui.handle_key("BACKSPACE")
        self.assertEqual(tui.log_query, "W")
        # ESC reverts to previous query ("") cleanly
        tui.handle_key("ESC")
        self.assertFalse(tui.search_active)
        self.assertEqual(tui.log_query, "")

        # Scrollable wide Help modal stays within bounds and scrolls with j/k/PGDN/HOME/END
        self.assertTrue(tui.handle_key("?"))
        self.assertTrue(tui.show_help_overlay)
        rendered = tui.render_frame(width=90, height=20, snap=src.snap, logs=src.logs)
        body = rendered.removeprefix("\x1b[H").removesuffix("\x1b[J")
        for raw_line in body.split("\n"):
            self.assertLessEqual(_display_width(_strip_ansi(raw_line.removesuffix("\x1b[K"))), 88)
        self.assertTrue(tui.handle_key("j"))
        self.assertEqual(tui.help_scroll_offset, 1)
        self.assertTrue(tui.handle_key("PGDN"))
        self.assertGreater(tui.help_scroll_offset, 1)
        self.assertTrue(tui.handle_key("HOME"))
        self.assertEqual(tui.help_scroll_offset, 0)
        self.assertTrue(tui.handle_key("ESC"))
        self.assertFalse(tui.show_help_overlay)

        # Clients tab: Host can kick Admin via 'K' with confirmation dialog
        tui.view = "clients"
        tui.selected_client_idx = 0  # Admin client 192.168.1.20
        admin_client = src.snap["clients"][0]  # type: ignore[index]
        self.assertTrue(tui.handle_key("K", clients_count=2, selected_client=admin_client))
        self.assertIsNotNone(tui.pending_confirm)
        self.assertTrue(tui.handle_key("y"))
        self.assertEqual(src.kicked_calls, ["192.168.1.20"])

        # Attached daemon: uppercase 'S' prompts to stop background server
        self.assertTrue(tui.handle_key("S"))
        self.assertIsNotNone(tui.pending_confirm)
        self.assertTrue(tui.handle_key("y"))
        self.assertTrue(src.shutdown_called)


if __name__ == "__main__":
    unittest.main()
