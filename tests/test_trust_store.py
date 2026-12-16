"""Tests for persistent local MAC TrustStore."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.trust_store import TrustStore, default_trust_store_path, normalize_mac


class TrustStoreTests(unittest.TestCase):
    def test_normalize_mac_validation(self) -> None:
        self.assertEqual(normalize_mac("AA-BB-CC-11-22-33"), "aa:bb:cc:11:22:33")
        self.assertEqual(normalize_mac(" 01:23:45:67:89:ab "), "01:23:45:67:89:ab")
        for bad in ("not-a-mac", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "aa:bb:cc"):
            with self.assertRaises(ValueError):
                normalize_mac(bad)

    def test_persistence_across_reloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "sub" / "trusted.json"
            store = TrustStore(store_path)
            entry = store.trust("AA:BB:CC:DD:EE:FF", label="Presenter Phone")
            self.assertEqual(entry.mac, "aa:bb:cc:dd:ee:ff")
            self.assertTrue(store.is_trusted("aa-bb-cc-dd-ee-ff"))
            self.assertFalse(store.is_trusted(None))
            self.assertFalse(store.is_trusted("bad-mac"))

            reloaded = TrustStore(store_path)
            self.assertTrue(reloaded.is_trusted("aa:bb:cc:dd:ee:ff"))
            devices = reloaded.list_devices()
            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0]["label"], "Presenter Phone")

            self.assertTrue(reloaded.untrust("aa:bb:cc:dd:ee:ff"))
            self.assertFalse(reloaded.untrust("aa:bb:cc:dd:ee:ff"))
            self.assertFalse(TrustStore(store_path).is_trusted("aa:bb:cc:dd:ee:ff"))

    def test_default_path_respects_env_and_xdg(self) -> None:
        with patch.dict(os.environ, {"SLIDER_TRUST_STORE": "/tmp/custom-trust.json"}):
            self.assertEqual(default_trust_store_path(), Path("/tmp/custom-trust.json"))
        with (
            patch("slider.trust_store.sys.platform", "linux"),
            patch.dict(
                os.environ,
                {"SLIDER_TRUST_STORE": "", "XDG_CONFIG_HOME": "/tmp/xdg-cfg"},
                clear=False,
            ),
        ):
            self.assertEqual(
                default_trust_store_path(),
                Path("/tmp/xdg-cfg/slider/trusted_devices.json"),
            )
        with (
            patch("slider.trust_store.sys.platform", "win32"),
            patch.dict(
                os.environ,
                {"SLIDER_TRUST_STORE": "", "APPDATA": "/tmp/win-appdata"},
                clear=False,
            ),
        ):
            self.assertEqual(
                default_trust_store_path(),
                Path("/tmp/win-appdata/slider/trusted_devices.json"),
            )


if __name__ == "__main__":
    unittest.main()
