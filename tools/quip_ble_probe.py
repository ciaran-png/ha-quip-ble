#!/usr/bin/env python3
"""Local BLE scanner and GATT sync tool (no cloud) for quip Rev Smart (2AT6D-D).

Usage:
    python3 tools/quip_ble_probe.py scan [--duration 90] [--filter quip]
    python3 tools/quip_ble_probe.py gatt <ADDRESS_OR_MAC> [--listen 60]
    python3 tools/quip_ble_probe.py sync [--wait 60] [--since 0]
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


def _ts() -> str:
    return dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]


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
                    json.dumps({"ts": _ts(), "address": device.address, "rssi": adv.rssi, **snap})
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


async def cmd_sync(wait_sec: int, since_run: int) -> None:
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

    async with BleakClient(dev, timeout=20.0) as client:
        snap = await QuipCarouselClient(client).sync(last_synced_run=since_run, sync_clock=True)
        print(f"[{_ts()}] Local sync complete:")
        print(f"  Battery: {snap.battery_percent}% | FW: {snap.status.firmware_version} | Intensity: {snap.status.intensity}")
        print(f"  Stored runs in flash: {snap.status.stored_run_count} | Fetched: {len(snap.new_runs)}")
        for r in snap.new_runs:
            print(
                f"  Run #{r.run_index}: duration={r.duration_seconds}s qualifying={r.is_qualifying} "
                f"zones={r.zone_bucket_seconds} overpressure_or_idle={r.overpressure_or_idle_seconds}s "
                f"intensity={r.intensity} batt={r.battery_percent}%"
            )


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
        help="Write a JSON lines log. It holds real addresses. Default name "
        ".local-scan.jsonl, which git ignores. Keep any other name out of git.",
    )

    p_gatt = sub.add_parser("gatt")
    p_gatt.add_argument("address", type=str)
    p_gatt.add_argument("--listen", type=int, default=60)

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--wait", type=int, default=60)
    p_sync.add_argument("--since", type=int, default=0)

    args = parser.parse_args()
    if args.cmd == "scan":
        asyncio.run(cmd_scan(args.duration, args.filter, args.out))
    elif args.cmd == "gatt":
        asyncio.run(cmd_gatt(args.address, args.listen))
    elif args.cmd == "sync":
        asyncio.run(cmd_sync(args.wait, args.since))


if __name__ == "__main__":
    main()
