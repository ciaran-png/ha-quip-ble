#!/usr/bin/env python3
"""Local BLE scanner and GATT sync tool (no cloud) for quip Rev Smart (2AT6D-D).

Usage:
    python3 tools/quip_ble_probe.py scan [--duration 90] [--filter quip] [--out]
    python3 tools/quip_ble_probe.py gatt <ADDRESS_OR_MAC> [--listen 60]
    python3 tools/quip_ble_probe.py sync [--wait 60] [--since 0] [--max-runs 2] [--trace]
    python3 tools/quip_ble_probe.py capture-window [--pre-wait 180] [--post-scan 45] [--max-runs 2] [--scrub-out .local-scrubbed-wake.jsonl]
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from custom_components.quip_ble.gatt import QuipCarouselClient  # noqa: E402
from custom_components.quip_ble.parser import (  # noqa: E402
    QUIP_COMPANY_ID,
    QUIP_SERVICE_UUID,
    decode_advertisement,
)

PLACEHOLDER_MAC = "aa:bb:cc:dd:ee:ff"
PLACEHOLDER_MAC_BYTES = bytes.fromhex("aabbccddeeff")


def _ts() -> str:
    return dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _iso_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def scrub_mfg_hex(company_key: str, hex_str: str, real_tokens: set[str]) -> str:
    """Replace bytes 1..6 (embedded MAC) of an 18-byte 0x07F8 payload with aa:bb:cc:dd:ee:ff."""
    raw = bytes.fromhex(hex_str)
    if company_key.lower() == "0x07f8" and len(raw) >= 18:
        mac_bytes = raw[1:7]
        rev_bytes = mac_bytes[::-1]
        real_tokens.add(mac_bytes.hex().lower())
        real_tokens.add(rev_bytes.hex().lower())
        real_tokens.add(":".join(f"{b:02x}" for b in mac_bytes))
        real_tokens.add(":".join(f"{b:02x}" for b in rev_bytes))
        real_tokens.add(raw[2:10].hex().lower())  # brush_uuid
        scrubbed = raw[:1] + PLACEHOLDER_MAC_BYTES + raw[7:]
        return scrubbed.hex()
    return hex_str


def scrub_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a deep-scrubbed copy of capture records and assert zero real MAC/UUID leakage."""
    real_tokens: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in records:
        item = dict(rec)
        addr = item.get("address")
        if isinstance(addr, str) and addr and addr.lower() != PLACEHOLDER_MAC:
            real_tokens.add(addr.lower())
            stripped = addr.lower().replace(":", "").replace("-", "")
            if len(stripped) >= 12:
                real_tokens.add(stripped)
            item["address"] = PLACEHOLDER_MAC
        mfg = item.get("mfg")
        if isinstance(mfg, dict):
            new_mfg = {}
            for k, v in mfg.items():
                new_mfg[k] = scrub_mfg_hex(k, v, real_tokens) if isinstance(v, str) else v
            item["mfg"] = new_mfg
        if "adv_decoded" in item and isinstance(mfg, dict) and "0x07F8" in item["mfg"]:
            dec = decode_advertisement(QUIP_COMPANY_ID, bytes.fromhex(item["mfg"]["0x07F8"]))
            if dec is not None:
                item["adv_decoded"] = {
                    "brush_uuid": dec.brush_uuid,
                    "mac_prefix_hex": dec.mac_prefix_hex,
                    "firmware_version": dec.firmware_version,
                    "lifetime_motor_activations": dec.lifetime_motor_activations,
                    "battery_percent": dec.battery_percent,
                    "flags": dec.flags,
                    "is_charging": dec.is_charging,
                }
        out.append(item)

    serialized = "\n".join(json.dumps(r) for r in out).lower()
    real_tokens.discard(PLACEHOLDER_MAC)
    real_tokens.discard("aabbccddeeff")
    leaked = [tok for tok in real_tokens if tok and tok in serialized]
    if leaked:
        raise RuntimeError(f"Scrub audit failed; private identifier still present ({len(leaked)} token(s)).")
    return out


async def cmd_scan(duration: int, name_filter: str | None, out_file: Path | None) -> None:
    seen: dict[str, dict[str, Any]] = {}
    if out_file and not out_file.name.startswith(".local-"):
        print(f"Warning: {out_file.name} holds real addresses and is not a .local-* name git ignores.")
    log_fp = out_file.open("a", encoding="utf-8") if out_file else None

    def callback(device: BLEDevice, adv: AdvertisementData) -> None:
        name = adv.local_name or device.name or ""
        mfg = {f"0x{k:04X}": v.hex() for k, v in adv.manufacturer_data.items()}
        svc_data = {k: v.hex() for k, v in adv.service_data.items()}
        if name_filter:
            hay = f"{name} {' '.join(mfg.keys())} {' '.join(adv.service_uuids)}".lower()
            if name_filter.lower() not in hay:
                return

        snap = {
            "name": name,
            "mfg": mfg,
            "svc_uuids": sorted(adv.service_uuids),
            "svc_data": svc_data,
        }
        prev = seen.get(device.address)
        if prev != snap:
            seen[device.address] = snap
            line = (
                f"[{_ts()}] {device.address} RSSI={adv.rssi:4d} "
                f"name={name!r} mfg={mfg} uuids={snap['svc_uuids']} svc_data={svc_data}"
            )
            print(line, flush=True)
            if log_fp:
                log_fp.write(
                    json.dumps({"ts": _ts(), "utc": _iso_utc(), "event": "adv", "address": device.address, "rssi": adv.rssi, **snap})
                    + "\n"
                )
                log_fp.flush()

    print(f"[{_ts()}] Scanning BLE for {duration}s (filter={name_filter!r})... Wake brush: ON then OFF.")
    async with BleakScanner(detection_callback=callback):
        await asyncio.sleep(duration)
    if log_fp:
        log_fp.close()


async def cmd_gatt(address: str, listen_sec: int) -> None:
    print(f"[{_ts()}] Connecting (read-only) to {address}...")
    async with BleakClient(address, timeout=20.0) as client:
        print(f"[{_ts()}] Connected: {client.is_connected}, MTU={client.mtu_size}")
        notify_chars: list[str] = []

        for svc in client.services:
            print(f"\n[SERVICE] {svc.uuid} ({svc.description})")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                val_repr = ""
                if "read" in ch.properties:
                    try:
                        raw = bytes(await client.read_gatt_char(ch.uuid))
                        ascii_preview = "".join(chr(b) if 32 <= b < 127 else "." for b in raw)
                        val_repr = f" -> hex={raw.hex()} ascii={ascii_preview!r}"
                    except Exception as err:
                        val_repr = f" -> read err: {err}"
                print(f"  [CHAR] {ch.uuid} props=[{props}] ({ch.description}){val_repr}")
                if "notify" in ch.properties or "indicate" in ch.properties:
                    notify_chars.append(ch.uuid)

        if listen_sec > 0 and notify_chars:
            print(f"\n[{_ts()}] Subscribing to {len(notify_chars)} notify/indicate characteristics for {listen_sec}s...")

            def make_handler(uuid_str: str):
                def _on_notify(_sender: Any, data: bytearray) -> None:
                    raw = bytes(data)
                    print(f"[{_ts()}] NOTIFY {uuid_str}: len={len(raw):2d} hex={raw.hex()} ints={list(raw)}", flush=True)

                return _on_notify

            for u in notify_chars:
                try:
                    await client.start_notify(u, make_handler(u))
                except Exception as err:
                    print(f"  skip notify {u}: {err}")

            await asyncio.sleep(listen_sec)


async def cmd_sync(wait_sec: int, since_run: int, max_runs: int | None, trace: bool) -> None:
    found: asyncio.Future[BLEDevice] = asyncio.get_running_loop().create_future()

    def _cb(dev: BLEDevice, adv: AdvertisementData) -> None:
        if found.done():
            return
        if QUIP_COMPANY_ID in adv.manufacturer_data or QUIP_SERVICE_UUID in adv.service_uuids:
            raw = adv.manufacturer_data.get(QUIP_COMPANY_ID)
            dec = decode_advertisement(QUIP_COMPANY_ID, raw) if raw else None
            print(f"[{_ts()}] Matched quip {dev.address} RSSI={adv.rssi} adv={dec}", flush=True)
            found.set_result(dev)

    print(f"[{_ts()}] Waiting up to {wait_sec}s for quip (0x07F8 / 0xFD8D)... Wake brush: ON then OFF.")
    async with BleakScanner(detection_callback=_cb):
        dev = await asyncio.wait_for(found, timeout=wait_sec)

    def _trace_cb(direction: str, char_uuid: str, payload: bytes) -> None:
        print(f"[{_ts()}] GATT {direction.upper():6s} {char_uuid}: len={len(payload):3d} hex={payload.hex()}", flush=True)

    async with BleakClient(dev, timeout=20.0) as client:
        if trace:
            print(f"[{_ts()}] GATT CONNECTED {dev.address} MTU={client.mtu_size}", flush=True)
        carousel = QuipCarouselClient(client, trace_cb=_trace_cb if trace else None)
        snap = await carousel.sync(last_synced_run=since_run, sync_clock=True, max_runs=max_runs)
        if trace:
            print(f"[{_ts()}] GATT DISCONNECTING {dev.address}", flush=True)

    print(f"[{_ts()}] Local sync complete:")
    print(f"  Battery: {snap.battery_percent}% | FW: {snap.status.firmware_version} | Intensity: {snap.status.intensity}")
    print(f"  Stored runs in flash: {snap.status.stored_run_count} | Fetched: {len(snap.new_runs)}")
    for r in snap.new_runs:
        print(
            f"  Run #{r.run_index}: start={r.start_timestamp} duration={r.duration_seconds}s qualifying={r.is_qualifying} "
            f"zones={r.zone_bucket_seconds} overpressure_or_idle={r.overpressure_or_idle_seconds}s "
            f"intensity={r.intensity} batt={r.battery_percent}%"
        )


async def cmd_capture_window(
    pre_wait_sec: int,
    post_scan_sec: int,
    max_runs: int,
    raw_out: Path,
    scrub_out: Path | None,
) -> None:
    """Capture advertisements before/after a run plus the full hex GATT sync exchange."""
    records: list[dict[str, Any]] = []
    first_wake: asyncio.Future[BLEDevice] = asyncio.get_running_loop().create_future()

    def _record_adv(phase: str, dev: BLEDevice, adv: AdvertisementData) -> None:
        if QUIP_COMPANY_ID not in adv.manufacturer_data and QUIP_SERVICE_UUID not in adv.service_uuids:
            return
        mfg = {f"0x{k:04X}": v.hex() for k, v in adv.manufacturer_data.items()}
        svc_data = {k: v.hex() for k, v in adv.service_data.items()}
        rec: dict[str, Any] = {
            "ts": _ts(),
            "utc": _iso_utc(),
            "phase": phase,
            "event": "adv",
            "address": dev.address,
            "rssi": adv.rssi,
            "name": adv.local_name or dev.name or "",
            "mfg": mfg,
            "svc_uuids": sorted(adv.service_uuids),
            "svc_data": svc_data,
        }
        records.append(rec)
        print(f"[{rec['ts']}] [{phase}] ADV {dev.address} RSSI={adv.rssi} mfg={mfg}", flush=True)
        if phase == "pre_sync" and not first_wake.done():
            first_wake.set_result(dev)

    print(
        f"[{_ts()}] Armed wake-window capture (waiting up to {pre_wait_sec}s for brush wake, "
        f"fetching newest {max_runs} runs, then {post_scan_sec}s post-sync scan)...",
        flush=True,
    )
    async with BleakScanner(detection_callback=lambda d, a: _record_adv("pre_sync", d, a)):
        dev = await asyncio.wait_for(first_wake, timeout=pre_wait_sec)
        # Collect ~1.5s of pre-connect advertisements so the wake burst appears in the log
        await asyncio.sleep(1.5)

    def _trace_cb(direction: str, char_uuid: str, payload: bytes) -> None:
        rec = {
            "ts": _ts(),
            "utc": _iso_utc(),
            "phase": "gatt_sync",
            "event": f"gatt_{direction}",
            "char_uuid": char_uuid,
            "len": len(payload),
            "hex": payload.hex(),
        }
        records.append(rec)
        print(f"[{rec['ts']}] [gatt_sync] {direction.upper():6s} {char_uuid} ({len(payload)}B): {payload.hex()}", flush=True)

    records.append({"ts": _ts(), "utc": _iso_utc(), "phase": "gatt_sync", "event": "connect_start", "address": dev.address})
    async with BleakClient(dev, timeout=20.0) as client:
        records.append({"ts": _ts(), "utc": _iso_utc(), "phase": "gatt_sync", "event": "connected", "address": dev.address, "mtu": client.mtu_size})
        print(f"[{_ts()}] [gatt_sync] CONNECTED MTU={client.mtu_size}", flush=True)
        snap = await QuipCarouselClient(client, trace_cb=_trace_cb).sync(
            last_synced_run=0, sync_clock=True, max_runs=max_runs
        )
    records.append({"ts": _ts(), "utc": _iso_utc(), "phase": "gatt_sync", "event": "disconnected", "address": dev.address})
    print(
        f"[{_ts()}] [gatt_sync] DISCONNECTED (stored={snap.status.stored_run_count}, fetched={len(snap.new_runs)} runs)",
        flush=True,
    )

    print(f"[{_ts()}] Scanning post-sync advertisements for {post_scan_sec}s until brush sleeps...", flush=True)
    async with BleakScanner(detection_callback=lambda d, a: _record_adv("post_sync", d, a)):
        await asyncio.sleep(post_scan_sec)

    raw_out.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    print(f"[{_ts()}] Saved raw capture ({len(records)} events) -> {raw_out}", flush=True)

    if scrub_out is not None:
        scrubbed = scrub_records(records)
        scrub_out.write_text("\n".join(json.dumps(r) for r in scrubbed) + "\n", encoding="utf-8")
        print(f"[{_ts()}] Saved MAC-scrubbed capture ({len(scrubbed)} events, verified 0 leaks) -> {scrub_out}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="quip Rev Smart BLE probe")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--duration", type=int, default=90)
    p_scan.add_argument("--filter", type=str, default=None)
    p_scan.add_argument(
        "--out",
        type=Path,
        nargs="?",
        const=Path(".local-scan.jsonl"),
        default=None,
        help="Write a JSON lines log. It holds real addresses. Default name .local-scan.jsonl, which git ignores.",
    )

    p_gatt = sub.add_parser("gatt")
    p_gatt.add_argument("address", type=str)
    p_gatt.add_argument("--listen", type=int, default=60)

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--wait", type=int, default=60)
    p_sync.add_argument("--since", type=int, default=0)
    p_sync.add_argument("--max-runs", type=int, default=None)
    p_sync.add_argument("--trace", action="store_true", help="Log every GATT write and notification as raw hex")

    p_cap = sub.add_parser("capture-window")
    p_cap.add_argument("--pre-wait", type=int, default=180)
    p_cap.add_argument("--post-scan", type=int, default=45)
    p_cap.add_argument("--max-runs", type=int, default=2)
    p_cap.add_argument("--raw-out", type=Path, default=Path(".local-wake-raw.jsonl"))
    p_cap.add_argument("--scrub-out", type=Path, default=Path(".local-wake-scrubbed.jsonl"))

    args = parser.parse_args()
    if args.cmd == "scan":
        asyncio.run(cmd_scan(args.duration, args.filter, args.out))
    elif args.cmd == "gatt":
        asyncio.run(cmd_gatt(args.address, args.listen))
    elif args.cmd == "sync":
        asyncio.run(cmd_sync(args.wait, args.since, args.max_runs, args.trace))
    elif args.cmd == "capture-window":
        asyncio.run(cmd_capture_window(args.pre_wait, args.post_scan, args.max_runs, args.raw_out, args.scrub_out))


if __name__ == "__main__":
    main()
