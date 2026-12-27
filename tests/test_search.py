"""Unit & integration tests for shared Regular/Fuzzy search across log buffer, HTTP API, and TUI."""

from __future__ import annotations

import json
import logging
import sys
import threading
import unittest
from urllib.request import urlopen

sys.path.insert(0, "src")

from slider._search import (
    fuzzy_match_with_positions,
    fuzzy_score,
    matches_query,
    normalize_search_mode,
)
from slider.backends.mock import MockBackend
from slider.config import build_config
from slider.log_buffer import LogBufferHandler
from slider.server import create_server
from slider.tui import SliderTUI
from slider.tui_source import DirectStateSource


class SharedSearchTests(unittest.TestCase):
    def test_normalize_and_regular_vs_fuzzy_matching(self) -> None:
        self.assertEqual(normalize_search_mode("FUZZY"), "fuzzy")
        self.assertEqual(normalize_search_mode("regular"), "regular")
        self.assertEqual(normalize_search_mode(""), "regular")
        self.assertEqual(normalize_search_mode(None), "regular")

        # Regular substring mode requires contiguous substring
        self.assertEqual(matches_query("swfx", "Swift-Fox", fuzzy=False), (False, 0))
        self.assertTrue(matches_query("swift", "Swift-Fox", fuzzy=False)[0])

        # Fuzzy mode matches ordered subsequence & ranks tighter/boundary matches higher
        matched, score = matches_query("swfx", "Swift-Fox", fuzzy=True)
        self.assertTrue(matched)
        self.assertGreater(score, 0)

        s_exact = fuzzy_score("fox", "Swift-Fox")
        s_spread = fuzzy_score("fox", "f---o---x---something-longer")
        self.assertIsNotNone(s_exact)
        self.assertIsNotNone(s_spread)
        assert s_exact is not None and s_spread is not None
        self.assertGreater(s_exact, s_spread)

        # Multi-token fuzzy matching requires all tokens to match
        self.assertTrue(matches_query("sw 112", "Swift-Fox 192.168.0.112", fuzzy=True)[0])
        self.assertFalse(matches_query("sw 999", "Swift-Fox 192.168.0.112", fuzzy=True)[0])

        # Smart word-aware FZF rejects scattered cross-word single-letter noise (e.g. 'admin' in ws_handler)
        noisy_log = "12:01:02 [DEBUG] ws_handler: WebSocket message from 192.168.0.112 connected"
        self.assertFalse(matches_query("admin", noisy_log, fuzzy=True)[0])
        self.assertTrue(
            matches_query("admin", "12:01:02 [INFO] admin_routes: role updated", fuzzy=True)[0]
        )
        self.assertTrue(matches_query("admn", "admin_routes: role=admin", fuzzy=True)[0])
        self.assertTrue(matches_query("ws", "WebSocket connected", fuzzy=True)[0])

        # FZF extended operators & matched character positions
        ok_pre, _sc, pos_pre = fuzzy_match_with_positions("^slider", "slider.server started")
        self.assertTrue(ok_pre)
        self.assertEqual(pos_pre, [0, 1, 2, 3, 4, 5])
        self.assertFalse(fuzzy_match_with_positions("^server", "slider.server started")[0])
        self.assertTrue(fuzzy_match_with_positions("started$", "slider.server started")[0])
        self.assertTrue(fuzzy_match_with_positions("'ws !debug", "INFO ws connected")[0])
        self.assertFalse(fuzzy_match_with_positions("'ws !debug", "DEBUG ws connected")[0])
        self.assertTrue(fuzzy_match_with_positions("error | warn", "WARNING jitter spike")[0])

    def test_log_buffer_and_admin_http_fuzzy_search(self) -> None:
        buf = LogBufferHandler(maxlen=50, enable_spool=False)
        for msg in (
            "WebSocket connected from Swift-Fox",
            "Mouse click triggered on host",
            "Presentation slide advanced to 4",
        ):
            rec = logging.LogRecord("slider.ws_handler", logging.INFO, "", 1, msg, (), None)
            buf.emit(rec)

        exact = buf.snapshot_page(query="swfx", fuzzy=False)
        self.assertEqual(len(exact["entries"]), 0)
        fuzzy = buf.snapshot_page(query="swfx", fuzzy=True)
        self.assertEqual(len(fuzzy["entries"]), 1)
        self.assertIn("Swift-Fox", fuzzy["entries"][0]["message"])

        # Verify HTTP /api/admin/logs?search_mode=fuzzy end-to-end
        cfg = build_config(
            mode="presentation",
            host="127.0.0.1",
            port=0,
            token="search-api-tok-123",
            backend="mock",
            lock_ip=False,
            admin_mode="first",
            enable_mdns=False,
            enable_preview=False,
            enable_overlay=False,
            ephemeral=True,
        )
        srv = create_server(cfg, MockBackend())
        try:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            rec = logging.LogRecord(
                "slider.server", logging.INFO, "", 1, "Connected Quaz-Swift-Fox tablet", (), None
            )
            srv.state.log_buffer.emit(rec)
            port = srv.server_address[1]
            # First request claims admin on localhost
            urlopen(f"http://127.0.0.1:{port}/{cfg.token}/api/config", timeout=3).read()

            with urlopen(
                f"http://127.0.0.1:{port}/{cfg.token}/api/admin/logs?level=INFO&q=qzswfx&search_mode=regular",
                timeout=3,
            ) as resp:
                data_reg = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(data_reg["entries"]), 0)

            with urlopen(
                f"http://127.0.0.1:{port}/{cfg.token}/api/admin/logs?level=INFO&q=qzswfx&search_mode=fuzzy",
                timeout=3,
            ) as resp:
                data_fuz = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(data_fuz["entries"]), 1)
            self.assertIn("Quaz-Swift-Fox", data_fuz["entries"][0]["message"])

            # Verify searching/polling /api/admin/logs does NOT pollute DEBUG logs
            all_dbg = srv.state.log_buffer.snapshot_page(min_level="DEBUG", limit=200)["entries"]
            self.assertFalse(
                any("/api/admin/logs" in str(e.get("message", "")) for e in all_dbg),
                "Log search GET requests must not pollute DEBUG log buffer",
            )

            # Verify TUI Clients & Logs fuzzy search + mode toggle
            source = DirectStateSource(srv, remote_url=f"http://127.0.0.1:{port}/{cfg.token}/")
            tui = SliderTUI(source, initial_view="clients", unicode_blocks=False)
            clients = [
                {
                    "ip": "192.168.0.112",
                    "display_name": "Swift-Fox",
                    "role": "presenter",
                    "online": True,
                },
                {"ip": "192.168.0.115", "display_name": "Calm-Owl", "role": "viewer", "online": True},
            ]
            tui.client_query = "swfx"
            self.assertEqual(len(tui._filter_clients(clients)), 0)
            # Hotkey 'z' toggles fuzzy mode
            self.assertTrue(tui.handle_key("z", clients_count=2))
            self.assertEqual(tui.search_mode, "fuzzy")
            matched_clients = tui._filter_clients(clients)
            self.assertEqual(len(matched_clients), 1)
            self.assertEqual(matched_clients[0]["display_name"], "Swift-Fox")
            # Command :search-mode regular switches back cleanly
            msg = tui.execute_command("search-mode regular")
            self.assertIn("REGULAR", msg)
            self.assertEqual(tui.search_mode, "regular")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
