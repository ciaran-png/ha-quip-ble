# 02: BLE advertisement and GATT protocol (`quip Rev Smart` / `Carousel`)

Byte offsets, GATT UUIDs and CRC-16 framing, for Home Assistant interoperability. Sections 1 to 4 were observed on one Rev Smart brush, section 5 on two older quip Smart brushes. No vendor binaries or source are in this repo.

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
| `16` | `charge_and_battery` | Bit 7 (`0x80`) = `is_charging` on the magnetic USB charger (e.g. `0xA9 = 0x80 \| 41%`); bits `0..6` (`& 0x7F`) = integer battery percent (`0..100`) |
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

Across 6 captured hardware runs (`30 s` to `121 s`), offsets `13, 14, 18, 20, 24, 26` hold **6 3-axis accelerometer orientation buckets** (bristle roll around the horizontal handle plus handle pitch/vertical orientation) whose sum matches `duration_seconds` within `0..3 s` on every run. Because the brush uses a 3-axis accelerometer (`±X, ±Y, ±Z`) with no magnetometer, these buckets reflect **bristle roll/pitch angles relative to gravity** rather than left-vs-right jaw position:

| Offset | Type | Field | Verified Values Across 6 Hardware Runs |
|---|---|---|---|
| `0..1` | `uint16_be` | `run_index` | `1..6` |
| `2..5` | `4 × uint8` | `firmware` | `2.6.4.0` |
| `6..9` | `uint32_be` | `start_timestamp` | Unix epoch |
| `10..11` | `uint16_le` | `duration_seconds` | `30`..`121` (`>= 115 s` qualifying) |
| `12..13` | `uint16_be` | `zone_bucket_1_s` | Horizontal roll sector A (`11..32 s`) |
| `14` | `uint8` | `zone_bucket_2_s` | Horizontal roll sector B (`0..29 s`) |
| `17..18` | `uint16_be` | `zone_bucket_3_s` | Pitch / front-incisor orientation A (`0..41 s`) |
| `19..20` | `uint16_be` | `zone_bucket_4_s` | Horizontal roll sector C (`0..55 s`) |
| `24..25` | `uint16_le` | `extra_roll_s` | Horizontal roll sector D (`34 s` on Run #3; `2 s` on Run #1) |
| `25..26` | `uint16_be` | `overpressure_or_idle_s` | Vertical / off-axis / over-pressure seconds (`0..52 s`) |
| `45` | `uint8` | `intensity` | `3` |
| `46` | `uint8` | `quadrant_pulses` | `1` (enabled) |
| `47` | `uint8` | `battery_percent` | `40`..`48`% |
| `48` | `uint8` | `stop_reason` | `0` = 2:00 auto-shutoff; `1`/`2` = manual button stop |

---

## 5. Passive Payload of the Older quip Smart Brush (`18` Bytes)

The older quip Smart brush (Nordic nRF52, firmware 1.x; quip calls this hardware "astor") advertises under the same company ID (`0x07F8`) with the same length and a different layout. Observed on two brushes.

Layout: `00 00 | brush_uuid (8) | constant (6) | total_runs (2)`

| Byte(s) | Field | Description |
|---|---|---|
| `0..1` | `header` | `00 00` |
| `2..9` | `brush_uuid` | 8-byte brush ID, the same offsets as section 2 |
| `10..15` | | Constant for a brush. Different on the two brushes observed, so not a model marker. Meaning not verified |
| `16..17` | `total_runs` | `uint16_be` lifetime session count. It rose by one with each session |

There is no battery level or firmware version. Read with the section 2 layout, byte `16` looks like a battery percent: a count of 330 shows as 1%.

The two layouts are told apart by the `00 00` header and by bytes `7..9`, which hold a known hardware tuple only on the Rev Smart. `06 01 02` is the only tuple known. A brush with the section 2 layout, another tuple and an address starting `00` would fit this layout too. No such brush is known, but the advert alone can't rule it out, so the integration removes entities only after two adverts in a row where:

- bytes `10..15` are the same. In section 2 they hold the firmware and the activation counter, which rises with each run.
- the count is exactly one higher. In section 2 a battery step moves these two bytes by 256.
- the last byte is not `00` or `01`, the only flags seen in section 2. A flag going from `00` to `01` would look like one more session.

Until then the entities stay, and the first advert heard decides which layout is used:

- If its count doesn't end in `00` or `01`, this layout is used from that advert on, as long as bytes `10..15` stay the same.
- If it does, section 2 is used until all three conditions are met, also for later counts such as 258. An older brush first heard at a count of 256 shows a made-up battery level until two sessions in a row are heard, the second with a count not ending in `00` or `01`. That is at 258 if 257 is heard too. With sessions missed it takes longer: after 256, 258 and 260 it is at 261.

Once the brush is settled as this model, adverts from it in any other layout are ignored.

Two limits remain for a section 2 brush with an unlisted tuple and an address starting `00`, if it sends flags other than `00` and `01`. Its battery, activations and firmware stay empty until bytes `10..15` change, which the next run should do. And if such a flag steps up by one with no run in between, for example `02` to `03`, the brush is taken for this model.

An older brush whose ID ends in `06 01 02` would still be read as a Rev Smart, and connected to.
