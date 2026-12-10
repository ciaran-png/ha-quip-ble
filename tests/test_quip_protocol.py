"""Unit tests for quip Rev Smart ('Carousel') BLE advertisement & GATT protocol."""

from __future__ import annotations

import struct
import unittest

from custom_components.quip_ble.parser import (
    BRUSH_RUN_RECORD_SIZE,
    CMD_FETCH_RUNS,
    CMD_GET_BATTERY,
    CMD_GET_STATUS,
    CMD_GET_TIME,
    CMD_SET_TIME,
    QUIP_COMPANY_ID,
    build_command,
    crc16_ccitt_false,
    decode_advertisement,
    parse_brush_runs_payload,
    parse_status_payload,
    unwrap_response,
)


class TestQuipProtocol(unittest.TestCase):
    def test_crc16_and_command_framing_exact_vectors(self) -> None:
        self.assertEqual(build_command(CMD_GET_TIME), bytes.fromhex("0500e2fa"))
        self.assertEqual(build_command(CMD_GET_STATUS), bytes.fromhex("2900a171"))
        self.assertEqual(build_command(CMD_GET_BATTERY), bytes.fromhex("07008498"))
        self.assertEqual(
            build_command(CMD_SET_TIME, bytes.fromhex("6b19fecd")),
            bytes.fromhex("04046b19fecd23a7"),
        )
        self.assertEqual(
            build_command(CMD_FETCH_RUNS, struct.pack(">HH", 1, 2)),
            bytes.fromhex("2b040001000266ce"),
        )

    def test_passive_advertisement_decoder(self) -> None:
        # Synthetic 18-byte 0x07F8 payload: 00 | aa bb cc dd ee ff | 06 01 02 | 02 06 04 | 00 00 03 | 2f | 00
        raw = bytes.fromhex("00aabbccddeeff0601020206040000032f00")
        adv = decode_advertisement(QUIP_COMPANY_ID, raw)
        assert adv is not None
        self.assertEqual(adv.brush_uuid, "BBCCDDEEFF060102")
        self.assertEqual(adv.firmware_version, "2.6.4")
        self.assertEqual(adv.lifetime_motor_activations, 3)
        self.assertEqual(adv.battery_percent, 47)
        self.assertFalse(adv.is_charging)

        # Charging flag bit 7 (0xA9 = 0x80 | 41%)
        raw_chg = bytes.fromhex("00aabbccddeeff060102020604000007a900")
        adv_chg = decode_advertisement(QUIP_COMPANY_ID, raw_chg)
        assert adv_chg is not None
        self.assertEqual(adv_chg.battery_percent, 41)
        self.assertTrue(adv_chg.is_charging)

    def test_unwrap_and_status_decoder(self) -> None:
        # Verified 39-byte response frame for CMD_GET_STATUS (0x29) with 2 stored runs
        raw = bytes([
            41, 31, 0, 0, 0, 0,
            2, 6, 4, 0, 1, 1, 3, 1,
            67, 244, 128, 0, 67, 206, 0, 0, 67, 176, 0, 0,
            1, 0, 0, 0, 2, 0, 0,
            107, 26, 11, 37,
            94, 205,
        ])
        cmd, status, body = unwrap_response(raw)
        self.assertEqual(cmd, CMD_GET_STATUS)
        self.assertEqual(status, 0)
        info = parse_status_payload(body)
        self.assertEqual(info.firmware_version, "2.6.4.0")
        self.assertEqual(info.intensity, 3)
        self.assertTrue(info.sections_enabled)
        self.assertEqual(info.calibration_floats, (489.0, 412.0, 352.0))
        self.assertEqual(info.stored_run_count, 2)
        self.assertEqual(info.last_run_timestamp, 0x6B1A0B25)

    def test_brush_run_struct_decoder(self) -> None:
        rec1 = bytes([
            0, 1, 2, 6, 4, 0, 107, 26, 9, 206, 59, 0,
            0, 28, 14, 0, 0, 0, 5, 0, 5, 0, 0, 0, 2, 0, 3,
            0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
            3, 1, 48, 1,
        ])
        self.assertEqual(len(rec1), BRUSH_RUN_RECORD_SIZE)
        runs = parse_brush_runs_payload(rec1)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].run_index, 1)
        self.assertEqual(runs[0].firmware_version, "2.6.4.0")
        self.assertEqual(runs[0].duration_seconds, 59)
        self.assertEqual(runs[0].zone_bucket_seconds, (28, 14, 5, 5))
        self.assertEqual(runs[0].overpressure_or_idle_seconds, 3)
        self.assertEqual(runs[0].intensity, 3)
        self.assertEqual(runs[0].battery_percent, 48)
        self.assertFalse(runs[0].is_qualifying)
        # Verify CRC helper roundtrip
        self.assertEqual(crc16_ccitt_false(b"\x07\x00"), 0x8498)


if __name__ == "__main__":
    unittest.main()
