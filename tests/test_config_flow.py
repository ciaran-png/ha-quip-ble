"""Config flow and options flow paths."""

from __future__ import annotations

import unittest
from unittest import mock

from tests import ha_stubs

ha_stubs.install()

from custom_components.quip_ble.config_flow import QuipConfigFlow, QuipOptionsFlow  # noqa: E402
from custom_components.quip_ble.const import (  # noqa: E402
    CONF_ADDRESS,
    CONF_AUTO_SYNC,
    CONF_MIN_INTERVAL,
)

from tests.common import (  # noqa: E402
    BRUSH_ADDRESS,
    BRUSH_UUID,
    MAC_B,
    OTHER_ADDRESS,
    OTHER_UUID,
    mfg,
)

bt = ha_stubs.sys.modules["homeassistant.components.bluetooth"]


def info(address: str = BRUSH_ADDRESS, data: dict | None = None):
    return ha_stubs.BluetoothServiceInfoBleak(address=address, manufacturer_data=data if data is not None else mfg())


def flow(entries=None) -> QuipConfigFlow:
    f = QuipConfigFlow()
    f.hass = ha_stubs.FakeHass(entries)
    return f


class TestBluetoothDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_confirm_create(self) -> None:
        f = flow()
        result = await f.async_step_bluetooth(info())
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["step_id"], "bluetooth_confirm")
        self.assertEqual(result["description_placeholders"], {"name": "quip Rev Smart EE01"})
        self.assertEqual(f.unique_id, BRUSH_UUID)
        self.assertTrue(f.context["confirm_only"])
        result = await f.async_step_bluetooth_confirm({})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "quip Rev Smart EE01")
        self.assertEqual(result["data"], {CONF_ADDRESS: BRUSH_ADDRESS})

    async def test_already_configured_aborts_and_refreshes_address(self) -> None:
        entry = ha_stubs.ConfigEntry(data={CONF_ADDRESS: "AA:BB:CC:DD:EE:77"}, unique_id=BRUSH_UUID)
        f = flow([entry])
        with self.assertRaises(ha_stubs.AbortFlow) as ctx:
            await f.async_step_bluetooth(info())
        self.assertEqual(ctx.exception.reason, "already_configured")
        self.assertEqual(entry.data[CONF_ADDRESS], BRUSH_ADDRESS)

    async def test_non_quip_payload_aborts(self) -> None:
        result = await flow().async_step_bluetooth(info(data={0x004C: b"\x02\x15"}))
        self.assertEqual(result, {"type": "abort", "reason": "not_supported"})
        result = await flow().async_step_bluetooth(info(data={0x07F8: b"\x00\x01\x02"}))
        self.assertEqual(result["reason"], "not_supported")


class TestUserStep(unittest.IsolatedAsyncioTestCase):
    async def test_lists_unconfigured_brushes_and_creates(self) -> None:
        entry = ha_stubs.ConfigEntry(data={CONF_ADDRESS: OTHER_ADDRESS}, unique_id=OTHER_UUID)
        f = flow([entry])
        seen = [info(), info(OTHER_ADDRESS, mfg(mac=MAC_B)), info("AA:BB:CC:DD:EE:03", {0x004C: b"\x02"})]
        with mock.patch.object(bt, "async_discovered_service_info", lambda hass, connectable: seen):
            result = await f.async_step_user()
        self.assertEqual(result["step_id"], "user")
        schema = result["data_schema"]
        self.assertEqual(schema({CONF_ADDRESS: BRUSH_UUID}), {CONF_ADDRESS: BRUSH_UUID})
        with self.assertRaises(Exception):
            schema({CONF_ADDRESS: OTHER_UUID})
        result = await f.async_step_user({CONF_ADDRESS: BRUSH_UUID})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {CONF_ADDRESS: BRUSH_ADDRESS})
        self.assertEqual(f.unique_id, BRUSH_UUID)

    async def test_no_devices(self) -> None:
        with mock.patch.object(bt, "async_discovered_service_info", lambda hass, connectable: []):
            result = await flow().async_step_user()
        self.assertEqual(result, {"type": "abort", "reason": "no_devices_found"})

    async def test_same_brush_two_addresses_listed_once(self) -> None:
        seen = [info(), info("AA:BB:CC:DD:EE:55")]
        f = flow()
        with mock.patch.object(bt, "async_discovered_service_info", lambda hass, connectable: seen):
            await f.async_step_user()
        self.assertEqual(list(f._discovered), [BRUSH_UUID])


class TestOptions(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_and_save(self) -> None:
        entry = ha_stubs.ConfigEntry(data={CONF_ADDRESS: BRUSH_ADDRESS}, unique_id=BRUSH_UUID)
        f = QuipOptionsFlow()
        f.config_entry = entry
        result = await f.async_step_init()
        self.assertEqual(result["step_id"], "init")
        validated = result["data_schema"]({})
        self.assertEqual(validated, {CONF_AUTO_SYNC: True, CONF_MIN_INTERVAL: 60})
        with self.assertRaises(Exception):
            result["data_schema"]({CONF_AUTO_SYNC: True, CONF_MIN_INTERVAL: 5})
        result = await f.async_step_init({CONF_AUTO_SYNC: False, CONF_MIN_INTERVAL: 120.0})
        self.assertEqual(result["data"], {CONF_AUTO_SYNC: False, CONF_MIN_INTERVAL: 120})

    async def test_form_shows_current_values(self) -> None:
        entry = ha_stubs.ConfigEntry(
            data={CONF_ADDRESS: BRUSH_ADDRESS}, unique_id=BRUSH_UUID,
            options={CONF_AUTO_SYNC: False, CONF_MIN_INTERVAL: 300},
        )
        f = QuipOptionsFlow()
        f.config_entry = entry
        result = await f.async_step_init()
        self.assertEqual(result["data_schema"]({}), {CONF_AUTO_SYNC: False, CONF_MIN_INTERVAL: 300})


if __name__ == "__main__":
    unittest.main()
