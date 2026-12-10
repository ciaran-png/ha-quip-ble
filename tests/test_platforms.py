"""Entities: values, classes, units, ids, attributes, the Sync button."""

from __future__ import annotations

from datetime import UTC, datetime
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from tests import ha_stubs

ha_stubs.install()

from custom_components.quip_ble import binary_sensor, button, sensor  # noqa: E402
from custom_components.quip_ble.const import CONF_ADDRESS, DOMAIN  # noqa: E402
from custom_components.quip_ble.coordinator import QuipCoordinator  # noqa: E402

from tests.common import BRUSH_ADDRESS, BRUSH_UUID, TS_RUN1, TS_RUN2  # noqa: E402
from tests.test_models import run, sync  # noqa: E402

SDC = ha_stubs.SensorDeviceClass
SSC = ha_stubs.SensorStateClass


def make_coordinator() -> QuipCoordinator:
    entry = ha_stubs.ConfigEntry(data={CONF_ADDRESS: BRUSH_ADDRESS}, unique_id=BRUSH_UUID)
    hass = ha_stubs.FakeHass([entry])
    c = QuipCoordinator(hass, entry, ha_stubs.Store(hass, 1, "quip_ble.entry1"))
    entry.runtime_data = c
    return c


async def setup(platform, coordinator: QuipCoordinator) -> list:
    added: list = []
    await platform.async_setup_entry(coordinator.hass, coordinator.entry, lambda ents: added.extend(ents))
    for entity in added:
        entity.hass = coordinator.hass
        await entity.async_added_to_hass()
    return added


class TestSensors(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        ha_stubs.DT.tz = ZoneInfo("America/New_York")
        ha_stubs.DT.now = datetime(2026, 12, 10, 2, 30, tzinfo=UTC)

    def tearDown(self) -> None:
        ha_stubs.DT.now = None

    async def test_entities_restore_and_update(self) -> None:
        c = make_coordinator()
        entities = {e.entity_description.key: e for e in await setup(sensor, c)}
        self.assertEqual(len(entities), 22)
        self.assertEqual(list(entities)[0], "last_session_duration")
        self.assertIsNone(entities["last_session"].native_value)
        sync(c.state, [run(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        c.rssi = -66
        c.async_update_listeners()
        self.assertEqual(entities["battery"].writes, 1)
        self.assertEqual(entities["battery"].native_value, 48)
        self.assertEqual(entities["last_session"].native_value, datetime.fromtimestamp(TS_RUN2, UTC))
        self.assertEqual(entities["last_session_duration"].native_value, 121)
        self.assertEqual(entities["zone_1_duration"].native_value, 16)
        self.assertEqual(entities["zone_1_coverage"].native_value, 53)
        self.assertEqual(entities["pressure_or_idle_duration"].native_value, 19)
        self.assertEqual(entities["intensity"].native_value, 3)
        self.assertEqual(entities["sessions_today"].native_value, 2)
        self.assertEqual(entities["qualifying_sessions_today"].native_value, 1)
        self.assertEqual(entities["streak"].native_value, 1)
        self.assertEqual(entities["qualifying_sessions_total"].native_value, 1)
        self.assertEqual(entities["stored_sessions"].native_value, 2)
        self.assertEqual(entities["signal_strength"].native_value, -66)
        self.assertEqual(entities["last_sync"].native_value, datetime(2026, 12, 9, 3, 0, tzinfo=UTC))
        attrs = entities["last_session"].extra_state_attributes
        self.assertEqual(attrs["duration_seconds"], 121)
        self.assertEqual(len(attrs["history"]), 2)
        self.assertIn("history", entities["last_session"]._unrecorded_attributes)
        self.assertIsNone(entities["battery"].extra_state_attributes)
        self.assertEqual(entities["last_sync"].extra_state_attributes["cursor"], 2)

    async def test_classes_units_and_ids(self) -> None:
        c = make_coordinator()
        entities = {e.entity_description.key: e for e in await setup(sensor, c)}
        d = {k: e.entity_description for k, e in entities.items()}
        self.assertEqual((d["battery"].device_class, d["battery"].native_unit_of_measurement), (SDC.BATTERY, "%"))
        for key in ("last_session_duration", "zone_4_duration", "pressure_or_idle_duration"):
            self.assertEqual(d[key].device_class, SDC.DURATION)
            self.assertEqual(d[key].native_unit_of_measurement, "s")
        self.assertEqual(d["last_session"].device_class, SDC.TIMESTAMP)
        self.assertEqual(d["zone_2_coverage"].native_unit_of_measurement, "%")
        self.assertEqual(d["streak"].native_unit_of_measurement, "d")
        self.assertEqual(d["qualifying_sessions_total"].state_class, SSC.TOTAL_INCREASING)
        self.assertEqual(d["motor_activations"].state_class, SSC.TOTAL_INCREASING)
        # Stored sessions can drop when the brush memory is cleared.
        self.assertEqual(d["stored_sessions"].state_class, SSC.MEASUREMENT)
        # RSSI changes on every advert: off by default.
        self.assertFalse(d["signal_strength"].entity_registry_enabled_default)
        self.assertTrue(d["battery"].entity_registry_enabled_default)
        self.assertEqual(d["signal_strength"].entity_category, ha_stubs.EntityCategory.DIAGNOSTIC)
        self.assertEqual(d["last_sync"].entity_category, ha_stubs.EntityCategory.DIAGNOSTIC)
        # toothbrush-card translation keys.
        self.assertEqual(d["last_session"].translation_key, "last_session")
        self.assertEqual(d["last_session_duration"].translation_key, "last_session_duration")
        self.assertEqual(d["intensity"].translation_key, "intensity")
        for key, entity in entities.items():
            self.assertEqual(entity.unique_id, f"{BRUSH_UUID}-{key}")
            self.assertIn((DOMAIN, BRUSH_UUID), entity.device_info.identifiers)
            # No Bluetooth connection: an address change would add one per reload.
            self.assertFalse(entity.device_info.connections)
            self.assertFalse(entity._attr_should_poll)


class TestBinaryAndButton(unittest.IsolatedAsyncioTestCase):
    async def test_qualifying_binary_sensor(self) -> None:
        c = make_coordinator()
        (entity,) = await setup(binary_sensor, c)
        self.assertIsNone(entity.is_on)
        sync(c.state, [run(1, TS_RUN1, 59)])
        self.assertFalse(entity.is_on)
        sync(c.state, [run(2, TS_RUN2, 121)])
        self.assertTrue(entity.is_on)
        self.assertEqual(entity.unique_id, f"{BRUSH_UUID}-last_session_qualifying")

    async def test_button_results(self) -> None:
        c = make_coordinator()
        (entity,) = await setup(button, c)
        self.assertEqual(entity.entity_description.translation_key, "sync")
        with mock.patch.object(c, "async_request_sync", mock.AsyncMock(return_value="unsupported")):
            with self.assertRaises(ha_stubs.HomeAssistantError) as ctx:
                await entity.async_press()
        self.assertEqual(ctx.exception.translation_key, "sync_not_verified")
        for result in ("synced", "queued", "running"):
            with mock.patch.object(c, "async_request_sync", mock.AsyncMock(return_value=result)):
                await entity.async_press()
        with mock.patch.object(c, "async_request_sync", mock.AsyncMock(return_value="failed")):
            with self.assertRaises(ha_stubs.HomeAssistantError) as ctx:
                await entity.async_press()
        self.assertEqual(ctx.exception.translation_key, "sync_failed")
        self.assertEqual(ctx.exception.translation_domain, DOMAIN)


if __name__ == "__main__":
    unittest.main()
