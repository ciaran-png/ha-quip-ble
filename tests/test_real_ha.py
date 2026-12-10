"""Optional smoke test against a real Home Assistant install.

The other tests use the stand-ins in ha_stubs.py, which cannot catch a
mismatch with real Home Assistant. Set QUIP_HA_PYTHON to a Python that has
homeassistant installed (for example a 2026.11 venv) to run this check. It
imports every module, checks the Home Assistant calls the integration makes,
and serializes the flow schemas the way the frontend does.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import importlib, inspect, sys
sys.path.insert(0, sys.argv[1])
pkg = "custom_components.quip_ble"
for name in ("", ".const", ".parser", ".gatt", ".models", ".config_flow", ".coordinator",
             ".entity", ".sensor", ".binary_sensor", ".button"):
    importlib.import_module(pkg + name)
from custom_components.quip_ble import config_flow, sensor
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.helpers import config_validation as cv, event, storage
from homeassistant.util import dt as dt_util
for attr in ("MONOTONIC_TIME", "async_register_callback", "async_last_service_info",
             "async_ble_device_from_address", "async_discovered_service_info",
             "BluetoothCallbackMatcher", "BluetoothChange", "BluetoothScanningMode"):
    assert hasattr(bluetooth, attr), attr
bluetooth.BluetoothCallbackMatcher(manufacturer_id=2040, connectable=False)
assert hasattr(event, "async_track_time_change")
from homeassistant.helpers import device_registry as dr
assert hasattr(dr.DeviceRegistry, "async_get_device_by_identifier")
assert hasattr(ConfigEntry, "async_create_background_task")
assert hasattr(ConfigFlow, "_set_confirm_only")
assert "delay" in inspect.signature(storage.Store.async_delay_save).parameters
assert hasattr(storage.Store, "async_remove")
dt_util.get_default_time_zone()
import probatio
vol = config_flow.vol
assert vol is probatio, vol
schema = vol.Schema({vol.Required("address"): vol.In({"BBCCDDEE01060102": "quip Rev Smart EE01"})})
probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
# Options schema as the flow builds it.
class _Entry: options = {}
flow = config_flow.QuipOptionsFlow()
import asyncio
from unittest import mock
with mock.patch.object(type(flow), "config_entry", _Entry(), create=True):
    result = asyncio.run(flow.async_step_init())
fields = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
assert [f["name"] for f in fields] == ["auto_sync", "min_sync_interval"], fields
assert result["data_schema"]({}) == {"auto_sync": True, "min_sync_interval": 60}
# Unrecorded attribute reaches Home Assistant's combined set.
cls = sensor.QuipSensor
combined = getattr(cls, "_Entity__combined_unrecorded_attributes", None)
assert combined is not None and "history" in combined, combined
print("real-ha-ok")
"""


@unittest.skipUnless(os.environ.get("QUIP_HA_PYTHON"), "QUIP_HA_PYTHON is not set")
class TestRealHomeAssistant(unittest.TestCase):
    def test_imports_apis_and_schemas(self) -> None:
        result = subprocess.run(
            [os.environ["QUIP_HA_PYTHON"], "-c", SCRIPT, str(ROOT)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("real-ha-ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
