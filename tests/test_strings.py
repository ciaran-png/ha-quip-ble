"""strings.json, translations, manifest and hacs.json agree with the code."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests import ha_stubs

ha_stubs.install()

from custom_components.quip_ble.binary_sensor import QUALIFYING_DESCRIPTION  # noqa: E402
from custom_components.quip_ble.button import SYNC_DESCRIPTION  # noqa: E402
from custom_components.quip_ble.const import SERVICE_GET_SESSIONS  # noqa: E402
from custom_components.quip_ble.sensor import SENSOR_DESCRIPTIONS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "quip_ble"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def services_yaml_fields(path: Path) -> dict[str, list[str]]:
    """Action names and their field names from services.yaml.

    The test dependencies carry no YAML library, and the file is flat:
    actions at column 0, "fields:" at 2, field names at 4.
    tests/test_real_ha.py loads it with Home Assistant's own YAML loader.
    """
    actions: dict[str, list[str]] = {}
    current = ""
    in_fields = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        key = line.strip().removesuffix(":")
        if indent == 0:
            current = key
            actions[current] = []
            in_fields = False
        elif indent == 2:
            in_fields = key == "fields"
        elif indent == 4 and in_fields:
            actions[current].append(key)
    return actions


class TestStrings(unittest.TestCase):
    def test_en_matches_strings(self) -> None:
        self.assertEqual(load(PKG / "strings.json"), load(PKG / "translations" / "en.json"))

    def test_every_translation_key_exists(self) -> None:
        strings = load(PKG / "strings.json")
        sensors = strings["entity"]["sensor"]
        for d in SENSOR_DESCRIPTIONS:
            if d.translation_key:
                self.assertIn(d.translation_key, sensors)
        self.assertIn(QUALIFYING_DESCRIPTION.translation_key, strings["entity"]["binary_sensor"])
        self.assertIn(SYNC_DESCRIPTION.translation_key, strings["entity"]["button"])
        self.assertIn("sync_failed", strings["exceptions"])
        self.assertIn("sync_not_verified", strings["exceptions"])
        for step in ("user", "bluetooth_confirm"):
            self.assertIn(step, strings["config"]["step"])
        for reason in ("already_configured", "already_in_progress", "no_devices_found", "not_supported"):
            self.assertIn(reason, strings["config"]["abort"])
        data = strings["options"]["step"]["init"]["data"]
        self.assertEqual(set(data), {"auto_sync", "min_sync_interval"})

    def test_every_action_and_field_is_translated(self) -> None:
        # What hassfest asks of an action: a name and a description, on the
        # action and on each of its fields.
        strings = load(PKG / "strings.json")["services"]
        actions = services_yaml_fields(PKG / "services.yaml")
        self.assertEqual(list(actions), [SERVICE_GET_SESSIONS])
        self.assertEqual(set(actions), set(strings))
        for action, fields in actions.items():
            self.assertTrue(strings[action]["name"] and strings[action]["description"])
            self.assertEqual(set(fields), set(strings[action]["fields"]))
            for field in strings[action]["fields"].values():
                self.assertTrue(field["name"] and field["description"])
        self.assertEqual(
            actions[SERVICE_GET_SESSIONS],
            ["entity_id", "device_id", "entry_id", "start", "end", "limit"],
        )

    def test_house_style(self) -> None:
        text = (PKG / "strings.json").read_text(encoding="utf-8")
        self.assertNotIn("—", text)
        self.assertNotIn("!", text)


class TestManifest(unittest.TestCase):
    def test_manifest(self) -> None:
        m = load(PKG / "manifest.json")
        self.assertEqual(m["domain"], "quip_ble")
        self.assertTrue(m["config_flow"])
        self.assertEqual(m["iot_class"], "local_push")
        self.assertEqual(m["integration_type"], "device")
        for key in ("version", "documentation", "issue_tracker", "codeowners", "requirements"):
            self.assertIn(key, m)
        # docs/02 verifies the scan-response name as "nimble", so no name matchers.
        self.assertEqual(
            m["bluetooth"],
            [
                {"connectable": False, "manufacturer_id": 2040},
                {"connectable": False, "service_uuid": "0000fd8d-0000-1000-8000-00805f9b34fb"},
            ],
        )
        keys = list(m)
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))

    def test_hacs(self) -> None:
        h = load(ROOT / "hacs.json")
        self.assertEqual(h["homeassistant"], "2026.11.3")
        self.assertTrue((ROOT / "LICENSE").exists())


if __name__ == "__main__":
    unittest.main()
