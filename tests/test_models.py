"""Pure logic: coverage, days, streak, sync merge, persistence, trigger rule."""

from __future__ import annotations

from datetime import UTC, date, datetime
import json
import unittest
from zoneinfo import ZoneInfo

from custom_components.quip_ble.const import (
    HISTORY_SIZE,
    KEY_LAST_SESSION,
    KEY_QUALIFYING_TODAY,
    KEY_SESSIONS_TODAY,
    KEY_STREAK,
    SESSION_PRUNE_TO,
)
from custom_components.quip_ble.models import (
    QuipState,
    brush_title,
    current_streak,
    decode_manufacturer_data,
    event_data,
    hw_model_hex,
    last_session_attributes,
    local_date,
    sensor_values,
    should_auto_sync,
    zone_coverage,
)
from custom_components.quip_ble.parser import QuipBrushRun

from tests.common import BRUSH_UUID, TS_RUN1, TS_RUN2, mfg

NY = ZoneInfo("America/New_York")


def run(index: int, start: int, duration: int = 121, zones=(30, 30, 30, 30), pressure: int = 0) -> QuipBrushRun:
    return QuipBrushRun(
        run_index=index,
        firmware_version="2.6.4.0",
        start_timestamp=start,
        duration_seconds=duration,
        zone_bucket_seconds=zones,
        overpressure_or_idle_seconds=pressure,
        intensity=3,
        battery_percent=48,
        is_qualifying=duration >= 115,
    )


def ts(year: int, month: int, day: int, hour: int, minute: int = 0, tz=NY) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp())


def sync(state: QuipState, runs: list[QuipBrushRun], count: int | None = None, activations: int | None = 5) -> list:
    return state.apply_sync(
        runs=runs,
        stored_run_count=count if count is not None else max((r.run_index for r in runs), default=state.cursor),
        battery_percent=48,
        intensity=3,
        firmware_version="2.6.4.0",
        activations=activations,
        synced_at=datetime(2026, 12, 9, 3, 0, tzinfo=UTC),
        tz=NY,
    )


class TestCoverage(unittest.TestCase):
    def test_zone_coverage_against_30_seconds(self) -> None:
        self.assertEqual(zone_coverage(0), 0)
        self.assertEqual(zone_coverage(15), 50)
        self.assertEqual(zone_coverage(29), 97)
        self.assertEqual(zone_coverage(30), 100)
        self.assertEqual(zone_coverage(35), 100)  # capped
        self.assertEqual(zone_coverage(-1), 0)

    def test_docs02_run2_coverage(self) -> None:
        state = QuipState()
        sync(state, [run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        self.assertEqual(state.last_run["zone_coverage"], [53, 97, 100, 67])


class TestDays(unittest.TestCase):
    def test_local_date_uses_time_zone(self) -> None:
        # 2026-12-09 03:30 UTC is still 2026-12-08 in New York.
        t = int(datetime(2026, 12, 9, 3, 30, tzinfo=UTC).timestamp())
        self.assertEqual(local_date(t, NY), date(2026, 12, 8))
        self.assertEqual(local_date(t, UTC), date(2026, 12, 9))

    def test_unset_clock_has_no_date(self) -> None:
        self.assertIsNone(local_date(0, NY))
        self.assertIsNone(local_date(1_000_000, NY))

    def test_runs_either_side_of_local_midnight(self) -> None:
        state = QuipState()
        sync(state, [run(1, ts(2026, 12, 8, 23, 58)), run(2, ts(2026, 12, 9, 0, 1))])
        self.assertEqual(state.day_counts(date(2026, 12, 8)), (1, 1))
        self.assertEqual(state.day_counts(date(2026, 12, 9)), (1, 1))

    def test_unset_clock_run_stays_out_of_day_maths(self) -> None:
        state = QuipState()
        new = sync(state, [run(1, 500)])
        self.assertEqual(len(new), 1)
        self.assertEqual(state.days, {})
        self.assertEqual(state.qualifying_total, 1)
        self.assertIsNone(sensor_values(state, today=date(2026, 12, 9), rssi=None)[KEY_LAST_SESSION])


class TestStreak(unittest.TestCase):
    def test_streak_rules(self) -> None:
        d = date(2026, 12, 9)
        days = {date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)}
        self.assertEqual(current_streak(days, d), 3)
        # Today not brushed yet: the streak through yesterday still counts.
        self.assertEqual(current_streak(days - {d}, d), 2)
        # Yesterday missed: no streak.
        self.assertEqual(current_streak({date(2026, 12, 7)}, d), 0)
        # A gap breaks it.
        self.assertEqual(current_streak({date(2026, 12, 5), date(2026, 12, 8), d}, d), 2)
        self.assertEqual(current_streak(set(), d), 0)

    def test_streak_longer_than_history(self) -> None:
        # 130 days, two qualifying runs a day: more runs than the Store keeps.
        state = QuipState()
        runs = []
        idx = 0
        for day in range(1, 131):
            for hour in (8, 21):
                idx += 1
                runs.append(run(idx, ts(2026, 10, 1, hour) + (day - 1) * 86400))
        sync(state, runs)
        self.assertEqual(len(state.runs), SESSION_PRUNE_TO)
        self.assertEqual(len(last_session_attributes(state)["history"]), HISTORY_SIZE)
        today = local_date(runs[-1].start_timestamp, NY)
        self.assertEqual(current_streak(state.qualifying_days(), today), 130)

    def test_non_qualifying_day_breaks_streak_but_counts_sessions(self) -> None:
        state = QuipState()
        sync(
            state,
            [
                run(1, ts(2026, 12, 7, 8)),
                run(2, ts(2026, 12, 8, 8), duration=59),
                run(3, ts(2026, 12, 8, 21), duration=100),
                run(4, ts(2026, 12, 9, 8)),
            ],
        )
        self.assertEqual(state.day_counts(date(2026, 12, 8)), (2, 0))
        values = sensor_values(state, today=date(2026, 12, 9), rssi=None)
        self.assertEqual(values[KEY_STREAK], 1)
        self.assertEqual(values[KEY_SESSIONS_TODAY], 1)
        self.assertEqual(values[KEY_QUALIFYING_TODAY], 1)

    def test_multiple_sessions_today(self) -> None:
        state = QuipState()
        sync(state, [run(1, ts(2026, 12, 9, 7)), run(2, ts(2026, 12, 9, 7, 5), 40), run(3, ts(2026, 12, 9, 22))])
        values = sensor_values(state, today=date(2026, 12, 9), rssi=-70)
        self.assertEqual(values[KEY_SESSIONS_TODAY], 3)
        self.assertEqual(values[KEY_QUALIFYING_TODAY], 2)
        # The next local day starts at zero.
        values = sensor_values(state, today=date(2026, 12, 10), rssi=-70)
        self.assertEqual(values[KEY_SESSIONS_TODAY], 0)
        self.assertEqual(values[KEY_STREAK], 1)


class TestSyncMerge(unittest.TestCase):
    def test_merge_dedupes_and_counts_once(self) -> None:
        state = QuipState()
        first = sync(state, [run(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        self.assertEqual([r["run_index"] for r in first], [1, 2])
        self.assertEqual(state.qualifying_total, 1)
        self.assertEqual(state.cursor, 2)
        again = sync(state, [run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)], count=2)
        self.assertEqual(again, [])
        self.assertEqual(state.qualifying_total, 1)
        self.assertEqual(len(state.runs), 2)

    def test_synced_activations_only_from_success(self) -> None:
        state = QuipState()
        state.activations = 9
        sync(state, [], count=0, activations=None)
        self.assertEqual(state.synced_activations, 9)
        sync(state, [], count=0, activations=12)
        self.assertEqual(state.synced_activations, 12)
        self.assertFalse(state.sync_pending)

    def test_store_round_trip_through_json(self) -> None:
        state = QuipState()
        state.sync_pending = True
        sync(state, [run(1, TS_RUN1, 59), run(2, TS_RUN2)])
        state.sync_pending = True
        restored = QuipState.from_store(json.loads(json.dumps(state.to_store())))
        self.assertEqual(restored, state)
        self.assertEqual(QuipState.from_store(None), QuipState())
        # Unknown keys from a newer version are ignored.
        self.assertEqual(QuipState.from_store({"cursor": 4, "future": 1}).cursor, 4)

    def test_values_and_attributes_for_card(self) -> None:
        state = QuipState()
        sync(state, [run(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        values = sensor_values(state, today=date(2026, 12, 8), rssi=-61)
        self.assertEqual(values[KEY_LAST_SESSION], datetime.fromtimestamp(TS_RUN2, UTC))
        self.assertEqual(values["last_session_duration"], 121)
        self.assertEqual(values["zone_3_duration"], 35)
        self.assertEqual(values["zone_3_coverage"], 100)
        self.assertEqual(values["pressure_or_idle_duration"], 19)
        self.assertEqual(values["stored_sessions"], 2)
        self.assertEqual(values["qualifying_sessions_total"], 1)
        self.assertTrue(values["last_session_qualifying"])
        self.assertEqual(values["signal_strength"], -61)
        attrs = last_session_attributes(state)
        self.assertEqual(attrs["duration_seconds"], 121)
        self.assertEqual(attrs["target_duration_seconds"], 120)
        self.assertEqual(attrs["session_id"], 2)
        self.assertEqual(attrs["source"], "retained_session")
        self.assertEqual([h["run_index"] for h in attrs["history"]], [2, 1])  # newest first

    def test_event_data_has_every_field(self) -> None:
        state = QuipState()
        new = sync(state, [run(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        data = event_data(new[0], initial_sync=True)
        for key in (
            "run_index", "start", "start_timestamp", "local_date", "duration_seconds",
            "pressure_or_idle_seconds", "intensity", "battery_percent", "qualifying",
            "firmware_version", "initial_sync", "zone_1_seconds", "zone_4_coverage",
        ):
            self.assertIn(key, data)
        self.assertEqual(data["zone_2_seconds"], 29)
        self.assertEqual(data["local_date"], "2026-12-09")
        json.dumps(data)

    def test_empty_state_values(self) -> None:
        values = sensor_values(QuipState(), today=date(2026, 12, 9), rssi=None)
        self.assertIsNone(values[KEY_STREAK])
        self.assertIsNone(values[KEY_SESSIONS_TODAY])
        self.assertIsNone(values["last_session_duration"])
        self.assertNotIn("duration_seconds", last_session_attributes(QuipState()))


class TestAdvert(unittest.TestCase):
    def test_decode_and_title(self) -> None:
        data = mfg(activations=7, battery=45)
        adv = decode_manufacturer_data(data)
        assert adv is not None
        self.assertEqual(adv.brush_uuid, BRUSH_UUID)
        self.assertEqual(hw_model_hex(data), "060102")
        self.assertEqual(brush_title(adv, "060102"), "quip Rev Smart EE01")
        self.assertEqual(brush_title(adv, "999999"), "quip Smart EE01")
        self.assertIsNone(decode_manufacturer_data({0x004C: b"\x02\x15"}))
        self.assertIsNone(decode_manufacturer_data({0x07F8: b"\x00\x01"}))

    def test_advert_updates_passive_values(self) -> None:
        state = QuipState()
        adv = decode_manufacturer_data(mfg(activations=7, battery=45))
        state.apply_advertisement(adv, "060102")
        self.assertEqual((state.battery_percent, state.activations, state.firmware_version), (45, 7, "2.6.4"))

    def test_advert_battery_ignores_one_point_jitter(self) -> None:
        state = QuipState(battery_percent=47)
        for value, expected in ((48, 47), (46, 47), (47, 47), (45, 45), (44, 45), (49, 49)):
            state.apply_advertisement(decode_manufacturer_data(mfg(battery=value)), "060102")
            self.assertEqual(state.battery_percent, expected, value)


class TestTrigger(unittest.TestCase):
    BASE = dict(
        auto_sync=True,
        sync_pending=False,
        has_synced=True,
        activations=5,
        synced_activations=4,
        now=1000.0,
        last_attempt=None,
        min_interval=60.0,
        pending_spacing=15.0,
        advert_age=1.0,
        awake_max_age=12.0,
        busy=False,
    )

    def check(self, **changes) -> bool:
        return should_auto_sync(**{**self.BASE, **changes})

    def test_counter_increase_triggers(self) -> None:
        self.assertTrue(self.check())
        self.assertFalse(self.check(activations=4))

    def test_counter_reset_triggers(self) -> None:
        self.assertTrue(self.check(activations=1))

    def test_first_setup_triggers(self) -> None:
        self.assertTrue(self.check(has_synced=False, synced_activations=None, activations=4))

    def test_stale_or_replayed_advert_never_triggers(self) -> None:
        self.assertFalse(self.check(advert_age=13.0))
        self.assertFalse(self.check(advert_age=600.0, has_synced=False, sync_pending=True))

    def test_busy_blocks(self) -> None:
        self.assertFalse(self.check(busy=True))
        self.assertFalse(self.check(busy=True, sync_pending=True))

    def test_min_interval_between_attempts(self) -> None:
        self.assertFalse(self.check(last_attempt=950.0))
        self.assertTrue(self.check(last_attempt=940.0))

    def test_auto_sync_off(self) -> None:
        self.assertFalse(self.check(auto_sync=False))
        self.assertFalse(self.check(auto_sync=False, has_synced=False))

    def test_pending_request_runs_even_with_auto_sync_off(self) -> None:
        self.assertTrue(self.check(auto_sync=False, sync_pending=True, activations=4))
        self.assertFalse(self.check(sync_pending=True, last_attempt=990.0))
        self.assertTrue(self.check(sync_pending=True, last_attempt=984.0))


if __name__ == "__main__":
    unittest.main()
