"""Synthetic fixtures and a fake brush. No real identifiers live here."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
import contextlib
import logging
import struct
from typing import Any

from custom_components.quip_ble.parser import (
    BRUSH_RUN_RECORD_SIZE,
    CMD_FETCH_RUNS,
    CMD_GET_BATTERY,
    CMD_GET_STATUS,
    CMD_GET_TIME,
    CMD_SET_TIME,
    QUIP_COMPANY_ID,
    QUIP_RX_CHAR_UUID,
    QUIP_TX_CHAR_UUID,
    crc16_ccitt_false,
)

MAC_A = bytes.fromhex("aabbccddee01")
MAC_B = bytes.fromhex("aabbccddee02")
BRUSH_ADDRESS = "AA:BB:CC:DD:EE:01"
OTHER_ADDRESS = "AA:BB:CC:DD:EE:02"
# payload[2:10] of the synthetic adverts below.
BRUSH_UUID = "BBCCDDEE01060102"
OTHER_UUID = "BBCCDDEE02060102"

# 2026-12-09 21:09 and 21:15 US Eastern (the docs/02 test vector times).
TS_RUN1 = 0x6B1A09CE
TS_RUN2 = 0x6B1A0B25


def advert_payload(activations: int = 3, battery: int = 47, mac: bytes = MAC_A) -> bytes:
    """18-byte 0x07F8 payload in the docs/02 layout."""
    return (
        b"\x00" + mac + bytes.fromhex("060102") + bytes.fromhex("020604")
        + activations.to_bytes(3, "big") + bytes([battery, 0])
    )


def mfg(activations: int = 3, battery: int = 47, mac: bytes = MAC_A) -> dict[int, bytes]:
    return {QUIP_COMPANY_ID: advert_payload(activations, battery, mac)}


def run_record(
    index: int,
    start: int,
    duration: int,
    zones: tuple[int, int, int, int] = (30, 30, 30, 30),
    pressure: int = 0,
    intensity: int = 3,
    battery: int = 48,
) -> bytes:
    """49-byte BrushRun in the docs/02 section 4 layout."""
    rec = bytearray(BRUSH_RUN_RECORD_SIZE)
    rec[0:2] = struct.pack(">H", index)
    rec[2:6] = bytes([2, 6, 4, 0])
    rec[6:10] = struct.pack(">I", start)
    rec[10:12] = struct.pack("<H", duration)
    rec[12:14] = struct.pack(">H", zones[0])
    rec[14] = zones[1]
    rec[17:19] = struct.pack(">H", zones[2])
    rec[19:21] = struct.pack(">H", zones[3])
    rec[25:27] = struct.pack(">H", pressure)
    rec[45] = intensity
    rec[46] = 1
    rec[47] = battery
    return bytes(rec)


def status_payload(count: int, last_ts: int = 0, intensity: int = 3) -> bytes:
    data = bytearray(31)
    data[0:4] = bytes([2, 6, 4, 0])
    data[4] = 1
    data[6] = intensity
    data[8:20] = struct.pack(">fff", 400.0, 400.0, 400.0)
    data[21:25] = struct.pack(">I", count)
    data[27:31] = struct.pack(">I", last_ts)
    return bytes(data)


def response_frame(cmd: int, data: bytes, status: int = 0) -> bytes:
    body = bytes([cmd, len(data) & 0xFF]) + struct.pack(">I", status) + data
    return body + struct.pack(">H", crc16_ccitt_false(body))


class FakeBrush:
    """Answers Carousel commands the way docs/02 describes."""

    def __init__(self, runs: list[bytes] | None = None, battery: int = 48, clock: int = TS_RUN2) -> None:
        self.runs = list(runs or [])
        self.battery = battery
        self.clock = clock
        self.intensity = 3
        self.fail_cmd: int | None = None
        self.stall_cmd: int | None = None
        self.corrupt_cmd: int | None = None
        self.empty_cmd: int | None = None
        self.count_override: int | None = None
        self.last_ts_override: int | None = None

    def answer(self, frame: bytes) -> bytes | None:
        cmd, length = frame[0], frame[1]
        payload = frame[2 : 2 + length]
        if cmd == self.stall_cmd:
            return None
        if cmd == self.fail_cmd:
            return response_frame(cmd, b"", status=1)
        if cmd == CMD_GET_TIME:
            data = struct.pack(">I", self.clock)
        elif cmd == CMD_SET_TIME:
            self.clock = struct.unpack(">I", payload)[0]
            data = b""
        elif cmd == CMD_GET_STATUS:
            count = len(self.runs) if self.count_override is None else self.count_override
            last_ts = self.last_ts_override
            if last_ts is None:
                last_ts = struct.unpack(">I", self.runs[-1][6:10])[0] if self.runs else 0
            data = status_payload(count, last_ts=last_ts, intensity=self.intensity)
        elif cmd == CMD_GET_BATTERY:
            data = bytes([self.battery])
        elif cmd == CMD_FETCH_RUNS:
            start, end = struct.unpack(">HH", payload)
            data = b"".join(self.runs[start - 1 : end])
        else:
            data = b""
        if cmd == self.empty_cmd:
            data = b""
        frame_out = response_frame(cmd, data)
        if cmd == self.corrupt_cmd:
            frame_out = frame_out[:-1] + bytes([frame_out[-1] ^ 0xFF])
        return frame_out


class FakeClient:
    """A BleakClient stand-in wired to a FakeBrush. Every call yields."""

    def __init__(self, brush: FakeBrush) -> None:
        self.brush = brush
        self.is_connected = True
        self.writes: list[bytes] = []
        self.notify_started = 0
        self.notify_stopped = 0
        self.disconnects = 0
        self._callback: Callable[[Any, bytearray], None] | None = None

    async def start_notify(self, uuid: str, cb: Callable) -> None:
        await asyncio.sleep(0)
        assert uuid == QUIP_RX_CHAR_UUID
        self._callback = cb
        self.notify_started += 1

    async def stop_notify(self, uuid: str) -> None:
        await asyncio.sleep(0)
        self.notify_stopped += 1

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        await asyncio.sleep(0)
        assert uuid == QUIP_TX_CHAR_UUID
        self.writes.append(bytes(data))
        reply = self.brush.answer(bytes(data))
        if reply is not None and self._callback is not None:
            asyncio.get_running_loop().call_soon(self._callback, None, bytearray(reply))

    async def disconnect(self) -> None:
        await asyncio.sleep(0)
        self.disconnects += 1
        self.is_connected = False


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextlib.contextmanager
def capture_integration_logs() -> Iterator[list[logging.LogRecord]]:
    """Collect every record the integration logs, down to DEBUG."""
    logger = logging.getLogger("custom_components.quip_ble")
    collector = _Collector()
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(collector)
    try:
        yield collector.records
    finally:
        logger.removeHandler(collector)
        logger.setLevel(old_level)
