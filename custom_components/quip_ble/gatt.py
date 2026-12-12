"""Local GATT client for quip Rev Smart ('Carousel') toothbrushes. No cloud is used."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import dataclasses
from dataclasses import dataclass
import logging
import struct
import time

from bleak import BleakClient

_LOGGER = logging.getLogger(__name__)

from .const import MIN_VALID_TIMESTAMP
from .parser import (
    BRUSH_RUN_RECORD_SIZE,
    CMD_FETCH_RUNS,
    CMD_GET_BATTERY,
    CMD_GET_STATUS,
    CMD_GET_TIME,
    CMD_SET_TIME,
    QUIP_RX_CHAR_UUID,
    QUIP_TX_CHAR_UUID,
    QuipBrushRun,
    QuipStatusInfo,
    build_command,
    parse_brush_runs_payload,
    parse_status_payload,
    unwrap_response,
)

# The response length field is one byte (docs/02 section 3), so one reply can
# carry at most 255 data bytes: 5 runs of 49 bytes. Only a 2-run fetch has been
# captured on hardware, so 2 runs are asked for at a time.
RUNS_PER_BATCH = 2
# Most runs fetched in one connection after the first sync. Older runs beyond
# this stay on the brush and are fetched on the next wake.
SYNC_RUN_BUDGET = 30
# When the status reply shows a run newer than any known one but no new index,
# this many of the newest runs are fetched again and deduplicated.
RESCAN_RUNS = 4
# The brush clock is set only when it is further than this from the host.
CLOCK_TOLERANCE_SECONDS = 30


@dataclass(frozen=True)
class QuipSyncSnapshot:
    """Complete local sync snapshot pulled from a quip Rev Smart brush."""

    brush_time: int
    battery_percent: int
    status: QuipStatusInfo
    new_runs: list[QuipBrushRun]
    # Highest run index the brush has that this sync accounts for. The cursor
    # moves here, not to stored_run_count, so runs left for later are kept.
    fetched_through: int = 0
    # True when runs remain on the brush that this connection did not fetch.
    more_pending: bool = False
    # True when the run at the old cursor is not the one the caller knows,
    # so the brush memory was cleared and refilled.
    history_changed: bool = False


class QuipCarouselClient:
    """Async framed command/response session over `f4c30001` / `f4c30002`."""

    def __init__(
        self,
        client: BleakClient,
        trace_cb: Callable[[str, str, bytes], None] | None = None,
    ) -> None:
        self._client = client
        self._queues: dict[int, asyncio.Queue[bytes]] = {}
        self._trace_cb = trace_cb

    def _on_notify(self, _sender: object, data: bytearray) -> None:
        raw = bytes(data)
        _LOGGER.debug("GATT notify %s (%dB): %s", QUIP_RX_CHAR_UUID, len(raw), raw.hex())
        if self._trace_cb is not None:
            self._trace_cb("notify", QUIP_RX_CHAR_UUID, raw)
        if raw:
            q = self._queues.setdefault(raw[0], asyncio.Queue())
            q.put_nowait(raw)

    async def request(self, cmd: int, payload: bytes = b"", timeout: float = 5.0) -> bytes:
        q = self._queues.setdefault(cmd, asyncio.Queue())
        while not q.empty():
            q.get_nowait()
        frame = build_command(cmd, payload)
        _LOGGER.debug("GATT write %s (%dB): %s", QUIP_TX_CHAR_UUID, len(frame), frame.hex())
        if self._trace_cb is not None:
            self._trace_cb("write", QUIP_TX_CHAR_UUID, frame)
        await self._client.write_gatt_char(QUIP_TX_CHAR_UUID, frame, response=True)
        raw = await asyncio.wait_for(q.get(), timeout=timeout)
        resp_cmd, status, body = unwrap_response(raw)
        if resp_cmd != cmd or status != 0:
            raise RuntimeError(f"Brush command 0x{cmd:02X} returned status={status}")
        return body

    async def fetch_runs(self, start_idx: int, end_idx: int) -> list[QuipBrushRun]:
        """Fetch runs start_idx..end_idx (1-based, inclusive), checking every reply.

        A reply must hold exactly the runs asked for, in order. Anything else
        raises ValueError, so the caller fails the sync and keeps its cursor.
        """
        runs: list[QuipBrushRun] = []
        for batch_start in range(start_idx, end_idx + 1, RUNS_PER_BATCH):
            batch_end = min(batch_start + RUNS_PER_BATCH - 1, end_idx)
            req_payload = struct.pack(">HH", batch_start, batch_end)
            runs_body = await self.request(CMD_FETCH_RUNS, req_payload, timeout=8.0)
            batch = parse_brush_runs_payload(runs_body)
            expected = list(range(batch_start, batch_end + 1))
            if [r.run_index for r in batch] != expected:
                raise ValueError(
                    f"Fetch {batch_start}..{batch_end} returned {len(batch)} runs "
                    "that do not match the request"
                )
            runs.extend(batch)
        return runs

    async def fetch_runs_session(self, start_idx: int, end_idx: int) -> list[QuipBrushRun]:
        """fetch_runs with notifications started and stopped around it."""
        await self._client.start_notify(QUIP_RX_CHAR_UUID, self._on_notify)
        try:
            return await self.fetch_runs(start_idx, end_idx)
        finally:
            try:
                await asyncio.wait_for(self._client.stop_notify(QUIP_RX_CHAR_UUID), timeout=2.0)
            except Exception:
                pass

    async def sync(
        self,
        last_synced_run: int = 0,
        sync_clock: bool = True,
        max_runs: int | None = None,
        budget: int | None = None,
        known_at_cursor: int | None = None,
    ) -> QuipSyncSnapshot:
        """Perform a local sync (clock, telemetry, battery, and new stored BrushRuns).

        With max_runs set, only the newest max_runs runs after the cursor are
        fetched, and the older ones are skipped for good (first sync). With
        budget set, at most budget runs are fetched oldest first, and the rest
        are left for the next connection (more_pending).

        With known_at_cursor (the start time of the known run at index
        last_synced_run), that run is fetched again in the first batch. If its
        start time differs, history_changed is set and no new run is returned.
        """
        await self._client.start_notify(QUIP_RX_CHAR_UUID, self._on_notify)
        try:
            time_body = await self.request(CMD_GET_TIME)
            brush_ts = struct.unpack(">I", time_body[:4])[0]
            now = int(time.time())
            if (
                sync_clock
                and now >= MIN_VALID_TIMESTAMP
                and abs(brush_ts - now) > CLOCK_TOLERANCE_SECONDS
            ):
                await self.request(CMD_SET_TIME, struct.pack(">I", now))

            status_info = parse_status_payload(await self.request(CMD_GET_STATUS))
            batt_body = await self.request(CMD_GET_BATTERY)
            battery_pct = batt_body[0]

            runs: list[QuipBrushRun] = []
            end_idx = status_info.stored_run_count
            fetched_through = max(last_synced_run, 0) if end_idx >= last_synced_run else end_idx
            more_pending = False
            history_changed = False
            if end_idx > last_synced_run:
                start_idx = last_synced_run + 1
                if max_runs is not None and end_idx - start_idx + 1 > max_runs:
                    start_idx = end_idx - max_runs + 1
                stop_idx = end_idx
                if budget is not None and stop_idx - start_idx + 1 > budget:
                    stop_idx = start_idx + budget - 1
                    more_pending = True
                overlap = known_at_cursor is not None and last_synced_run >= 1 and max_runs is None
                runs = await self.fetch_runs(start_idx - 1 if overlap else start_idx, stop_idx)
                if overlap:
                    known = runs.pop(0)
                    if known.start_timestamp != known_at_cursor:
                        history_changed = True
                        runs = []
                fetched_through = stop_idx

            return QuipSyncSnapshot(
                brush_time=brush_ts,
                battery_percent=battery_pct,
                status=status_info,
                new_runs=runs,
                fetched_through=fetched_through,
                more_pending=more_pending,
                history_changed=history_changed,
            )
        finally:
            # Bounded, so a stalled link cannot hold the session open after a
            # timeout has already cancelled it.
            try:
                await asyncio.wait_for(self._client.stop_notify(QUIP_RX_CHAR_UUID), timeout=2.0)
            except Exception:
                pass


async def fetch_snapshot(
    client: BleakClient,
    cursor: int,
    max_runs: int,
    *,
    initial: bool = False,
    known_at_cursor: int | None = None,
    newest_known_ts: int | None = None,
    budget: int = SYNC_RUN_BUDGET,
) -> QuipSyncSnapshot:
    """Run one sync on an open connection and return the snapshot.

    The first sync (initial) reads only the newest max_runs runs. Later syncs
    read oldest first from cursor + 1, at most budget runs per connection.

    The memory was cleared and the cursor no longer means anything when the
    brush reports fewer stored runs than the cursor, or when the run at the
    cursor is not the known one (cleared, then refilled past the old cursor).
    Then the newest max_runs runs are read again from index 1 in the same
    connection, and the caller's dedupe drops runs it already has.

    When no new index is due but the status reply's last-run time is newer
    than any known run (a full memory that stopped counting), the newest
    RESCAN_RUNS runs are read again and deduplicated.
    """
    carousel = QuipCarouselClient(client)
    if initial:
        return await carousel.sync(last_synced_run=0, sync_clock=True, max_runs=max_runs)
    snapshot = await carousel.sync(
        last_synced_run=cursor, sync_clock=True, budget=budget, known_at_cursor=known_at_cursor
    )
    count = snapshot.status.stored_run_count
    if count < cursor or snapshot.history_changed:
        return await carousel.sync(last_synced_run=0, sync_clock=False, max_runs=max_runs)
    last_ts = snapshot.status.last_run_timestamp
    if (
        count == cursor
        and count > 0
        and newest_known_ts is not None
        and last_ts >= MIN_VALID_TIMESTAMP
        and last_ts > newest_known_ts
    ):
        start = max(1, count - RESCAN_RUNS + 1)
        runs = await carousel.fetch_runs_session(start, count)
        return dataclasses.replace(snapshot, new_runs=runs, fetched_through=count)
    return snapshot
