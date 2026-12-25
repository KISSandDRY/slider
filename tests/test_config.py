"""Tests for configuration parsing, modes, and validation."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.config import (
    MODES,
    ActionConfig,
    ConfigError,
    RemoteConfig,
    build_config,
)


class ConfigTests(unittest.TestCase):
    def test_builtin_modes_are_valid(self) -> None:
        for name, mode_def in MODES.items():
            cfg = RemoteConfig(mode=name)
            self.assertGreater(len(cfg.actions), 0)
            self.assertEqual(cfg.title, mode_def.title)
            public = cfg.to_public_dict()
            self.assertEqual(public["mode"], name)
            self.assertNotIn("token", public)

    def test_boolean_port_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            RemoteConfig(port=True)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text('{"port": true}', encoding="utf-8")
            with self.assertRaises(ConfigError):
                build_config(config_path=path)

    def test_invalid_port_raises(self) -> None:
        with self.assertRaises(ConfigError):
            RemoteConfig(port=70000)

    def test_invalid_token_raises(self) -> None:
        with self.assertRaises(ConfigError):
            RemoteConfig(token="bad/token")

    def test_duplicate_action_id_raises(self) -> None:
        a1 = ActionConfig("dup", "A", ("left",))
        a2 = ActionConfig("dup", "B", ("right",))
        with self.assertRaises(ConfigError):
            RemoteConfig(actions=(a1, a2))

    def test_unsafe_color_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            ActionConfig("bad", "Bad", ("left",), color="red; background:url(x)")

    def test_load_toml_and_cli_overrides(self) -> None:
        toml_content = """
title = "Custom TOML"
port = 5050
lock_ip = false
swipe_left_action = "go"

[[actions]]
id = "go"
label = "Go"
keys = ["ctrl", "f5"]
color = "#112233"
size = "large"
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "remote.toml"
            path.write_text(toml_content, encoding="utf-8")

            cfg = build_config(config_path=path, port=6060)
            self.assertEqual(cfg.title, "Custom TOML")
            self.assertEqual(cfg.port, 6060)
            self.assertFalse(cfg.lock_ip)
            self.assertEqual(cfg.swipe_left_action, "go")
            self.assertEqual(cfg.actions[0].keys, ("ctrl", "f5"))

    def test_load_json_config(self) -> None:
        json_content = """
{
  "title": "JSON Remote",
  "actions": [
    {"id": "ok", "label": "OK", "keys": "enter"}
  ]
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "remote.json"
            path.write_text(json_content, encoding="utf-8")

            cfg = build_config(config_path=path)
            self.assertEqual(cfg.title, "JSON Remote")
            self.assertEqual(cfg.actions[0].keys, ("enter",))

    def test_touchpad_mode_alias_resolves_to_remote(self) -> None:
        cfg = RemoteConfig(mode="touchpad")
        self.assertEqual(cfg.mode, "remote")
        self.assertEqual(cfg.title, "Desktop Remote")
        self.assertTrue(cfg.pointer_mode)
        self.assertEqual(cfg.to_public_dict()["mode"], "remote")
        self.assertTrue(cfg.to_public_dict()["pointer_mode"])

    def test_admin_modes_and_password_validation(self) -> None:
        default_cfg = RemoteConfig()
        self.assertEqual(default_cfg.admin_mode, "first")
        self.assertIsNone(default_cfg.admin_password)

        pw_cfg = RemoteConfig(admin_password="super-secret-pass")
        self.assertEqual(pw_cfg.admin_mode, "password")
        public = pw_cfg.to_public_dict(client_ip="127.0.0.1")
        self.assertEqual(public["admin_mode"], "password")
        self.assertFalse(public["is_admin"])
        self.assertTrue(public["requires_admin_login"])
        self.assertNotIn("super-secret-pass", json_repr := repr(public))
        self.assertNotIn("admin_password", json_repr)

        with self.assertRaises(ConfigError):
            RemoteConfig(admin_mode="password")
        with self.assertRaises(ConfigError):
            RemoteConfig(admin_password="   ")

        xfer_cfg = RemoteConfig(transfer_password="swap-pass", transfer_timeout=15)
        xfer_pub = xfer_cfg.to_public_dict()
        self.assertTrue(xfer_pub["requires_transfer_password"])
        self.assertEqual(xfer_pub["transfer_timeout"], 15)
        self.assertNotIn("swap-pass", repr(xfer_pub))
        with self.assertRaises(ConfigError):
            RemoteConfig(transfer_password="  ")
        with self.assertRaises(ConfigError):
            RemoteConfig(transfer_timeout=2)
        with self.assertRaises(ConfigError):
            RemoteConfig(transfer_timeout=True)  # type: ignore[arg-type]

    def test_join_policy_and_trust_store_config(self) -> None:
        for valid in ("allow", "muted", "reject"):
            cfg = RemoteConfig(join_policy=valid)
            self.assertEqual(cfg.join_policy, valid)
        with self.assertRaises(ConfigError):
            RemoteConfig(join_policy="block")
        built = build_config(join_policy="muted", trust_store_path="/tmp/t.json", use_trust_store=False)
        self.assertEqual(built.join_policy, "muted")
        self.assertEqual(built.trust_store_path, "/tmp/t.json")
        self.assertFalse(built.use_trust_store)

    def test_random_port_config_validation_and_overrides(self) -> None:
        cfg_rand = build_config(random_port=True)
        self.assertTrue(cfg_rand.random_port)

        with self.assertRaises(ConfigError):
            build_config(port=8080, random_port=True)

        with tempfile.TemporaryDirectory() as tmp:
            both_path = Path(tmp) / "both.toml"
            both_path.write_text("port = 5050\nrandom_port = true\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                build_config(config_path=both_path)

            rand_only = Path(tmp) / "rand.toml"
            rand_only.write_text("random_port = true\n", encoding="utf-8")
            cfg_file = build_config(config_path=rand_only)
            self.assertTrue(cfg_file.random_port)
            # Explicit CLI --port overrides random_port = true in config file cleanly
            cfg_override = build_config(config_path=rand_only, port=7070)
            self.assertFalse(cfg_override.random_port)
            self.assertEqual(cfg_override.port, 7070)

        with self.assertRaises(ConfigError):
            RemoteConfig(random_port="yes")  # type: ignore[arg-type]

    def test_trust_proxy_monitor_and_legacy_total_slides_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "adv.toml"
            cfg_path.write_text(
                'trusted_proxies = ["127.0.0.1", "10.0.0.2"]\n'
                'target_monitor = "DP-1"\n'
                "total_slides = 14\n"
                "clipboard_enabled = true\n",
                encoding="utf-8",
            )
            with self.assertLogs("slider.config", level="WARNING") as cm:
                cfg = build_config(config_path=cfg_path)
            self.assertTrue(any("total_slides" in m for m in cm.output))
            self.assertEqual(cfg.trusted_proxies, ("127.0.0.1", "10.0.0.2"))
            self.assertEqual(cfg.target_monitor, "DP-1")
            self.assertTrue(cfg.clipboard_enabled)

            # CLI overrides take precedence
            cli_cfg = build_config(
                config_path=cfg_path, trusted_proxies=["192.168.1.1"], target_monitor="HDMI-A-1"
            )
            self.assertEqual(cli_cfg.trusted_proxies, ("192.168.1.1",))
            self.assertEqual(cli_cfg.target_monitor, "HDMI-A-1")

            # Config key aliases accepted by config_lint also load cleanly
            alias_path = Path(tmp) / "aliases.toml"
            alias_path.write_text(
                "preview_enabled = false\n"
                "overlay_enabled = false\n"
                "rehearsal_enabled = true\n"
                "trust_store_enabled = false\n"
                'trusted_devices_path = "/tmp/custom-trust.json"\n',
                encoding="utf-8",
            )
            alias_cfg = build_config(config_path=alias_path)
            self.assertFalse(alias_cfg.enable_preview)
            self.assertFalse(alias_cfg.enable_overlay)
            self.assertTrue(alias_cfg.rehearsal_mode)
            self.assertFalse(alias_cfg.use_trust_store)
            self.assertEqual(alias_cfg.trust_store_path, "/tmp/custom-trust.json")


if __name__ == "__main__":
    unittest.main()
