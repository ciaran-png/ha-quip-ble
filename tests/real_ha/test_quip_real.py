"""Real HA 2026.11.3 checks for quip_ble. Synthetic bytes only."""
import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant import config_entries
from homeassistant.components.bluetooth import (
    MONOTONIC_TIME, BluetoothServiceInfoBleak, async_get_advertisement_callback,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.quip_ble.coordinator import QuipCoordinator
from tests.common import BRUSH_ADDRESS, BRUSH_UUID, TS_RUN1, TS_RUN2, FakeBrush, FakeClient, mfg, run_record

DOMAIN = "quip_ble"


def info(activations=3, battery=47, connectable=True, raw=None):
    md = {0x07F8: raw} if raw else mfg(activations, battery)
    uuids = ["0000fd8d-0000-1000-8000-00805f9b34fb"]
    return BluetoothServiceInfoBleak(
        name="nimble", address=BRUSH_ADDRESS, rssi=-62, manufacturer_data=md, service_data={},
        service_uuids=uuids, source="00:00:00:00:00:01", device=BLEDevice(BRUSH_ADDRESS, None, None),
        advertisement=AdvertisementData(None, md, {}, uuids, None, -62, ()),
        connectable=connectable, time=MONOTONIC_TIME(), tx_power=None,
    )


@pytest.fixture
async def bt(hass, mock_bluetooth_adapters, mock_bleak_scanner_start):
    MockConfigEntry(domain="bluetooth", unique_id="00:00:00:00:00:01").add_to_hass(hass)
    assert await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()


async def settle(hass):
    for _ in range(3):
        await hass.async_block_till_done()
        await asyncio.sleep(0.05)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()


def fake_connect(brush, clients):
    async def connect(client_cls, device, name, **kwargs):
        client = FakeClient(brush)
        clients.append(client)
        return client
    return connect


async def test_discovery_setup_sync_events_options_unload(hass, bt):
    brush = FakeBrush([run_record(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run_record(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
    clients = []
    events = []
    hass.bus.async_listen("quip_ble_brush_run", lambda e: events.append(e.data))
    with patch("custom_components.quip_ble.coordinator.establish_connection", fake_connect(brush, clients)):
        async_get_advertisement_callback(hass)(info())
        await settle(hass)
        flows = [f for f in hass.config_entries.flow.async_progress(include_uninitialized=True) if f["handler"] == DOMAIN]
        assert len(flows) == 1, flows
        flow = flows[0]
        assert flow["context"]["source"] == config_entries.SOURCE_BLUETOOTH
        assert flow["context"]["unique_id"] == BRUSH_UUID
        res = await hass.config_entries.flow.async_configure(flow["flow_id"])
        assert res["type"] is FlowResultType.FORM and res["step_id"] == "bluetooth_confirm", res
        res = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
        assert res["type"] is FlowResultType.CREATE_ENTRY
        assert res["title"] == "quip Rev Smart EE01"
        await hass.async_block_till_done()
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        assert entry.state is ConfigEntryState.LOADED
        # The brush advertised seconds ago and has never synced: first-setup sync, once.
        await settle(hass)
        assert len(clients) == 1 and clients[0].disconnects == 1
        reg = er.async_get(hass)
        ents = {e.translation_key or e.original_device_class: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
        print("ENTITIES", sorted(ents))
        assert "last_session" in ents and "last_session_duration" in ents and "intensity" in ents
        # A new counter inside the minimum interval: no second connection.
        async_get_advertisement_callback(hass)(info(activations=4, battery=46))
        await settle(hass)
        assert len(clients) == 1, [c.disconnects for c in clients]
        assert [e["run_index"] for e in events] == [1, 2]
        assert events[1]["zone_3_coverage"] == 100 and events[1]["device_id"]
        st = hass.states.get(ents["last_session_duration"])
        assert st.state == "121", st
        assert st.attributes["unit_of_measurement"] == "s"
        ls = hass.states.get(ents["last_session"])
        assert ls.attributes["duration_seconds"] == 121 and len(ls.attributes["history"]) == 2
        assert hass.states.get(ents["qualifying_sessions_total"]).state == "1"
        assert hass.states.get(ents["battery"]).state == "46"
        assert hass.states.get(ents["last_session_qualifying"]).state == "on"
        # Same counter again: no new connection.
        async_get_advertisement_callback(hass)(info(activations=4, battery=45))
        await settle(hass)
        assert len(clients) == 1
        # Sync button while awake.
        btn = ents["sync"]
        await hass.services.async_call("button", "press", {"entity_id": btn}, blocking=True)
        assert len(clients) == 2 and clients[1].disconnects == 1
        # Options flow.
        res = await hass.config_entries.options.async_init(entry.entry_id)
        assert res["type"] is FlowResultType.FORM
        res = await hass.config_entries.options.async_configure(res["flow_id"], {"auto_sync": False, "min_sync_interval": 120})
        assert res["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {"auto_sync": False, "min_sync_interval": 120}
        # Restart: unload, set up again, values come from the Store with no connection.
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(ents["last_session_duration"]).state == "121"
        assert hass.states.get(ents["sessions_today"]).state not in ("unknown", "unavailable")
        assert len(clients) == 2


async def test_identical_payload_still_starts_armed_sync(hass, bt):
    """Home Assistant skips callbacks for a repeated payload; the cache check covers it."""
    brush = FakeBrush([run_record(1, TS_RUN1, 121)])
    clients = []
    entry = MockConfigEntry(domain=DOMAIN, unique_id=BRUSH_UUID, data={"address": BRUSH_ADDRESS},
                            options={"auto_sync": False}, title="quip Rev Smart EE01")
    entry.add_to_hass(hass)
    with patch("custom_components.quip_ble.coordinator.establish_connection", fake_connect(brush, clients)):
        async_get_advertisement_callback(hass)(info(activations=3))
        assert await hass.config_entries.async_setup(entry.entry_id)
        await settle(hass)
        assert clients == []  # auto-sync off
        coordinator = entry.runtime_data
        coordinator.state.sync_pending = True
        # Same payload again: no callback from Home Assistant.
        async_get_advertisement_callback(hass)(info(activations=3))
        await hass.async_block_till_done()
        assert clients == []
        await settle(hass)  # fires the 5 s cache check
        await settle(hass)
        assert len(clients) == 1 and clients[0].disconnects == 1
        assert coordinator.state.sync_pending is False
        await hass.config_entries.async_unload(entry.entry_id)


async def test_older_smart_brush_reloads_to_two_sensors(hass, bt, hass_storage):
    """The first advert clears the made-up values; the second session removes the entities."""
    brush_id = bytes(range(8))
    entry = MockConfigEntry(domain=DOMAIN, unique_id=brush_id.hex().upper(), data={"address": BRUSH_ADDRESS},
                            title="quip Smart 0607")
    entry.add_to_hass(hass)
    # What an earlier release stored from the same advert.
    hass_storage[f"quip_ble.{entry.entry_id}"] = {
        "version": 1, "data": {"hw_model": "050607", "battery_percent": 1, "activations": 7}}
    clients = []
    with patch("custom_components.quip_ble.coordinator.establish_connection", fake_connect(None, clients)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reg = er.async_get(hass)
        assert len(er.async_entries_for_config_entry(reg, entry.entry_id)) == 24
        first = entry.runtime_data
        for runs in (330, 331):
            raw = bytes(2) + brush_id + bytes(6) + runs.to_bytes(2, "big")
            async_get_advertisement_callback(hass)(info(raw=raw))
            await settle(hass)
            if runs == 330:
                assert entry.runtime_data is first
                assert first.state.battery_percent is None and first.state.stored_run_count == 330
                assert len(er.async_entries_for_config_entry(reg, entry.entry_id)) == 24
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is not first
        ents = {e.unique_id.partition("-")[2]: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
        assert set(ents) == {"stored_sessions", "signal_strength"}
        assert hass.states.get(ents["stored_sessions"]).state == "331"
        assert clients == []
        await hass.config_entries.async_unload(entry.entry_id)


async def test_older_brush_reloads_once_while_the_store_cannot_write(hass, bt):
    """Home Assistant logs a failed Store write and goes on. The cached advert is replayed after the reload."""
    brush_id = bytes(range(8))
    entry = MockConfigEntry(domain=DOMAIN, unique_id=brush_id.hex().upper(), data={"address": BRUSH_ADDRESS},
                            title="quip Smart 0607")
    entry.add_to_hass(hass)
    write_data = Store._async_write_data

    async def no_space(self, *args):
        if self.key.startswith("quip_ble."):
            raise WriteError("No space left on device")
        await write_data(self, *args)

    with (
        patch.object(Store, "_async_write_data", no_space),
        patch("custom_components.quip_ble.coordinator.QuipCoordinator.async_start", autospec=True,
              side_effect=QuipCoordinator.async_start) as start,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        for runs in (330, 331):
            raw = bytes(2) + brush_id + bytes(6) + runs.to_bytes(2, "big")
            async_get_advertisement_callback(hass)(info(raw=raw))
            # Not async_block_till_done: it would never return from a reload loop.
            await asyncio.sleep(0.5)
        setups = start.call_count
        with patch.object(Store, "_async_write_data", write_data):
            await asyncio.sleep(0.5)
        assert setups == 2
        assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 2
        await hass.config_entries.async_unload(entry.entry_id)


async def test_sync_reports_the_runs_while_the_store_cannot_write(hass, bt):
    """Home Assistant 2027.1 raises a failed Store write. The runs read from the brush still go out."""
    brush = FakeBrush([run_record(1, TS_RUN1, 121)])
    entry = MockConfigEntry(domain=DOMAIN, unique_id=BRUSH_UUID, data={"address": BRUSH_ADDRESS},
                            options={"auto_sync": False}, title="quip Rev Smart EE01")
    entry.add_to_hass(hass)
    events = []
    hass.bus.async_listen("quip_ble_brush_run", lambda e: events.append(e.data))
    with (
        patch("custom_components.quip_ble.coordinator.establish_connection", fake_connect(brush, [])),
        patch.object(Store, "_async_write_data", side_effect=WriteError("No space left on device")),
    ):
        async_get_advertisement_callback(hass)(info(activations=3))
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert await entry.runtime_data.async_request_sync() == "synced"
        await hass.async_block_till_done()
        assert [e["run_index"] for e in events] == [1]
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_unlisted_hardware_keeps_its_entities(hass, bt, hass_storage):
    """A Rev Smart layout with another tuple and an address starting 00 also fits the older layout."""
    raw = bytes.fromhex("0000bbccddee01" "060103" "020604" "000003" "2f" "00")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=raw[2:10].hex().upper(), data={"address": BRUSH_ADDRESS},
                            title="quip Smart EE01")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    first = entry.runtime_data
    for frame in (raw, raw[:-1] + b"\x01", raw):
        async_get_advertisement_callback(hass)(info(raw=frame))
        await settle(hass)
    state = first.state
    assert (state.hw_model, state.battery_percent, state.activations, state.firmware_version) == ("060103", 47, 3, "2.6.4")
    assert entry.runtime_data is first
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 24
    await hass.config_entries.async_unload(entry.entry_id)


async def test_renamed_entity_stays_in_place(hass, bt):
    """A new entity ID keeps the same listener, and adverts update the new ID."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=BRUSH_UUID, data={"address": BRUSH_ADDRESS},
                            options={"auto_sync": False}, title="quip Rev Smart EE01")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async_get_advertisement_callback(hass)(info(battery=47))
    await settle(hass)
    reg = er.async_get(hass)
    old = reg.async_get_entity_id("sensor", DOMAIN, f"{BRUSH_UUID}-battery")
    assert hass.states.get(old).state == "47"
    with patch.object(QuipCoordinator, "async_add_listener") as add_listener:
        reg.async_update_entity(old, new_entity_id="sensor.renamed_battery")
        await hass.async_block_till_done()
    add_listener.assert_not_called()
    assert hass.states.get(old) is None
    assert hass.states.get("sensor.renamed_battery").state == "47"
    async_get_advertisement_callback(hass)(info(activations=4, battery=45))
    await settle(hass)
    assert hass.states.get("sensor.renamed_battery").state == "45"
    assert hass.states.get(old) is None
    await hass.config_entries.async_unload(entry.entry_id)
