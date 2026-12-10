"""get_sessions and the Session history sensor.

Both list the runs held in the Store in the shape philips_sonicare_ble's
get_sessions answers with, which is what toothbrush-card's week view reads.
Neither may touch the radio.
"""

from __future__ import annotations

from datetime import UTC, datetime
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from tests import ha_stubs

ha_stubs.install()

import voluptuous  # noqa: E402

from custom_components.quip_ble import sensor  # noqa: E402
from custom_components.quip_ble.const import (  # noqa: E402
    CONF_ADDRESS,
    DOMAIN,
    HISTORY_SIZE,
    SERVICE_GET_SESSIONS,
    SESSION_PRUNE_TO,
    SESSION_RETENTION,
)
from custom_components.quip_ble.coordinator import QuipCoordinator  # noqa: E402
from custom_components.quip_ble.models import (  # noqa: E402
    QuipState,
    dated_run_count,
    session_history_attributes,
    session_record,
    sessions_between,
)
from custom_components.quip_ble.services import (  # noqa: E402
    GET_SESSIONS_SCHEMA,
    async_remove_services,
    async_setup_services,
)

from tests.common import (  # noqa: E402
    BRUSH_ADDRESS,
    BRUSH_UUID,
    OTHER_ADDRESS,
    OTHER_UUID,
    TS_RUN1,
    TS_RUN2,
)
from tests.test_models import run, sync, ts  # noqa: E402
from tests.test_platforms import setup  # noqa: E402

RECORD_KEYS = {
    "session_id",
    "started_at",
    "duration",
    "routine_length",
    "intensity",
    "qualifying",
    "pressure_or_idle_seconds",
    "zone_seconds",
}
# A run from before the brush clock was set (docs/02): kept, never listed.
TS_UNSET_CLOCK = 86_400
TS_OLDER = ts(2026, 11, 20, 8)
HISTORY_ENTITY = "sensor.quip_rev_smart_ee01_session_history"
# What toothbrush-card sends: Date.toISOString() text, an hour before the
# week's first midnight up to the next midnight.
CARD_CALL = {
    "entity_id": HISTORY_ENTITY,
    "start": "2026-12-02T04:00:00.000Z",
    "end": "2026-12-11T05:00:00.000Z",
}


def iso(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat()


def card_reading(response: dict) -> list[dict] | None:
    """toothbrush-card's sessionsFromService (week-history.js), in Python."""
    if not response or response.get("status") != "ok" or not isinstance(response.get("sessions"), list):
        return None
    out = []
    for s in response["sessions"]:
        started = datetime.fromisoformat(s["started_at"])
        if not s["duration"] > 0:
            continue
        seconds = s.get("pressure_seconds")
        out.append(
            {
                "started_at": started,
                "duration": s["duration"],
                "target": s["routine_length"] if s.get("routine_length", 0) > 0 else 120,
                # Unknown stays unknown on the card.
                "pressure_seconds": seconds if isinstance(seconds, (int, float)) else None,
            }
        )
    return out


def add_brush(hass: ha_stubs.FakeHass, entry_id: str, unique_id: str, address: str) -> QuipCoordinator:
    """A loaded entry with its coordinator, as async_setup_entry leaves it."""
    entry = ha_stubs.ConfigEntry(data={CONF_ADDRESS: address}, unique_id=unique_id, entry_id=entry_id)
    hass.config_entries.entries.append(entry)
    coordinator = QuipCoordinator(hass, entry, ha_stubs.Store(hass, 1, f"{DOMAIN}.{entry_id}"))
    entry.runtime_data = coordinator
    entry.state = "loaded"
    return coordinator


def three_runs(state: QuipState) -> None:
    sync(
        state,
        [
            run(1, TS_UNSET_CLOCK, 90),
            run(2, TS_OLDER, 118, (40, 30, 28, 20), 4),
            run(3, TS_RUN1, 59, (28, 14, 5, 5), 3),
            run(4, TS_RUN2, 121, (16, 29, 35, 20), 19),
        ],
    )


class TestSessionRecords(unittest.TestCase):
    def test_record_has_the_sonicare_names_and_no_pressure_seconds(self) -> None:
        state = QuipState()
        three_runs(state)
        record = session_record(state.runs[-1])
        self.assertEqual(
            record,
            {
                "session_id": 4,
                "started_at": iso(TS_RUN2),
                "duration": 121,
                "routine_length": 120,
                "intensity": 3,
                "qualifying": True,
                "pressure_or_idle_seconds": 19,
                "zone_seconds": [16, 29, 35, 20],
            },
        )
        # Over-pressure and idle are one figure on this brush: under the
        # card's name it would read as time brushed too hard.
        self.assertNotIn("pressure_seconds", record)

    def test_range_is_start_inclusive_end_exclusive_oldest_first(self) -> None:
        state = QuipState()
        three_runs(state)
        state.runs.reverse()  # order in the Store does not matter
        everything = sessions_between(state)
        self.assertEqual([s["session_id"] for s in everything], [2, 3, 4])
        at_run1 = datetime.fromtimestamp(TS_RUN1, UTC)
        at_run2 = datetime.fromtimestamp(TS_RUN2, UTC)
        self.assertEqual([s["session_id"] for s in sessions_between(state, at_run1)], [3, 4])
        self.assertEqual([s["session_id"] for s in sessions_between(state, None, at_run2)], [2, 3])
        self.assertEqual(sessions_between(state, at_run1, at_run1), [])
        # Any zone: compared as instants.
        self.assertEqual(
            [s["session_id"] for s in sessions_between(state, at_run2.astimezone(ZoneInfo("Asia/Tokyo")))],
            [4],
        )

    def test_limit_keeps_the_newest(self) -> None:
        state = QuipState()
        three_runs(state)
        self.assertEqual([s["session_id"] for s in sessions_between(state, limit=2)], [3, 4])
        self.assertEqual([s["session_id"] for s in sessions_between(state, limit=1)], [4])
        self.assertEqual(len(sessions_between(state, limit=50)), 3)
        self.assertEqual(sessions_between(state, limit=0), [])

    def test_unset_clock_runs_are_counted_apart(self) -> None:
        state = QuipState()
        three_runs(state)
        self.assertEqual(dated_run_count(state), 3)
        attrs = session_history_attributes(state)
        self.assertEqual(attrs["undated"], 1)
        self.assertEqual([s["session_id"] for s in attrs["sessions"]], [4, 3, 2])

    def test_empty_store(self) -> None:
        state = QuipState()
        self.assertEqual(sessions_between(state), [])
        self.assertEqual(session_history_attributes(state), {"sessions": [], "undated": 0})
        self.assertEqual(dated_run_count(state), 0)

    def test_count_moves_on_every_sync_at_the_cap(self) -> None:
        # The card reloads its week when the Session history state changes,
        # so a sync that adds a run must change it even at the cap.
        state = QuipState()
        index = 0
        base = ts(2026, 6, 1, 8)
        for size in [30] * 7 + [20, 30, 1, 1, 30, 1]:
            batch = []
            for _ in range(size):
                index += 1
                batch.append(run(index, base + index * 3600))
            before = dated_run_count(state)
            sync(state, batch)
            self.assertNotEqual(dated_run_count(state), before, index)
            self.assertLessEqual(len(state.runs), SESSION_RETENTION)
        self.assertGreaterEqual(len(state.runs), SESSION_PRUNE_TO)
        # The newest are the ones kept, and the attribute still lists 30.
        self.assertEqual(state.runs[-1]["run_index"], index)
        self.assertEqual(len(session_history_attributes(state)["sessions"]), HISTORY_SIZE)

    def test_store_round_trip_keeps_more_than_the_history_size(self) -> None:
        state = QuipState()
        sync(state, [run(i, ts(2026, 11, 1, 8) + i * 3600) for i in range(1, 61)])
        restored = QuipState.from_store(state.to_store())
        self.assertEqual(len(restored.runs), 60)
        self.assertEqual(len(sessions_between(restored)), 60)


class TestGetSessions(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        ha_stubs.DT.tz = ZoneInfo("America/New_York")
        self.hass = ha_stubs.FakeHass()
        self.brush = add_brush(self.hass, "entry1", BRUSH_UUID, BRUSH_ADDRESS)
        self.hass.entity_registry.add(HISTORY_ENTITY, DOMAIN, "entry1")
        self.hass.entity_registry.add("sensor.quip_rev_smart_ee01_battery", DOMAIN, "entry1")
        self.hass.entity_registry.add("sensor.kitchen_temperature", "esphome", "entry9")
        self.hass.device_registry.devices["device1"] = ha_stubs.DeviceEntry(
            id="device1", identifiers={(DOMAIN, BRUSH_UUID)}, config_entry_id="entry1"
        )
        async_setup_services(self.hass)

    async def call(self, data: dict) -> dict:
        return await self.hass.services.async_call(
            DOMAIN, SERVICE_GET_SESSIONS, data, blocking=True, return_response=True
        )

    async def test_registered_once_and_response_only(self) -> None:
        handler = self.hass.services.registered[(DOMAIN, SERVICE_GET_SESSIONS)]
        async_setup_services(self.hass)
        self.assertIs(self.hass.services.registered[(DOMAIN, SERVICE_GET_SESSIONS)], handler)
        self.assertEqual(handler[2], ha_stubs.SupportsResponse.ONLY)

    async def test_card_request_gets_the_week_in_its_shape(self) -> None:
        three_runs(self.brush.state)
        with mock.patch("custom_components.quip_ble.coordinator.establish_connection") as connect:
            response = await self.call(CARD_CALL)
        connect.assert_not_called()
        self.assertEqual(set(response), {"status", "entry_id", "sessions"})
        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["entry_id"], "entry1")
        # The run from 11/20 is before the window, the unset-clock one has no start.
        self.assertEqual([s["session_id"] for s in response["sessions"]], [3, 4])
        for record in response["sessions"]:
            self.assertEqual(set(record), RECORD_KEYS)
        read = card_reading(response)
        self.assertEqual(
            [(r["started_at"], r["duration"], r["target"]) for r in read],
            [(datetime.fromtimestamp(TS_RUN1, UTC), 59, 120), (datetime.fromtimestamp(TS_RUN2, UTC), 121, 120)],
        )
        self.assertEqual({r["pressure_seconds"] for r in read}, {None})

    async def test_empty_store_is_ok_and_empty(self) -> None:
        self.assertEqual(await self.call(CARD_CALL), {"status": "ok", "entry_id": "entry1", "sessions": []})
        self.assertEqual(card_reading(await self.call({})), [])

    async def test_limit(self) -> None:
        three_runs(self.brush.state)
        response = await self.call({"entity_id": HISTORY_ENTITY, "limit": 1})
        self.assertEqual([s["session_id"] for s in response["sessions"]], [4])
        response = await self.call({"entity_id": HISTORY_ENTITY, "limit": "2"})
        self.assertEqual([s["session_id"] for s in response["sessions"]], [3, 4])
        for bad in (0, -1, "many"):
            with self.assertRaises(voluptuous.Invalid):
                await self.call({"limit": bad})

    async def test_brush_named_by_entity_device_or_entry(self) -> None:
        three_runs(self.brush.state)
        for data in (
            {"entity_id": "sensor.quip_rev_smart_ee01_battery"},
            {"device_id": "device1"},
            {"entry_id": "entry1"},
            {},
        ):
            response = await self.call(data)
            self.assertEqual(response["status"], "ok", data)
            self.assertEqual(len(response["sessions"]), 3, data)
        with self.assertRaises(voluptuous.Invalid):
            await self.call({"entity_id": HISTORY_ENTITY, "entry_id": "entry1"})
        with self.assertRaises(voluptuous.Invalid):
            await self.call({"start": "not a time"})

    async def test_unknown_brush_is_no_device_never_another(self) -> None:
        three_runs(self.brush.state)
        no_device = {"status": "no_device", "sessions": []}
        for data in (
            {"entity_id": "sensor.not_registered"},
            {"entity_id": "sensor.kitchen_temperature"},
            {"device_id": "device9"},
            {"entry_id": "entry9"},
        ):
            self.assertEqual(await self.call(data), no_device, data)
        # Set up but not loaded.
        self.brush.entry.state = "not_loaded"
        self.assertEqual(await self.call({"entry_id": "entry1"}), no_device)
        self.assertEqual(await self.call({}), no_device)

    async def test_two_brushes_need_a_name(self) -> None:
        other = add_brush(self.hass, "entry2", OTHER_UUID, OTHER_ADDRESS)
        three_runs(self.brush.state)
        sync(other.state, [run(7, TS_RUN2 + 600)])
        self.assertEqual(await self.call({}), {"status": "ambiguous", "sessions": []})
        response = await self.call({"entry_id": "entry2"})
        self.assertEqual([s["session_id"] for s in response["sessions"]], [7])
        response = await self.call(CARD_CALL)
        self.assertEqual([s["session_id"] for s in response["sessions"]], [3, 4])

    async def test_naive_times_are_home_assistant_local(self) -> None:
        three_runs(self.brush.state)
        # 21:10 New York on 12/9 is after run 3 (21:09) and before run 4 (21:15).
        response = await self.call({"start": "2026-12-09T21:10:00"})
        self.assertEqual([s["session_id"] for s in response["sessions"]], [4])

    async def test_removed_with_the_last_loaded_entry(self) -> None:
        add_brush(self.hass, "entry2", OTHER_UUID, OTHER_ADDRESS)
        async_remove_services(self.hass, "entry2")
        self.assertTrue(self.hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS))
        self.hass.config_entries.entries[1].state = "not_loaded"
        async_remove_services(self.hass, "entry1")
        self.assertFalse(self.hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS))

    def test_schema_matches_the_card_request(self) -> None:
        data = GET_SESSIONS_SCHEMA(dict(CARD_CALL))
        self.assertEqual(data["entity_id"], HISTORY_ENTITY)
        self.assertEqual(data["start"], datetime(2026, 12, 2, 4, tzinfo=UTC))
        self.assertEqual(data["end"], datetime(2026, 12, 11, 5, tzinfo=UTC))


class TestSessionHistorySensor(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        ha_stubs.DT.tz = ZoneInfo("America/New_York")
        ha_stubs.DT.now = datetime(2026, 12, 10, 2, 30, tzinfo=UTC)

    def tearDown(self) -> None:
        ha_stubs.DT.now = None

    async def test_state_and_attributes(self) -> None:
        hass = ha_stubs.FakeHass()
        coordinator = add_brush(hass, "entry1", BRUSH_UUID, BRUSH_ADDRESS)
        entities = {e.entity_description.key: e for e in await setup(sensor, coordinator)}
        entity = entities["session_history"]
        d = entity.entity_description
        self.assertEqual(d.translation_key, "session_history")
        self.assertEqual(d.icon, "mdi:history")
        # toothbrush-card cannot see a disabled entity.
        self.assertTrue(d.entity_registry_enabled_default)
        self.assertIsNone(d.entity_category)
        self.assertEqual(entity.unique_id, f"{BRUSH_UUID}-session_history")
        self.assertIn("sessions", entity._unrecorded_attributes)
        self.assertIn("history", entity._unrecorded_attributes)
        # Unknown until the first sync, like the other counts.
        self.assertIsNone(entity.native_value)
        sync(coordinator.state, [])
        self.assertEqual(entity.native_value, 0)
        self.assertEqual(entity.extra_state_attributes, {"sessions": [], "undated": 0})
        three_runs(coordinator.state)
        coordinator.async_update_listeners()
        self.assertEqual(entity.native_value, 3)
        attrs = entity.extra_state_attributes
        self.assertEqual(attrs["undated"], 1)
        self.assertEqual([s["session_id"] for s in attrs["sessions"]], [4, 3, 2])
        self.assertEqual(attrs["sessions"][0]["started_at"], iso(TS_RUN2))
        for record in attrs["sessions"]:
            self.assertEqual(set(record), RECORD_KEYS)


if __name__ == "__main__":
    unittest.main()
