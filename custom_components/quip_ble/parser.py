"""Passive BLE advertisement and Carousel packet decoder for quip Smart toothbrushes."""

from __future__ import annotations

import struct
from dataclasses import dataclass

QUIP_COMPANY_ID = 0x07F8
QUIP_SERVICE_UUID = "0000fd8d-0000-1000-8000-00805f9b34fb"
QUIP_TX_CHAR_UUID = "f4c30001-b48a-58a8-a24c-703da5359580"
QUIP_RX_CHAR_UUID = "f4c30002-b48a-58a8-a24c-703da5359580"

CMD_SET_TIME = 0x04
CMD_GET_TIME = 0x05
CMD_GET_BATTERY = 0x07
CMD_GET_STATUS = 0x29
CMD_FETCH_RUNS = 0x2B

BRUSH_RUN_RECORD_SIZE = 49


def crc16_ccitt_false(data: bytes) -> int:
    """Compute big-endian CRC-16/CCITT-FALSE (poly=0x1021, init=0xFFFF, xorout=0x0000)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def build_command(cmd: int, payload: bytes = b"") -> bytes:
    """Build a framed Carousel command (`cmd | len | payload | crc16_be`)."""
    header = bytes([cmd & 0xFF, len(payload) & 0xFF]) + payload
    return header + struct.pack(">H", crc16_ccitt_false(header))


def unwrap_response(frame: bytes) -> tuple[int, int, bytes]:
    """Validate CRC-16 and unwrap a Carousel response (`cmd | len | status_u32_be | data | crc16_be`)."""
    if len(frame) < 8:
        raise ValueError(f"Carousel response too short ({len(frame)} bytes).")
    body, expected_crc = frame[:-2], struct.unpack(">H", frame[-2:])[0]
    actual_crc = crc16_ccitt_false(body)
    if actual_crc != expected_crc:
        raise ValueError(f"CRC mismatch: got 0x{actual_crc:04X}, expected 0x{expected_crc:04X}.")
    cmd = body[0]
    data_len = body[1]
    status = struct.unpack(">I", body[2:6])[0]
    data = body[6:]
    if len(data) != data_len:
        raise ValueError(f"Payload length mismatch: header={data_len}, actual={len(data)}.")
    return cmd, status, data


@dataclass(frozen=True)
class QuipAdvertisement:
    """Decoded passive 0x07F8 manufacturer broadcast from a quip Rev Smart brush."""

    brush_uuid: str
    mac_prefix_hex: str
    firmware_version: str
    lifetime_motor_activations: int
    battery_percent: int
    flags: int
    is_charging: bool = False


@dataclass(frozen=True)
class QuipStatusInfo:
    """Decoded `CMD_GET_STATUS` (`0x29`, 31-byte payload) response."""

    firmware_version: str
    intensity: int
    sections_enabled: bool
    calibration_floats: tuple[float, float, float]
    stored_run_count: int
    last_run_timestamp: int


@dataclass(frozen=True)
class QuipBrushRun:
    """Decoded 49-byte `BrushRun` record from `CMD_FETCH_RUNS` (`0x2B`)."""

    run_index: int
    firmware_version: str
    start_timestamp: int
    duration_seconds: int
    zone_bucket_seconds: tuple[int, int, int, int]
    overpressure_or_idle_seconds: int
    intensity: int
    battery_percent: int
    is_qualifying: bool
    extra_roll_seconds: int = 0
    orientation_buckets: tuple[int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0)
    stop_reason: int = 0


def decode_advertisement(company_id: int, payload: bytes) -> QuipAdvertisement | None:
    """Decode an 18-byte quip NYC Inc. (`0x07F8`) manufacturer payload."""
    if company_id != QUIP_COMPANY_ID or len(payload) < 18:
        return None
    # Verified layout: 00 | <6B mac> | <3B hw> | <3B fw> | <3B u24_be activations> | <1B charge|batt%> | <1B flags>
    mac_hex = payload[1:7].hex().upper()
    brush_uuid = payload[2:10].hex().upper()
    fw = f"{payload[10]}.{payload[11]}.{payload[12]}"
    activations = int.from_bytes(payload[13:16], "big")
    raw_batt = payload[16]
    is_charging = bool(raw_batt & 0x80)
    battery = raw_batt & 0x7F
    flags = payload[17]
    return QuipAdvertisement(
        brush_uuid=brush_uuid,
        mac_prefix_hex=mac_hex,
        firmware_version=fw,
        lifetime_motor_activations=activations,
        battery_percent=battery,
        flags=flags,
        is_charging=is_charging,
    )


def parse_status_payload(data: bytes) -> QuipStatusInfo:
    """Decode the 31-byte `CMD_GET_STATUS` (`0x29`) payload."""
    if len(data) < 31:
        raise ValueError(f"Expected 31-byte status payload, got {len(data)}.")
    fw = f"{data[0]}.{data[1]}.{data[2]}.{data[3]}"
    sections_enabled = bool(data[4])
    intensity = data[6]
    f0, f1, f2 = struct.unpack(">fff", data[8:20])
    stored_runs = struct.unpack(">I", data[21:25])[0]
    last_ts = struct.unpack(">I", data[27:31])[0]
    return QuipStatusInfo(
        firmware_version=fw,
        intensity=intensity,
        sections_enabled=sections_enabled,
        calibration_floats=(round(f0, 2), round(f1, 2), round(f2, 2)),
        stored_run_count=stored_runs,
        last_run_timestamp=last_ts,
    )


def parse_brush_runs_payload(data: bytes) -> list[QuipBrushRun]:
    """Decode concatenated 49-byte `BrushRun` structs from `CMD_FETCH_RUNS` (`0x2B`)."""
    if len(data) % BRUSH_RUN_RECORD_SIZE != 0:
        raise ValueError(f"BrushRuns payload ({len(data)} B) is not a multiple of {BRUSH_RUN_RECORD_SIZE}.")
    runs: list[QuipBrushRun] = []
    for off in range(0, len(data), BRUSH_RUN_RECORD_SIZE):
        rec = data[off : off + BRUSH_RUN_RECORD_SIZE]
        run_idx = struct.unpack(">H", rec[0:2])[0]
        fw = f"{rec[2]}.{rec[3]}.{rec[4]}.{rec[5]}"
        start_ts = struct.unpack(">I", rec[6:10])[0]
        duration_s = struct.unpack("<H", rec[10:12])[0]
        # 6 accelerometer orientation buckets (offsets 13, 14, 18, 20, 24, 26) sum to ~100% of duration_s.
        z1 = struct.unpack(">H", rec[12:14])[0]
        z2 = rec[14]
        z3 = struct.unpack(">H", rec[17:19])[0]
        z4 = struct.unpack(">H", rec[19:21])[0]
        z5_roll = struct.unpack("<H", rec[24:26])[0] if rec[25] == 0 else rec[24]
        extra_s = struct.unpack(">H", rec[25:27])[0]
        intensity = rec[45]
        battery = rec[47]
        stop_reason = rec[48]
        runs.append(
            QuipBrushRun(
                run_index=run_idx,
                firmware_version=fw,
                start_timestamp=start_ts,
                duration_seconds=duration_s,
                zone_bucket_seconds=(z1, z2, z3, z4),
                overpressure_or_idle_seconds=extra_s,
                intensity=intensity,
                battery_percent=battery,
                is_qualifying=duration_s >= 115,
                extra_roll_seconds=z5_roll,
                orientation_buckets=(z1, z2, z3, z4, z5_roll, extra_s),
                stop_reason=stop_reason,
            )
        )
    return runs
