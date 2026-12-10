"""No private identifiers in files git would track.

Scans every file that is not ignored for MAC-shaped strings, bare 12 or 16
hex digit runs, full UUIDs
other than the documented GATT ones, IPv4 addresses, emails, .local host
names and home paths. Synthetic and documented values are
allowed by list. If a git-ignored .local-*.json capture file exists, its
values are compared by content only; this test never prints them.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_MACS = {f"AA:BB:CC:DD:EE:{n:02X}" for n in range(256)} | {"00:00:00:00:00:01"}
MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
LOCAL_HOST_RE = re.compile(r"\b[\w-]+\.local\b")
HOME_RE = re.compile(r"/Users/|/home/[a-z]")
UUID_RE = re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b")
# The quip GATT UUIDs (docs/02) and Bluetooth SIG base UUIDs. Any other full
# UUID could be a CoreBluetooth device identifier.
ALLOWED_UUID_RE = re.compile(
    r"^(f4c3000[12]-b48a-58a8-a24c-703da5359580|0000[0-9a-f]{4}-0000-1000-8000-00805f9b34fb)$"
)
# Bare 12 or 16 hex digit runs: a MAC or a brush_uuid without separators.
BARE_HEX_RE = re.compile(r"\b(?:[0-9A-Fa-f]{16}|[0-9A-Fa-f]{12})\b")
ALLOWED_BARE_HEX = {
    # Synthetic test brushes (tests/common.py).
    "aabbccddee01", "aabbccddee02", "bbccddee01060102", "bbccddee02060102",
    "aabbccddeeff", "bbccddeeff060102",
    # Command frames from docs/02 and tests/test_quip_protocol.py.
    "04046b19fecd23a7", "2b040001000266ce",
    # Last groups of the Bluetooth SIG base UUID and the quip GATT UUIDs.
    "00805f9b34fb", "703da5359580",
}
# Hex bytes written with spaces or pipes between them (as docs/02 writes
# frames), six or more in a row, and bare hex runs longer than 16 digits
# (a full advert payload is 36). Either can hide a MAC. They are allowed only
# when they hold a synthetic test MAC or are a documented command vector.
SPACED_HEX_RE = re.compile(r"\b[0-9A-Fa-f]{2}(?:(?:[ \t]*\|[ \t]*|[ \t]+)[0-9A-Fa-f]{2}\b){5,}")
LONG_HEX_RE = re.compile(r"\b[0-9A-Fa-f]{17,}\b")
SYNTHETIC_MAC_HEX = re.compile(r"aabbccddee[0-9a-f]{2}")
ALLOWED_HEX_SEQUENCES = {"2b040001000266ce"}  # docs/02 fetch-runs request vector
ALLOWED_EMAILS = {"noreply@anthropic.com"}
# Firmware versions have the same shape as an IPv4 address.
ALLOWED_IPS = {"2.6.4.0"}


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    return [ROOT / line for line in out.splitlines() if line]


def text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return path.read_bytes().decode("latin-1")


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [str(value)] if value not in (None, "") else []


def _hex_allowed(flat: str) -> bool:
    return flat in ALLOWED_HEX_SEQUENCES or bool(SYNTHETIC_MAC_HEX.search(flat))


def scan_text(rel: object, text: str) -> list[str]:
    """Return one line per problem: file name and kind only, never the value."""
    problems: list[str] = []
    if True:
            for seq in SPACED_HEX_RE.findall(text):
                flat = re.sub(r"[^0-9a-f]", "", seq.lower())
                if not _hex_allowed(flat):
                    problems.append(f"{rel}: hex bytes separated by spaces or pipes")
            for run in LONG_HEX_RE.findall(text):
                if not run.isdigit() and not _hex_allowed(run.lower()):
                    problems.append(f"{rel}: hex run longer than 16 digits")
            for mac in MAC_RE.findall(text):
                if mac.upper().replace("-", ":") not in ALLOWED_MACS:
                    problems.append(f"{rel}: MAC-shaped value")
            for ip in IP_RE.findall(text):
                parts = [int(p) for p in ip.split(".")]
                if ip not in ALLOWED_IPS and all(p <= 255 for p in parts):
                    problems.append(f"{rel}: IPv4-shaped value")
            for email in EMAIL_RE.findall(text):
                if email not in ALLOWED_EMAILS:
                    problems.append(f"{rel}: email-shaped value")
            for run in BARE_HEX_RE.findall(text):
                if run.lower() not in ALLOWED_BARE_HEX and not run.isdigit():
                    problems.append(f"{rel}: bare 12 or 16 hex digit value")
            for uid in UUID_RE.findall(text):
                if not ALLOWED_UUID_RE.match(uid.lower()):
                    problems.append(f"{rel}: UUID-shaped value")
            if LOCAL_HOST_RE.search(text):
                problems.append(f"{rel}: .local host name")
            if HOME_RE.search(text):
                problems.append(f"{rel}: home directory path")
    return problems


class TestPrivacy(unittest.TestCase):
    def test_no_private_identifiers(self) -> None:
        problems: list[str] = []
        for path in tracked_files():
            if path.suffix in {".pyc"} or path.name == "test_privacy.py":
                continue
            problems += scan_text(path.relative_to(ROOT), text_of(path))
        # File names and kinds only. Never the values.
        self.assertEqual(problems, [])

    def test_probe_capture_defaults_to_ignored_name(self) -> None:
        # The probe's scan log holds real addresses: its default name must be
        # one that .gitignore covers, and other names get a warning.
        probe = (ROOT / "tools" / "quip_ble_probe.py").read_text(encoding="utf-8")
        self.assertIn('const=Path(".local-scan.jsonl")', probe)
        self.assertIn('startswith(".local-")', probe)
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".local-*", ignore)

    def test_scan_catches_spaced_and_long_hex_macs(self) -> None:
        # Placeholder bytes, not a real address.
        fake = "12 34 56 78 9a bc"
        self.assertTrue(scan_text("x", f"frame: 00 | {fake} | 06 01 02"))
        self.assertTrue(scan_text("x", f"bytes {fake} end"))
        payload = "00" + fake.replace(" ", "") + "0601020206040000032f00"
        self.assertTrue(scan_text("x", f'raw = bytes.fromhex("{payload}")'))
        # The synthetic test brush passes.
        self.assertEqual(scan_text("x", "00 | aa bb cc dd ee ff | 06 01 02"), [])
        self.assertEqual(scan_text("x", "00aabbccddeeff0601020206040000032f00"), [])

    def test_local_capture_values_not_tracked(self) -> None:
        local_files = list(ROOT.glob(".local-*.json"))
        if not local_files:
            self.skipTest("no local capture file")
        needles: set[str] = set()
        for path in local_files:
            try:
                values = _strings(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            for v in values:
                flat = re.sub(r"[^0-9a-z]", "", v.lower())
                if len(flat) >= 8:
                    needles.add(flat)
        tracked = {str(p) for p in tracked_files()}
        for path in local_files:
            self.assertNotIn(str(path), tracked)
        hits = []
        for path in tracked_files():
            flat = re.sub(r"[^0-9a-z]", "", text_of(path).lower())
            if any(n in flat for n in needles):
                hits.append(path.name)
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
