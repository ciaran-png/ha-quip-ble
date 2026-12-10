"""Coordinator: adverts, auto-sync trigger, debounce, persistence, connection hygiene."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from tests import ha_stubs

ha_stubs.install()

from bleak.exc import BleakError  # noqa: E402

from custom_components import quip_ble  # noqa: E402
from custom_components.quip_ble import coordinator as coord_mod  # noqa: E402
from custom_components.quip_ble import sensor as sensor_mod  # noqa: E402
from custom_components.quip_ble.const import (  # noqa: E402
    CONF_ADDRESS,
    CONF_AUTO_SYNC,
    CONF_MIN_INTERVAL,
    DOMAIN,
    SERVICE_GET_SESSIONS,
    EVENT_BRUSH_RUN,
)
from custom_components.quip_ble.coordinator import QuipCoordinator, store_key  # noqa: E402
from custom_components.quip_ble.models import QuipState  # noqa: E402
from custom_components.quip_ble.parser import (  # noqa: E402
    CMD_FETCH_RUNS,
    CMD_GET_STATUS,
    CMD_GET_TIME,
    QUIP_COMPANY_ID,
)

from tests.common import (  # noqa: E402
    BRUSH_ADDRESS,
    BRUSH_UUID,
    MAC_B,
    TS_RUN1,
    TS_RUN2,
    FakeBrush,
    FakeClient,
    capture_integration_logs,
    mfg,
    run_record,
)

bt = ha_stubs.sys.modules["homeassistant.components.bluetooth"]
NY = ZoneInfo("America/New_York")


class Harness:
    """One brush entry with a fake brush behind establish_connection."""

    def __init__(self, options: dict | None = None, brush: FakeBrush | None = None) -> None:
        self.entry = ha_stubs.ConfigEntry(
            data={CONF_ADDRESS: BRUSH_ADDRESS}, unique_id=BRUSH_UUID, options=options
        )
        self.hass = ha_stubs.FakeHass([self.entry])
        self.brush = brush or FakeBrush(
            [run_record(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run_record(2, TS_RUN2, 121, (16, 29, 35, 20), 19)]
        )
        self.clients: list[FakeClient] = []
        self.connect_error: BaseException | None = None
        self.ble_device: object | None = object()
        self.last_info_age = 1.0
        self.active = 0
        self.max_active = 0

    async def connect(self, client_cls, device, name, **kwargs):
        await asyncio.sleep(0)
        if self.connect_error is not None:
            raise self.connect_error
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        client = FakeClient(self.brush)
        original = client.disconnect

        async def disconnect() -> None:
            self.active -= 1
            await original()

        client.disconnect = disconnect  # type: ignore[method-assign]
        self.clients.append(client)
        return client

    def last_service_info(self, hass, address, connectable=False):
        return ha_stubs.BluetoothServiceInfoBleak(
            address=BRUSH_ADDRESS, manufacturer_data=mfg(), time=ha_stubs.monotonic() - self.last_info_age
        )

    def patches(self) -> list:
        return [
            mock.patch.object(coord_mod, "establish_connection", self.connect),
            mock.patch.object(bt, "async_ble_device_from_address", lambda *a, **k: self.ble_device),
            mock.patch.object(bt, "async_last_service_info", self.last_service_info),
        ]


class CoordinatorTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        ha_stubs.FAKE_STORAGE.clear()
        ha_stubs.CLOCK.value = 10_000.0
        ha_stubs.DT.tz = NY
        ha_stubs.DT.now = datetime(2026, 12, 10, 2, 30, tzinfo=UTC)  # 21:30 on 12-09 in NY
        self.h = Harness()
        for p in self.h.patches():
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self) -> None:
        ha_stubs.CLOCK.value = None
        ha_stubs.DT.now = None

    async def setup_entry(self, harness: Harness | None = None) -> QuipCoordinator:
        h = harness or self.h
        await quip_ble.async_setup_entry(h.hass, h.entry)
        return h.entry.runtime_data

    def seed_store(self, **fields) -> None:
        state = QuipState(**fields)
        ha_stubs.FAKE_STORAGE[store_key("entry1")] = ha_stubs.json.dumps(
            {"version": 1, "data": state.to_store()}
        )

    def advert(self, coordinator: QuipCoordinator, activations: int = 5, battery: int = 47,
               mac: bytes | None = None, age: float = 0.5, address: str = BRUSH_ADDRESS, rssi: int = -60) -> None:
        info = ha_stubs.BluetoothServiceInfoBleak(
            address=address,
            manufacturer_data=mfg(activations, battery, mac) if mac else mfg(activations, battery),
            time=ha_stubs.monotonic() - age,
            rssi=rssi,
        )
        coordinator._async_handle_advert(info, bt.BluetoothChange.ADVERTISEMENT)

    async def drain(self, coordinator: QuipCoordinator) -> None:
        for task in list(coordinator.entry.background_tasks):
            await task


class TestSetupAndRestore(CoordinatorTestCase):
    async def test_restart_restores_from_store_without_connecting(self) -> None:
        self.seed_store(cursor=2, synced_activations=4, last_sync="2026-12-10T02:20:00+00:00",
                        battery_percent=48, stored_run_count=2, intensity=3, qualifying_total=1,
                        days={"2026-12-09": [2, 1]},
                        runs=[{"run_index": 2, "start_timestamp": TS_RUN2, "start": "x", "local_date": "2026-12-09",
                               "duration_seconds": 121, "zone_seconds": [16, 29, 35, 20],
                               "zone_coverage": [53, 97, 100, 67], "pressure_or_idle_seconds": 19,
                               "intensity": 3, "battery_percent": 48, "qualifying": True,
                               "firmware_version": "2.6.4.0"}])
        coordinator = await self.setup_entry()
        values = coordinator.values()
        self.assertEqual(values["battery"], 48)
        self.assertEqual(values["last_session_duration"], 121)
        self.assertEqual(values["sessions_today"], 2)
        self.assertEqual(values["streak"], 1)
        self.assertEqual(self.h.clients, [])
        self.assertEqual(self.h.hass.config_entries.forwarded[0][1], ["binary_sensor", "button", "sensor"])
        cb, matcher, mode = self.h.hass.bt_callbacks[0]
        self.assertEqual(matcher, {"manufacturer_id": 0x07F8, "connectable": False})
        self.assertEqual(mode, bt.BluetoothScanningMode.PASSIVE)
        self.assertEqual(self.h.hass.time_trackers[0][1], {"hour": 0, "minute": 0, "second": 1})
        self.assertEqual(self.h.hass.interval_trackers[0][1].total_seconds(), 5)

    async def test_replayed_cache_after_restart_does_not_connect(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, age=600.0)
        await self.drain(coordinator)
        self.assertEqual(self.h.clients, [])
        self.assertEqual(coordinator.values()["battery"], 47)

    async def test_unload_saves_and_remove_deletes_store(self) -> None:
        coordinator = await self.setup_entry()
        self.assertTrue(self.h.hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS))
        self.advert(coordinator, age=600.0)
        await quip_ble.async_unload_entry(self.h.hass, self.h.entry)
        # The last entry to unload takes get_sessions with it.
        self.assertFalse(self.h.hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS))
        # Callbacks and timers stop before the final save, so no advert can
        # schedule a delayed write that outlives the entry.
        self.assertEqual(self.h.hass.bt_callbacks, [])
        self.assertEqual(self.h.hass.interval_trackers, [])
        self.assertEqual(self.h.hass.time_trackers, [])
        self.assertIn(store_key("entry1"), ha_stubs.FAKE_STORAGE)
        await quip_ble.async_remove_entry(self.h.hass, self.h.entry)
        self.assertNotIn(store_key("entry1"), ha_stubs.FAKE_STORAGE)
        for unsub in self.h.entry.unload_callbacks:
            unsub()
        self.assertEqual(self.h.hass.bt_callbacks, [])


class TestAdverts(CoordinatorTestCase):
    async def test_other_brush_is_ignored(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, mac=MAC_B, battery=12)
        self.assertIsNone(coordinator.values()["battery"])
        self.assertEqual(self.h.clients, [])

    async def test_advert_updates_values_address_and_listeners(self) -> None:
        coordinator = await self.setup_entry()
        calls = []
        coordinator.async_add_listener(lambda: calls.append(1))
        self.advert(coordinator, battery=45, address="AA:BB:CC:DD:EE:99", rssi=-71, age=600)
        self.assertEqual(coordinator.values()["battery"], 45)
        self.assertEqual(coordinator.values()["signal_strength"], -71)
        self.assertEqual(self.h.entry.data[CONF_ADDRESS], "AA:BB:CC:DD:EE:99")
        self.assertEqual(len(calls), 1)
        await coordinator.store.async_flush()
        self.assertEqual(QuipState.from_store(await coordinator.store.async_load()).battery_percent, 45)

    async def test_midnight_rolls_today_over(self) -> None:
        self.seed_store(last_sync="2026-12-10T02:20:00+00:00", days={"2026-12-09": [2, 2]})
        coordinator = await self.setup_entry()
        calls = []
        coordinator.async_add_listener(lambda: calls.append(1))
        self.assertEqual(coordinator.values()["sessions_today"], 2)
        ha_stubs.DT.now = datetime(2026, 12, 10, 5, 0, 1, tzinfo=UTC)  # 00:00:01 on 12-10 in NY
        action = self.h.hass.time_trackers[0][0]
        action(ha_stubs.DT.now)
        self.assertEqual(calls, [1])
        self.assertEqual(coordinator.values()["sessions_today"], 0)
        self.assertEqual(coordinator.values()["streak"], 1)


class TestAutoSync(CoordinatorTestCase):
    async def test_first_fresh_advert_syncs_everything_once(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        self.assertEqual(self.h.clients[0].disconnects, 1)
        self.assertEqual(coordinator.state.cursor, 2)
        self.assertEqual(coordinator.state.synced_activations, 2)
        events = [e for e in self.h.hass.bus.events if e[0] == EVENT_BRUSH_RUN]
        self.assertEqual([e[1]["run_index"] for e in events], [1, 2])
        self.assertTrue(all(e[1]["initial_sync"] for e in events))
        self.assertEqual(events[1][1]["zone_3_coverage"], 100)
        values = coordinator.values()
        self.assertEqual(values["sessions_today"], 2)
        self.assertEqual(values["qualifying_sessions_today"], 1)
        self.assertEqual(values["streak"], 1)
        # Persisted.
        stored = QuipState.from_store(await coordinator.store.async_load())
        self.assertEqual(stored.cursor, 2)

    async def test_counter_increase_syncs_only_new_runs(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.h.brush.runs.append(run_record(3, TS_RUN2 + 600, 125))
        ha_stubs.CLOCK.value += 120
        self.advert(coordinator, activations=3)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 2)
        events = [e[1] for e in self.h.hass.bus.events if e[0] == EVENT_BRUSH_RUN]
        self.assertEqual(events[-1]["run_index"], 3)
        self.assertFalse(events[-1]["initial_sync"])
        self.assertEqual(coordinator.state.qualifying_total, 2)

    async def test_same_counter_does_not_connect(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        ha_stubs.CLOCK.value += 600
        self.advert(coordinator, activations=2, battery=40)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)

    async def test_burst_of_adverts_makes_one_connection(self) -> None:
        coordinator = await self.setup_entry()
        for n in range(5):
            self.advert(coordinator, activations=2 + n, battery=47 - n)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)

    async def test_min_interval_between_attempts(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        ha_stubs.CLOCK.value += 30
        self.advert(coordinator, activations=3)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        ha_stubs.CLOCK.value += 31
        self.advert(coordinator, activations=3, battery=46)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 2)

    async def test_option_interval_and_auto_sync_off(self) -> None:
        h = Harness(options={CONF_AUTO_SYNC: False, CONF_MIN_INTERVAL: 300})
        for p in h.patches():
            p.start()
            self.addCleanup(p.stop)
        coordinator = await self.setup_entry(h)
        self.assertEqual(coordinator.options[CONF_MIN_INTERVAL], 300.0)
        self.advert(coordinator, activations=9)
        await self.drain(coordinator)
        self.assertEqual(h.clients, [])

    async def test_stopping_hass_does_not_connect(self) -> None:
        coordinator = await self.setup_entry()
        self.h.hass.is_stopping = True
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(self.h.clients, [])


class TestConnectionHygiene(CoordinatorTestCase):
    async def test_connect_failure_keeps_cursor_and_retries_next_wake(self) -> None:
        coordinator = await self.setup_entry()
        self.h.connect_error = BleakError("synthetic")
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(coordinator.state.cursor, 0)
        self.assertIsNone(coordinator.state.synced_activations)
        self.assertEqual(coordinator.last_sync_error, "BleakError")
        self.assertEqual(self.h.hass.bus.events, [])
        self.h.connect_error = None
        ha_stubs.CLOCK.value += 61
        self.advert(coordinator, activations=2, battery=46)
        await self.drain(coordinator)
        self.assertEqual(coordinator.state.cursor, 2)

    async def _session_failure(self, configure, timeout: float | None = None) -> QuipCoordinator:
        coordinator = await self.setup_entry()
        configure(self.h.brush)
        ctx = mock.patch.object(coord_mod, "SYNC_SESSION_TIMEOUT_SECONDS", timeout) if timeout else None
        if ctx:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        self.assertEqual(self.h.clients[0].disconnects, 1)
        self.assertEqual(self.h.active, 0)
        self.assertEqual(coordinator.state.cursor, 0)
        self.assertFalse(coordinator.state.has_synced)
        return coordinator

    async def test_error_status_disconnects(self) -> None:
        c = await self._session_failure(lambda b: setattr(b, "fail_cmd", CMD_GET_STATUS))
        self.assertEqual(c.last_sync_error, "RuntimeError")

    async def test_bad_crc_disconnects(self) -> None:
        c = await self._session_failure(lambda b: setattr(b, "corrupt_cmd", CMD_FETCH_RUNS))
        self.assertEqual(c.last_sync_error, "ValueError")

    async def test_short_reply_disconnects(self) -> None:
        c = await self._session_failure(lambda b: setattr(b, "empty_cmd", CMD_GET_TIME))
        self.assertEqual(c.last_sync_error, "error")

    async def test_stalled_session_is_capped_and_disconnects(self) -> None:
        c = await self._session_failure(lambda b: setattr(b, "stall_cmd", CMD_FETCH_RUNS), timeout=0.05)
        self.assertEqual(c.last_sync_error, "TimeoutError")

    async def test_disconnect_error_is_swallowed(self) -> None:
        coordinator = await self.setup_entry()
        original_connect = self.h.connect

        async def connect(*args, **kwargs):
            client = await original_connect(*args, **kwargs)

            async def broken() -> None:
                client.disconnects += 1
                raise BleakError("synthetic")

            client.disconnect = broken
            return client

        with mock.patch.object(coord_mod, "establish_connection", connect):
            self.assertTrue(await coordinator.async_sync())
        self.assertEqual(self.h.clients[0].disconnects, 1)

    async def test_one_connection_at_a_time(self) -> None:
        coordinator = await self.setup_entry()
        results = await asyncio.gather(coordinator.async_sync(), coordinator.async_sync())
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.h.clients), 1)
        self.assertEqual(self.h.max_active, 1)

    async def test_no_connectable_scanner_arms_pending(self) -> None:
        coordinator = await self.setup_entry()
        self.h.ble_device = None
        self.assertFalse(await coordinator.async_sync())
        self.assertTrue(coordinator.state.sync_pending)
        self.assertEqual(self.h.clients, [])

    async def test_passive_advert_before_connectable_proxy_does_not_throttle_sync(self) -> None:
        """Regression for 02:01:14 race: passive hci0 advert 1 s before connectable proxy."""
        coordinator = await self.setup_entry()
        self.h.ble_device = None
        self.advert(coordinator, activations=6, rssi=-54)
        await self.drain(coordinator)
        self.assertEqual(self.h.clients, [])
        self.assertTrue(coordinator.state.sync_pending)
        self.assertIsNone(coordinator._last_attempt)

        # 1 s later, connectable ESPHome proxy hears the same wake: must sync immediately.
        ha_stubs.CLOCK.value += 1.0
        self.h.ble_device = object()
        self.advert(coordinator, activations=6, rssi=-76)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        self.assertFalse(coordinator.state.sync_pending)
        self.assertEqual(coordinator.state.synced_activations, 6)

    async def test_cache_timer_retries_pending_sync_after_min_interval_clears(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)

        # New run advert arrives 57 s later (< 60 s min_interval), then no new packet arrives.
        ha_stubs.CLOCK.value += 57.0
        self.h.brush.runs.append(run_record(3, TS_RUN2 + 600, 121))
        self.h.last_info_age = 4.0
        self.advert(coordinator, activations=3)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)

        # 5 s later (62 s >= 60 s min_interval, advert still < 12 s fresh), cache check fires sync!
        ha_stubs.CLOCK.value += 5.0
        with mock.patch.object(
            bt,
            "async_last_service_info",
            lambda *a, **k: ha_stubs.BluetoothServiceInfoBleak(
                address=BRUSH_ADDRESS,
                manufacturer_data=mfg(3, 46),
                time=ha_stubs.monotonic() - 5.0,
            ),
        ):
            coordinator._async_check_cache()
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 2)
        self.assertEqual(coordinator.state.synced_activations, 3)

    async def test_logs_carry_no_identifiers(self) -> None:
        # Real bleak errors often carry the address, so the test errors do too.
        coordinator = await self.setup_entry()
        errors = [
            BleakError(f"Device with address {BRUSH_ADDRESS} was not found"),
            BleakError(f"Device {BRUSH_UUID} disconnected"),
            TimeoutError(f"Timeout connecting to {BRUSH_ADDRESS}"),
        ]
        with capture_integration_logs() as records:
            for err in errors:
                self.h.connect_error = err
                await coordinator.async_sync()
                self.assertNotIn(BRUSH_ADDRESS, coordinator.last_sync_error)
                self.assertNotIn(BRUSH_UUID, coordinator.last_sync_error)
            self.h.connect_error = None
            await coordinator.async_sync()
        self.assertTrue(records)
        for record in records:
            message = record.getMessage() + " " + " ".join(str(a) for a in (record.args or ()))
            self.assertNotIn(BRUSH_ADDRESS, message)
            self.assertNotIn(BRUSH_UUID, message)

    async def test_failures_back_off(self) -> None:
        coordinator = await self.setup_entry()
        self.h.brush.fail_cmd = CMD_GET_STATUS
        # Ten wakes, 61 s apart, each with a fresh advert and a new counter.
        for n in range(10):
            self.advert(coordinator, activations=2 + n, battery=47 if n % 2 else 40)
            await self.drain(coordinator)
            ha_stubs.CLOCK.value += 61
        # Attempts at 0 s and 61 s, then the 5 min wait: 61 + 300 = 361 s,
        # the wake at 366 s. Then 30 min, past the last wake at 549 s.
        self.assertEqual(len(self.h.clients), 3)
        self.assertEqual(coordinator.failures, 3)
        attrs = sensor_mod._last_sync_attrs(coordinator)
        self.assertEqual(attrs["consecutive_failures"], 3)
        self.assertIsNotNone(attrs["next_attempt"])
        # Stable between failures: reading later gives the same value.
        ha_stubs.CLOCK.value += 7
        ha_stubs.DT.now = ha_stubs.DT.now.replace(minute=59)
        self.assertEqual(sensor_mod._last_sync_attrs(coordinator), attrs)
        # A button press clears the back-off and syncs now.
        self.h.brush.fail_cmd = None
        self.assertEqual(await coordinator.async_request_sync(), "synced")
        self.assertEqual(len(self.h.clients), 4)
        self.assertEqual(coordinator.failures, 0)
        self.assertIsNone(sensor_mod._last_sync_attrs(coordinator)["next_attempt"])

    async def test_failed_button_sync_is_backed_off_too(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, age=600)
        self.h.brush.fail_cmd = CMD_GET_STATUS
        self.assertEqual(await coordinator.async_request_sync(), "failed")
        # Pending sync, wakes every 16 s: nothing until 60 s have passed.
        for _ in range(3):
            ha_stubs.CLOCK.value += 16
            self.advert(coordinator, activations=7)
            await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        ha_stubs.CLOCK.value += 16
        self.advert(coordinator, activations=8)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 2)

    async def test_catch_up_continues_on_next_wake(self) -> None:
        self.h.brush = FakeBrush([run_record(i, TS_RUN1 + i * 60, 121) for i in range(1, 61)])
        coordinator = await self.setup_entry()
        coordinator.state.cursor = 5
        coordinator.state.last_sync = "2026-12-01T00:00:00+00:00"
        coordinator.state.synced_activations = 1
        coordinator.state.runs = [{"run_index": 5, "start_timestamp": TS_RUN1 + 300}]
        self.advert(coordinator, activations=9)
        await self.drain(coordinator)
        self.assertEqual(coordinator.state.cursor, 35)
        self.assertTrue(coordinator.state.sync_pending)
        self.assertEqual(coordinator.state.synced_activations, 1)
        ha_stubs.CLOCK.value += 20
        self.advert(coordinator, activations=9, battery=40)
        await self.drain(coordinator)
        self.assertEqual(coordinator.state.cursor, 60)
        self.assertFalse(coordinator.state.sync_pending)
        self.assertEqual(coordinator.state.synced_activations, 9)
        events = [e[1]["run_index"] for e in self.h.hass.bus.events if e[0] == EVENT_BRUSH_RUN]
        self.assertEqual(events, list(range(6, 61)))


class TestCacheAndHardware(CoordinatorTestCase):
    async def test_repeated_payload_from_cache_starts_armed_sync(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, activations=2, age=600)  # stale: no sync
        coordinator.state.sync_pending = True
        # Home Assistant would not call back for the same payload. The cache
        # check feeds the newer cached copy through the handler.
        self.h.last_info_age = 1.0
        check = self.h.hass.interval_trackers[0][0]
        check(None)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)
        self.assertFalse(coordinator.state.sync_pending)
        # Nothing newer in the cache: nothing happens.
        check(None)
        await self.drain(coordinator)
        self.assertEqual(len(self.h.clients), 1)

    async def test_unverified_hardware_is_never_connected(self) -> None:
        coordinator = await self.setup_entry()
        payload = bytearray(mfg(activations=2)[QUIP_COMPANY_ID])
        payload[7:10] = bytes.fromhex("070101")
        # brush_uuid spans the hardware bytes, so this is a different entry.
        coordinator.unique_id = bytes(payload[2:10]).hex().upper()
        info = ha_stubs.BluetoothServiceInfoBleak(
            address=BRUSH_ADDRESS, manufacturer_data={QUIP_COMPANY_ID: bytes(payload)},
            time=ha_stubs.monotonic(),
        )
        coordinator._async_handle_advert(info, bt.BluetoothChange.ADVERTISEMENT)
        await self.drain(coordinator)
        self.assertEqual(coordinator.values()["battery"], 47)
        self.assertEqual(self.h.clients, [])
        self.assertEqual(await coordinator.async_request_sync(), "unsupported")
        self.assertEqual(self.h.clients, [])

    async def test_device_model_follows_advert(self) -> None:
        coordinator = await self.setup_entry()
        self.h.hass.device_registry.devices["dev1"] = ha_stubs.DeviceEntry(
            id="dev1", identifiers={(DOMAIN, BRUSH_UUID)}, model="Smart"
        )
        self.advert(coordinator, age=600)
        device = self.h.hass.device_registry.devices["dev1"]
        self.assertEqual((device.model, device.model_id, device.sw_version), ("Rev Smart", "060102", "2.6.4"))


class TestRequestSync(CoordinatorTestCase):
    async def test_asleep_queues_then_next_wake_syncs_with_auto_off(self) -> None:
        h = Harness(options={CONF_AUTO_SYNC: False})
        h.last_info_age = 300.0
        for p in h.patches():
            p.start()
            self.addCleanup(p.stop)
        coordinator = await self.setup_entry(h)
        self.advert(coordinator, activations=2, age=600)  # known hardware, asleep
        self.assertEqual(await coordinator.async_request_sync(), "queued")
        self.assertEqual(h.clients, [])
        self.assertTrue(QuipState.from_store(await coordinator.store.async_load()).sync_pending)
        self.advert(coordinator, activations=2)
        await self.drain(coordinator)
        self.assertEqual(len(h.clients), 1)
        self.assertFalse(coordinator.state.sync_pending)

    async def test_awake_syncs_now(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, age=600)
        self.assertEqual(await coordinator.async_request_sync(), "synced")
        self.assertEqual(len(self.h.clients), 1)

    async def test_failure_stays_armed(self) -> None:
        coordinator = await self.setup_entry()
        self.advert(coordinator, age=600)
        self.h.connect_error = TimeoutError()
        self.assertEqual(await coordinator.async_request_sync(), "failed")
        self.assertTrue(coordinator.state.sync_pending)

    async def test_events_carry_device_id(self) -> None:
        coordinator = await self.setup_entry()
        self.h.hass.device_registry.devices["dev1"] = ha_stubs.DeviceEntry(
            id="dev1", identifiers={(DOMAIN, BRUSH_UUID)}, sw_version="2.6.4"
        )
        self.advert(coordinator, age=600)
        self.assertEqual(await coordinator.async_request_sync(), "synced")
        event = self.h.hass.bus.events[-1][1]
        self.assertEqual(event["device_id"], "dev1")
        self.assertEqual(event["entry_id"], "entry1")
        self.assertEqual(self.h.hass.device_registry.devices["dev1"].sw_version, "2.6.4.0")


if __name__ == "__main__":
    unittest.main()
