# 01: Pre-Arrival Hardware & BLE Recon (`quip Rev Smart`, `2AT6D-D`)

## 1. Regulatory & Silicon Breakdown

Extracted from FCC OET filings for grantee `2AT6D` (`quip NYC Inc.`):

| Filing | Model | Grant Date | Radio / Notes |
|---|---|---|---|
| `2AT6D-D` | `Model D` (`quip Smart Rev Oscillating`) | `2025-12-16` | BLE 1M & 2M PHY (`0.64 MHz` / `1.10 MHz` DTS BW), `2402–2480 MHz`, `2.78 dBm` max conducted output, `RFECA3216060A1T` ceramic chip antenna (`2.09 dBi`), `3.7 V` rechargeable Li-ion, OEM factory `Hayco Industries (Shenzhen) Ltd.`, EUT RF software `Esp32.exe` (confirms Espressif BLE silicon on Rev Smart). |
| `2AT6D-S` | `Model S` (`quip Ultra`) | `2024-08-30` | `2402–2480 MHz` Bluetooth toothbrush, Radiometrics Midwest test lab. |
| `2AT6D-85000070RA` | `Smart Motor` (AAA / Rechargeable Sonic) | `2020-06-29` | Earlier BLE smart motor. |

> Important Retail Distinction: Standard `quip Rev` has no Bluetooth radio; only `quip Rev Smart` (`Model D`, `FCC ID: 2AT6D-D`) includes the BLE radio and Extra Gentle 4th intensity mode.

---

## 2. First-Hour Capture Protocol (No Disassembly)

### Step 1: Out-of-Box Passive BLE Scan (Before Opening the quip App)
Why before the app: some BLE brushes stop broadcasting open advertisements or bond-lock to a single central once paired with a phone.

1. Start the passive scanner on a computer (or watch your ESPHome Bluetooth proxies in HA):
   ```bash
   python3 tools/quip_ble_probe.py scan --duration 90
   ```
2. Snap the magnetic USB charger onto the brush to wake it, then unplug and perform the official pairing wake gesture: press power ON, then immediately press power OFF.
3. Record:
   - Advertised `local_name` (e.g. `quip*`, `Rev*`, `ESP*`)
   - `manufacturer_data` company ID & byte changes across states:
     - Idle vs. running on Intensity 1, 2, 3, 4
     - Pressing bristles hard enough to trip the pressure sensor
     - On charger vs. off charger
   - `service_uuids` and `service_data`

### Step 2: Unpaired Read-Only GATT Table Dump
Before pairing in the iOS app, enumerate every GATT service, characteristic, descriptor, and standard read (`0x180A` Device Info, `0x180F` Battery `0x2A19`, custom 128-bit UUIDs):
```bash
python3 tools/quip_ble_probe.py gatt <BLE_ADDRESS_OR_UUID> --listen 60
```
While `--listen 60` is subscribed to all `notify`/`indicate` characteristics, turn the brush on for 15 seconds, cycle intensities, press hard once, and turn it off.

### Step 3: App Pairing + Packet Capture (Only If GATT Needs Handshake Commands)
If offline session sync requires writing a command byte (e.g. "fetch stored brushings" or "set current epoch timestamp"):
1. Option A (iOS `PacketLogger` over USB to Mac): With Apple's *Bluetooth for iOS* profile installed on iPhone, open Xcode `PacketLogger.app`, pair the brush in the quip app (`Power ON → Power OFF → "OK, I did it"`), sync one 30-second brush, and filter by `ATT` in PacketLogger. Every plaintext GATT write & notification appears above BLE link encryption.
