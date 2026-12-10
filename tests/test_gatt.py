"""GATT session against a fake brush that answers per docs/02."""

from __future__ import annotations

import asyncio
import struct
import unittest
from unittest import mock

from custom_components.quip_ble import const, gatt
from custom_components.quip_ble.gatt import RUNS_PER_BATCH, QuipCarouselClient, fetch_snapshot
from custom_components.quip_ble.parser import (
    CMD_FETCH_RUNS,
    CMD_GET_BATTERY,
    CMD_GET_STATUS,
    CMD_GET_TIME,
    CMD_SET_TIME,
    unwrap_response,
)

from tests.common import TS_RUN1, TS_RUN2, FakeBrush, FakeClient, response_frame, run_record


def brush_with(n: int) -> FakeBrush:
    return FakeBrush([run_record(i, TS_RUN1 + i * 60, 121) for i in range(1, n + 1)])


def fetch_ranges(client: FakeClient) -> list[tuple[int, int]]:
    return [struct.unpack(">HH", w[2:6]) for w in client.writes if w[0] == CMD_FETCH_RUNS]


def ts(i: int) -> int:
    return TS_RUN1 + i * 60


def set_time_count(client: FakeClient) -> int:
    return sum(1 for w in client.writes if w[0] == CMD_SET_TIME)


class TestGatt(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # Host clock one hour after the fake brush clock, so SET_TIME is due.
        patcher = mock.patch.object(gatt.time, "time", lambda: TS_RUN2 + 3600)
        patcher.start()
        self.addCleanup(patcher.stop)
    async def test_sync_command_order_and_runs(self) -> None:
        brush = FakeBrush([run_record(1, TS_RUN1, 59, (28, 14, 5, 5), 3), run_record(2, TS_RUN2, 121, (16, 29, 35, 20), 19)])
        client = FakeClient(brush)
        snap = await QuipCarouselClient(client).sync(last_synced_run=0)
        self.assertEqual(
            [w[0] for w in client.writes],
            [CMD_GET_TIME, CMD_SET_TIME, CMD_GET_STATUS, CMD_GET_BATTERY, CMD_FETCH_RUNS],
        )
        self.assertEqual(snap.status.stored_run_count, 2)
        self.assertEqual([r.duration_seconds for r in snap.new_runs], [59, 121])
        self.assertEqual(snap.new_runs[1].zone_bucket_seconds, (16, 29, 35, 20))
        self.assertEqual(snap.battery_percent, 48)
        self.assertEqual((client.notify_started, client.notify_stopped), (1, 1))

    async def test_batches_fit_one_byte_length(self) -> None:
        # Only a 2-run fetch is verified on hardware (docs/02).
        self.assertEqual(RUNS_PER_BATCH, 2)
        self.assertLessEqual(RUNS_PER_BATCH * 49, 255)
        client = FakeClient(brush_with(12))
        snap = await QuipCarouselClient(client).sync(last_synced_run=0)
        self.assertEqual(fetch_ranges(client), [(i, i + 1) for i in range(1, 13, 2)])
        self.assertEqual([r.run_index for r in snap.new_runs], list(range(1, 13)))

    async def test_eight_run_reply_would_not_parse(self) -> None:
        # 8 runs overflow the one-byte length field, so batches stay small.
        data = b"".join(run_record(i, TS_RUN1, 121) for i in range(1, 9))
        with self.assertRaises(ValueError):
            unwrap_response(response_frame(CMD_FETCH_RUNS, data))

    async def test_cursor_and_max_runs(self) -> None:
        client = FakeClient(brush_with(50))
        snap = await QuipCarouselClient(client).sync(last_synced_run=0, max_runs=30)
        self.assertEqual(snap.new_runs[0].run_index, 21)
        self.assertEqual(len(snap.new_runs), 30)
        client = FakeClient(brush_with(50))
        snap = await QuipCarouselClient(client).sync(last_synced_run=48, max_runs=30)
        self.assertEqual(fetch_ranges(client), [(49, 50)])
        client = FakeClient(brush_with(3))
        snap = await QuipCarouselClient(client).sync(last_synced_run=3)
        self.assertEqual(fetch_ranges(client), [])
        self.assertEqual(snap.new_runs, [])

    async def test_cleared_brush_refetches_from_one(self) -> None:
        client = FakeClient(brush_with(2))
        snap = await fetch_snapshot(client, cursor=40, max_runs=30)
        self.assertEqual([r.run_index for r in snap.new_runs], [1, 2])
        # The clock is set once, on the first pass only.
        self.assertEqual(sum(1 for w in client.writes if w[0] == CMD_SET_TIME), 1)

    async def test_error_status_raises_and_stops_notify(self) -> None:
        brush = brush_with(2)
        brush.fail_cmd = CMD_GET_STATUS
        client = FakeClient(brush)
        with self.assertRaises(RuntimeError):
            await QuipCarouselClient(client).sync()
        self.assertEqual(client.notify_stopped, 1)

    async def test_bad_crc_raises(self) -> None:
        brush = brush_with(2)
        brush.corrupt_cmd = CMD_FETCH_RUNS
        client = FakeClient(brush)
        with self.assertRaises(ValueError):
            await QuipCarouselClient(client).sync()
        self.assertEqual(client.notify_stopped, 1)

    async def test_silent_brush_times_out(self) -> None:
        brush = brush_with(1)
        brush.stall_cmd = CMD_GET_TIME
        client = FakeClient(brush)
        carousel = QuipCarouselClient(client)
        await client.start_notify("f4c30002-b48a-58a8-a24c-703da5359580", carousel._on_notify)
        with self.assertRaises(TimeoutError):
            await carousel.request(CMD_GET_TIME, timeout=0.05)


class TestSyncSafety(unittest.IsolatedAsyncioTestCase):
    """Cursor, budget, reply checks and clock rules (review findings)."""

    def setUp(self) -> None:
        patcher = mock.patch.object(gatt.time, "time", lambda: TS_RUN2 + 3600)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_no_new_run_sends_no_fetch(self) -> None:
        # cursor == count: no 0x2B write at all, and the clock is set once.
        for kwargs in ({}, {"known_at_cursor": ts(12), "newest_known_ts": ts(12)}):
            client = FakeClient(brush_with(12))
            snap = await fetch_snapshot(client, cursor=12, max_runs=30, **kwargs)
            self.assertEqual(fetch_ranges(client), [])
            self.assertEqual(set_time_count(client), 1)
            self.assertEqual(len(client.writes), 4)
            self.assertEqual((snap.new_runs, snap.fetched_through, snap.more_pending), ([], 12, False))

    async def test_clock_set_only_when_off_and_host_clock_valid(self) -> None:
        brush = brush_with(1)
        brush.clock = TS_RUN2 + 3600 - 10
        client = FakeClient(brush)
        await QuipCarouselClient(client).sync(last_synced_run=1)
        self.assertEqual(set_time_count(client), 0)
        with mock.patch.object(gatt.time, "time", lambda: const.MIN_VALID_TIMESTAMP - 1):
            client = FakeClient(brush_with(1))
            await QuipCarouselClient(client).sync(last_synced_run=1)
        self.assertEqual(set_time_count(client), 0)

    async def test_first_sync_keeps_newest_only(self) -> None:
        client = FakeClient(brush_with(52))
        snap = await fetch_snapshot(client, cursor=0, max_runs=30, initial=True)
        self.assertEqual([r.run_index for r in snap.new_runs], list(range(23, 53)))
        self.assertEqual((snap.fetched_through, snap.more_pending), (52, False))

    async def test_later_sync_catches_up_oldest_first_within_budget(self) -> None:
        brush = brush_with(52)
        client = FakeClient(brush)
        snap = await fetch_snapshot(client, cursor=10, max_runs=30, known_at_cursor=ts(10))
        self.assertEqual([r.run_index for r in snap.new_runs], list(range(11, 41)))
        self.assertEqual(fetch_ranges(client)[0], (10, 11))
        self.assertEqual((snap.fetched_through, snap.more_pending), (40, True))
        client = FakeClient(brush)
        snap = await fetch_snapshot(client, cursor=40, max_runs=30, known_at_cursor=ts(40))
        self.assertEqual([r.run_index for r in snap.new_runs], list(range(41, 53)))
        self.assertEqual((snap.fetched_through, snap.more_pending), (52, False))

    async def test_empty_or_wrong_reply_raises(self) -> None:
        brush = brush_with(4)
        brush.empty_cmd = CMD_FETCH_RUNS
        with self.assertRaises(ValueError):
            await fetch_snapshot(FakeClient(brush), cursor=2, max_runs=30)
        # A reply holding other run indices than asked for.
        brush = FakeBrush([run_record(i + 5, ts(i), 121) for i in range(1, 5)])
        with self.assertRaises(ValueError):
            await fetch_snapshot(FakeClient(brush), cursor=2, max_runs=30)
        # A short reply: one run for a two-run request.
        brush = brush_with(4)
        brush.runs[3] = b""
        brush.last_ts_override = ts(4)
        with self.assertRaises(ValueError):
            await fetch_snapshot(FakeClient(brush), cursor=2, max_runs=30)

    async def test_cleared_and_refilled_past_cursor_refetches(self) -> None:
        # Known: runs 1..3 from long ago. The brush now holds 5 new runs.
        brush = FakeBrush([run_record(i, TS_RUN2 + i * 60, 121) for i in range(1, 6)])
        client = FakeClient(brush)
        snap = await fetch_snapshot(client, cursor=3, max_runs=30, known_at_cursor=ts(3) - 86400)
        self.assertEqual([r.run_index for r in snap.new_runs], [1, 2, 3, 4, 5])
        self.assertEqual(snap.fetched_through, 5)

    async def test_full_memory_rescans_newest(self) -> None:
        brush = brush_with(10)
        brush.last_ts_override = ts(10) + 3600
        client = FakeClient(brush)
        snap = await fetch_snapshot(client, cursor=10, max_runs=30, newest_known_ts=ts(10))
        self.assertEqual(fetch_ranges(client), [(7, 8), (9, 10)])
        self.assertEqual([r.run_index for r in snap.new_runs], [7, 8, 9, 10])
        self.assertEqual(snap.fetched_through, 10)

    def test_session_cap_constant(self) -> None:
        self.assertLessEqual(const.SYNC_SESSION_TIMEOUT_SECONDS, 30)


if __name__ == "__main__":
    unittest.main()
