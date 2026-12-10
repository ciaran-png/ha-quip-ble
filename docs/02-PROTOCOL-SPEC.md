# 02: BLE advertisement and GATT protocol (`quip Rev Smart` / `Carousel`)

Byte offsets, GATT UUIDs and CRC-16 framing observed on one brush, for Home Assistant interoperability. No vendor binaries or source are in this repo.

---

## 1. Discovery (`quip Rev Smart`, `Model D`, `FCC ID: 2AT6D-D`)

- BLE stack and scan-response local name: `"nimble"` (Espressif ESP32 NimBLE stack, `MTU = 515`)
- Advertised 16-bit service UUID: `0000fd8d-0000-1000-8000-00805f9b34fb` (`0xFD8D`, quip NYC Inc.)
- Bluetooth SIG company ID: `0x07F8` (`2040` decimal, quip NYC Inc.)
- Wake window: advertises about every 3 s for about 30 s after the brush is turned on and off (or after the power button is held 3 s until the white LED pulses), then stops advertising.
- Authentication: the brush accepted connections and the commands below with no pairing, bonding or password. Only a direct connection from one host was captured.

---

## 2. Passive `0x07F8` Manufacturer Payload (`18` Bytes)

Example frame with a placeholder MAC: `00 | aa bb cc dd ee ff | 06 01 02 | 02 06 04 | 00 00 03 | 2f | 00`

| Byte(s) | Field | Description |
|---|---|---|
| `0` | `header` | `0x00` |
| `1..6` | `mac` | 6-byte hardware MAC; `payload[2:10]` (`8` bytes) forms the `16`-hex-char `brush_uuid` |
| `7..9` | `hw_model` | `06 01 02` (`Rev Smart` / `Carousel` hardware tuple) |
| `10..12` | `firmware` | Firmware major.minor.patch (`02 06 04` = `2.6.4`) |
| `13..15` | `activations` | `uint24_be` lifetime motor activation counter. It rose after each captured run, and once without a stored run |
| `16` | `battery_pct` | Battery percent (`0..100`). It moved by up to 3 points within one wake in the capture |
| `17` | `flags` | Status byte. Observed `0x00`, and `0x01` in two windows of about a minute each that were near probe connections, not near runs. Meaning not verified; it may mark pairing mode |

---

## 3. Active GATT Framed Protocol (`Carousel`)

### GATT Service `0000fd8d-0000-1000-8000-00805f9b34fb`
- Command TX (host to brush): `f4c30001-b48a-58a8-a24c-703da5359580` (`write`, `write-without-response`)
- Response RX (brush to host): `f4c30002-b48a-58a8-a24c-703da5359580` (`notify`)

### Wire Framing & Checksum
- Checksum: CRC-16/CCITT-FALSE (`poly = 0x1021`, `init = 0xFFFF`, `refin = false`, `refout = false`, `xorout = 0x0000`), big-endian (`uint16_be`).
- Request (`f4c30001`): `cmd (1B) | payload_len (1B) | payload (N B) | crc16_be (2B)`
- Response (`f4c30002`): `cmd (1B) | data_len (1B) | status_u32_be (4B, 0 = OK) | data (N B) | crc16_be (2B)`

### Verified Command Opcodes

| Opcode | Name | Request Example | Response `data` Layout |
|---|---|---|---|
| `0x05` (`5`) | Get RTC Time | `05 00 e2 fa` | `uint32_be` current brush Unix epoch |
| `0x04` (`4`) | Set RTC Time | `04 04 <u32_be_ts> <crc16>` | `0` bytes (`status = 0`) |
| `0x29` (`41`) | Get Status | `29 00 a1 71` | `31` bytes: `data[0..3]` FW (`2.6.4.0`), `data[4]` sections enabled (`1`), `data[6]` intensity (`1..4`), `data[8..19]` 3 x `float32_be` motor calibration values, `data[21..24]` `uint32_be` stored run count (2 with one run of 59 s and one of 121 s, so it counts every run), `data[27..30]` `uint32_be` start time of the newest run |
| `0x07` (`7`) | Get Battery % | `07 00 84 98` | `1` byte: `data[0]` = battery percent (`0..100`). The read is silent. A buzz was seen only when connecting during the 3 s pairing mode |
| `0x2B` (`43`) | Fetch Stored `BrushRun` Batch | `2b 04 <u16_be start> <u16_be end> <crc16>` *(e.g. `2b 04 00 01 00 02 66 ce`)* | `N x 49` bytes (1-based inclusive indices `start..end`). Only a 2-run request (`1..2`) was captured |

---

## 4. `49`-Byte `BrushRun` Record Layout (`CMD_FETCH_RUNS` `0x2B`)

Each stored run holds per-zone seconds and an over-pressure or idle time, as well as the total duration:

| Offset | Type | Field | Verified Values (Run #1 `0:59` vs Run #2 `2:00`) |
|---|---|---|---|
| `0..1` | `uint16_be` | `run_index` | `1`, `2` |
| `2..5` | `4 × uint8` | `firmware` | `2.6.4.0` |
| `6..9` | `uint32_be` | `start_timestamp` | Unix epoch (`9:09 PM`, `9:15 PM`) |
| `10..11` | `uint16_le` | `duration_seconds` | `59` (`0:59`), `121` (`2:00` qualifying) |
| `12..13` | `uint16_be` | `zone_bucket_1_s` | `28` s (Run #1), `16` s (Run #2) |
| `14` | `uint8` | `zone_bucket_2_s` | `14` s (Run #1), `29` s (Run #2) |
| `17..18` | `uint16_be` | `zone_bucket_3_s` | `5` s (Run #1), `35` s (Run #2) |
| `19..20` | `uint16_be` | `zone_bucket_4_s` | `5` s (Run #1), `20` s (Run #2) |
| `25..26` | `uint16_be` | `overpressure_or_idle_s` | `3` s (Run #1), `19` s (Run #2, hard bristle press / idle) |
| `45` | `uint8` | `intensity` | `3` |
| `46` | `uint8` | `quadrant_pulses` | `1` (enabled) |
| `47` | `uint8` | `battery_percent` | `48`% |
