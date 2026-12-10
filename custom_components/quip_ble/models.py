"""Pure state, history and statistics logic for quip_ble.

Nothing here imports Home Assistant. The coordinator feeds it adverts and
sync snapshots, and the entities read values from it.
"""

from __future__ import annotations

from collections.abc import Mapping
import dataclasses
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

from .const import (
    DAY_SUMMARY_RETENTION_DAYS,
    HISTORY_SIZE,
    HW_MODEL_NAMES,
    KEY_BATTERY,
    KEY_INTENSITY,
    KEY_LAST_SESSION,
    KEY_LAST_SESSION_DURATION,
    KEY_LAST_SESSION_QUALIFYING,
    KEY_LAST_SYNC,
    KEY_MOTOR_ACTIVATIONS,
    KEY_PRESSURE_OR_IDLE,
    KEY_QUALIFYING_TODAY,
    KEY_QUALIFYING_TOTAL,
    KEY_RSSI,
    KEY_SESSION_HISTORY,
    KEY_SESSIONS_TODAY,
    KEY_STORED_SESSIONS,
    KEY_STREAK,
    KEY_ZONE_COVERAGE,
    KEY_ZONE_DURATION,
    MIN_VALID_TIMESTAMP,
    SESSION_PRUNE_TO,
    SESSION_RETENTION,
    TARGET_DURATION_SECONDS,
    ZONE_COUNT,
    ZONE_TARGET_SECONDS,
)
from .parser import QUIP_COMPANY_ID, QuipAdvertisement, QuipBrushRun, decode_advertisement


def decode_manufacturer_data(
    manufacturer_data: Mapping[int, bytes],
) -> QuipAdvertisement | None:
    """Decode the 0x07F8 entry of an advert, or return None."""
    raw = manufacturer_data.get(QUIP_COMPANY_ID)
    if raw is None:
        return None
    return decode_advertisement(QUIP_COMPANY_ID, bytes(raw))


def hw_model_hex(manufacturer_data: Mapping[int, bytes]) -> str | None:
    """Return the hardware tuple (docs/02 bytes 7..9) as hex, or None."""
    raw = manufacturer_data.get(QUIP_COMPANY_ID)
    if raw is None or len(raw) < 18:
        return None
    return bytes(raw[7:10]).hex()


def model_name(hw_hex: str | None) -> str:
    """Return a model name for a documented hardware tuple."""
    if hw_hex and hw_hex in HW_MODEL_NAMES:
        return HW_MODEL_NAMES[hw_hex]
    return "Smart"


def brush_title(adv: QuipAdvertisement, hw_hex: str | None) -> str:
    """Return a short title such as 'quip Rev Smart EEFF'."""
    return f"quip {model_name(hw_hex)} {adv.mac_prefix_hex[-4:]}"


def zone_coverage(seconds: int) -> int:
    """Return zone seconds against the 30 s target, as a percent capped at 100."""
    if seconds <= 0:
        return 0
    return min(100, round(seconds * 100 / ZONE_TARGET_SECONDS))


def valid_timestamp(ts: int | None) -> bool:
    """Return True when a brush timestamp looks like a set clock."""
    return ts is not None and ts >= MIN_VALID_TIMESTAMP


def local_date(ts: int | None, tz: tzinfo) -> date | None:
    """Return the local calendar date of a Unix timestamp, or None."""
    if not valid_timestamp(ts):
        return None
    assert ts is not None
    return datetime.fromtimestamp(ts, tz).date()


def utc_datetime(ts: int | None) -> datetime | None:
    """Return an aware UTC datetime for a valid timestamp, or None."""
    if not valid_timestamp(ts):
        return None
    assert ts is not None
    return datetime.fromtimestamp(ts, UTC)


def run_to_dict(run: QuipBrushRun, tz: tzinfo) -> dict[str, Any]:
    """Flatten one BrushRun into the dict kept in the Store and shown in history."""
    zones = [int(z) for z in run.zone_bucket_seconds]
    start = utc_datetime(run.start_timestamp)
    day = local_date(run.start_timestamp, tz)
    return {
        "run_index": run.run_index,
        "start_timestamp": run.start_timestamp,
        "start": start.isoformat() if start else None,
        "local_date": day.isoformat() if day else None,
        "duration_seconds": run.duration_seconds,
        "zone_seconds": zones,
        "zone_coverage": [zone_coverage(z) for z in zones],
        "extra_roll_seconds": run.extra_roll_seconds,
        "orientation_buckets": list(run.orientation_buckets),
        "stop_reason": run.stop_reason,
        "pressure_or_idle_seconds": run.overpressure_or_idle_seconds,
        "intensity": run.intensity,
        "battery_percent": run.battery_percent,
        "qualifying": run.is_qualifying,
        "firmware_version": run.firmware_version,
    }


def backoff_seconds(failures: int, schedule: tuple[float, ...]) -> float:
    """Return the wait after this many consecutive failed syncs."""
    if failures <= 0 or not schedule:
        return 0.0
    return float(schedule[min(failures, len(schedule)) - 1])


def current_streak(qualifying_days: set[date], today: date) -> int:
    """Count consecutive days with at least one qualifying session.

    The streak ends today, or yesterday when today has no qualifying session
    yet. A day with no qualifying session before that breaks it.
    """
    if today in qualifying_days:
        day = today
    elif today - timedelta(days=1) in qualifying_days:
        day = today - timedelta(days=1)
    else:
        return 0
    count = 0
    while day in qualifying_days:
        count += 1
        day -= timedelta(days=1)
    return count


def should_auto_sync(
    *,
    auto_sync: bool,
    sync_pending: bool,
    has_synced: bool,
    activations: int | None,
    synced_activations: int | None,
    now: float,
    last_attempt: float | None,
    min_interval: float,
    pending_spacing: float,
    advert_age: float,
    awake_max_age: float,
    busy: bool,
    backoff: float = 0.0,
) -> bool:
    """Decide whether a fresh advert should start a sync.

    A sync starts only for a fresh advert (the brush is awake), never while
    another one runs, and never sooner than the minimum interval after the
    last attempt. A sync the user asked for runs even with auto-sync off.
    After failed attempts, backoff is the wait since the last attempt. It
    applies to every sync, including one the user asked for.
    """
    if busy or advert_age > awake_max_age:
        return False
    since_last = None if last_attempt is None else now - last_attempt
    if since_last is not None and since_last < backoff:
        return False
    if sync_pending:
        return since_last is None or since_last >= min(min_interval, pending_spacing)
    if not auto_sync:
        return False
    if since_last is not None and since_last < min_interval:
        return False
    if not has_synced or synced_activations is None:
        return True
    return activations is not None and activations != synced_activations


@dataclasses.dataclass
class QuipState:
    """Everything the integration persists for one brush."""

    cursor: int = 0
    synced_activations: int | None = None
    last_sync: str | None = None
    battery_percent: int | None = None
    activations: int | None = None
    firmware_version: str | None = None
    hw_model: str | None = None
    intensity: int | None = None
    stored_run_count: int | None = None
    runs: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    qualifying_total: int = 0
    # ISO date -> [sessions, qualifying sessions]
    days: dict[str, list[int]] = dataclasses.field(default_factory=dict)
    sync_pending: bool = False

    @property
    def has_synced(self) -> bool:
        return self.last_sync is not None

    @property
    def last_run(self) -> dict[str, Any] | None:
        return self.runs[-1] if self.runs else None

    def to_store(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor,
            "synced_activations": self.synced_activations,
            "last_sync": self.last_sync,
            "battery_percent": self.battery_percent,
            "activations": self.activations,
            "firmware_version": self.firmware_version,
            "hw_model": self.hw_model,
            "intensity": self.intensity,
            "stored_run_count": self.stored_run_count,
            "runs": [dict(r) for r in self.runs],
            "qualifying_total": self.qualifying_total,
            "days": {k: list(v) for k, v in self.days.items()},
            "sync_pending": self.sync_pending,
        }

    @classmethod
    def from_store(cls, data: Mapping[str, Any] | None) -> QuipState:
        if not data:
            return cls()
        known = {f.name for f in dataclasses.fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        state = cls(**values)
        state.runs = [dict(r) for r in state.runs][-SESSION_RETENTION:]
        state.days = {k: [int(v[0]), int(v[1])] for k, v in state.days.items()}
        return state

    def apply_advertisement(self, adv: QuipAdvertisement, hw_hex: str | None) -> None:
        """Take battery, counter and firmware from a passive advert.

        Advert battery moves by a point or so within one wake, so a 1 point
        change is ignored. The GATT reading at each sync is taken as is.
        """
        if self.battery_percent is None or abs(adv.battery_percent - self.battery_percent) > 1:
            self.battery_percent = adv.battery_percent
        self.activations = adv.lifetime_motor_activations
        if self.firmware_version is None or not self.has_synced:
            self.firmware_version = adv.firmware_version
        if hw_hex:
            self.hw_model = hw_hex

    def apply_sync(
        self,
        *,
        runs: list[QuipBrushRun],
        stored_run_count: int,
        battery_percent: int,
        intensity: int,
        firmware_version: str,
        activations: int | None,
        synced_at: datetime,
        tz: tzinfo,
        fetched_through: int | None = None,
        more_pending: bool = False,
    ) -> list[dict[str, Any]]:
        """Merge a successful sync. Return the runs that are new to us.

        The cursor moves to fetched_through, the last index this sync
        accounts for. When runs are left on the brush (more_pending), the
        sync stays armed and the counter is not marked as synced, so the
        next wake continues.
        """
        known = {(r["run_index"], r["start_timestamp"]) for r in self.runs}
        new_runs: list[dict[str, Any]] = []
        for run in sorted(runs, key=lambda r: r.run_index):
            item = run_to_dict(run, tz)
            key = (item["run_index"], item["start_timestamp"])
            if key in known:
                continue
            known.add(key)
            new_runs.append(item)
            if item["qualifying"]:
                self.qualifying_total += 1
            if item["local_date"]:
                counts = self.days.setdefault(item["local_date"], [0, 0])
                counts[0] += 1
                if item["qualifying"]:
                    counts[1] += 1
        runs = self.runs + new_runs
        if len(runs) > SESSION_RETENTION:
            # A batch, not one per new run: see SESSION_RETENTION.
            runs = runs[-SESSION_PRUNE_TO:]
        self.runs = runs
        self.cursor = stored_run_count if fetched_through is None else fetched_through
        self.stored_run_count = stored_run_count
        self.battery_percent = battery_percent
        self.intensity = intensity
        self.firmware_version = firmware_version
        if not more_pending:
            if activations is not None:
                self.synced_activations = activations
            elif self.activations is not None:
                self.synced_activations = self.activations
        self.last_sync = synced_at.astimezone(UTC).isoformat()
        self.sync_pending = more_pending
        self._prune_days()
        return new_runs

    def _prune_days(self) -> None:
        if len(self.days) <= DAY_SUMMARY_RETENTION_DAYS:
            return
        keep = sorted(self.days)[-DAY_SUMMARY_RETENTION_DAYS:]
        self.days = {k: self.days[k] for k in keep}

    def start_timestamp_of(self, run_index: int) -> int | None:
        """Return the start time of the newest stored run with this index."""
        for run in reversed(self.runs):
            if run["run_index"] == run_index:
                return run["start_timestamp"]
        return None

    def newest_start_timestamp(self) -> int | None:
        """Return the latest valid start time among the stored runs."""
        stamps = [r["start_timestamp"] for r in self.runs if valid_timestamp(r["start_timestamp"])]
        return max(stamps) if stamps else None

    def qualifying_days(self) -> set[date]:
        return {date.fromisoformat(k) for k, v in self.days.items() if v[1] > 0}

    def day_counts(self, day: date) -> tuple[int, int]:
        counts = self.days.get(day.isoformat())
        return (counts[0], counts[1]) if counts else (0, 0)


def history_item(run: Mapping[str, Any]) -> dict[str, Any]:
    """Return the dashboard view of one stored run."""
    return {
        "run_index": run["run_index"],
        "start": run["start"],
        "duration_seconds": run["duration_seconds"],
        "zone_seconds": list(run["zone_seconds"]),
        "zone_coverage": list(run["zone_coverage"]),
        "pressure_or_idle_seconds": run["pressure_or_idle_seconds"],
        "intensity": run["intensity"],
        "qualifying": run["qualifying"],
    }


def event_data(run: Mapping[str, Any], *, initial_sync: bool) -> dict[str, Any]:
    """Return the event payload for one newly synced run (all fields)."""
    data: dict[str, Any] = {
        "run_index": run["run_index"],
        "start": run["start"],
        "start_timestamp": run["start_timestamp"],
        "local_date": run["local_date"],
        "duration_seconds": run["duration_seconds"],
        "pressure_or_idle_seconds": run["pressure_or_idle_seconds"],
        "intensity": run["intensity"],
        "battery_percent": run["battery_percent"],
        "qualifying": run["qualifying"],
        "firmware_version": run["firmware_version"],
        "initial_sync": initial_sync,
    }
    for i in range(ZONE_COUNT):
        data[f"zone_{i + 1}_seconds"] = run["zone_seconds"][i]
        data[f"zone_{i + 1}_coverage"] = run["zone_coverage"][i]
    return data


def sensor_values(
    state: QuipState, *, today: date, rssi: int | None
) -> dict[str, Any]:
    """Return every entity value for the current state and local day."""
    run = state.last_run
    sessions_today, qualifying_today = state.day_counts(today)
    values: dict[str, Any] = {
        KEY_BATTERY: state.battery_percent,
        KEY_MOTOR_ACTIVATIONS: state.activations,
        KEY_LAST_SESSION: utc_datetime(run["start_timestamp"]) if run else None,
        KEY_LAST_SESSION_DURATION: run["duration_seconds"] if run else None,
        KEY_PRESSURE_OR_IDLE: run["pressure_or_idle_seconds"] if run else None,
        KEY_INTENSITY: state.intensity
        if state.intensity is not None
        else (run["intensity"] if run else None),
        KEY_STORED_SESSIONS: state.stored_run_count,
        KEY_QUALIFYING_TOTAL: state.qualifying_total if state.has_synced else None,
        KEY_SESSIONS_TODAY: sessions_today if state.has_synced else None,
        KEY_QUALIFYING_TODAY: qualifying_today if state.has_synced else None,
        KEY_STREAK: current_streak(state.qualifying_days(), today)
        if state.has_synced
        else None,
        KEY_LAST_SYNC: datetime.fromisoformat(state.last_sync) if state.last_sync else None,
        KEY_RSSI: rssi,
        KEY_SESSION_HISTORY: dated_run_count(state) if state.has_synced else None,
        KEY_LAST_SESSION_QUALIFYING: run["qualifying"] if run else None,
    }
    for i in range(ZONE_COUNT):
        values[KEY_ZONE_DURATION.format(i + 1)] = run["zone_seconds"][i] if run else None
        values[KEY_ZONE_COVERAGE.format(i + 1)] = run["zone_coverage"][i] if run else None
    return values


def last_session_attributes(state: QuipState) -> dict[str, Any]:
    """Attributes for the Last session sensor, in toothbrush-card's terms."""
    run = state.last_run
    attrs: dict[str, Any] = {
        "target_duration_seconds": TARGET_DURATION_SECONDS,
        "history": [history_item(r) for r in reversed(state.runs[-HISTORY_SIZE:])],
    }
    if run is None:
        return attrs
    attrs.update(
        {
            "duration_seconds": run["duration_seconds"],
            "session_id": run["run_index"],
            "source": "retained_session",
            "qualifying": run["qualifying"],
            "zone_seconds": list(run["zone_seconds"]),
            "zone_coverage": list(run["zone_coverage"]),
            "pressure_or_idle_seconds": run["pressure_or_idle_seconds"],
            "intensity": run["intensity"],
        }
    )
    return attrs


def session_record(run: Mapping[str, Any]) -> dict[str, Any]:
    """One stored run, as get_sessions and the Session history sensor list it.

    session_id, started_at, duration, routine_length and intensity are the
    names philips_sonicare_ble's get_sessions answers with, so a card that
    reads that brush's sessions reads these too. The rest keep this
    integration's own names. There is no pressure_seconds: the brush files
    over-pressure and idle time as one figure, and under that name it would
    be read as time brushed too hard.
    """
    return {
        "session_id": run["run_index"],
        "started_at": run["start"],
        "duration": run["duration_seconds"],
        "routine_length": TARGET_DURATION_SECONDS,
        "intensity": run["intensity"],
        "qualifying": run["qualifying"],
        "pressure_or_idle_seconds": run["pressure_or_idle_seconds"],
        "zone_seconds": list(run["zone_seconds"]),
    }


def dated_runs(state: QuipState) -> list[dict[str, Any]]:
    """The stored runs whose start is on a set brush clock, oldest first."""
    runs = [r for r in state.runs if valid_timestamp(r["start_timestamp"])]
    return sorted(runs, key=lambda r: r["start_timestamp"])


def dated_run_count(state: QuipState) -> int:
    """How many stored runs have a start on a set brush clock."""
    return sum(1 for r in state.runs if valid_timestamp(r["start_timestamp"]))


def sessions_between(
    state: QuipState,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """The stored sessions that started from start up to end, oldest first.

    start is included and end is not, as in a calendar. Runs from before
    the brush clock was set have no start and are left out. With a limit,
    only the newest that many of them.
    """
    low = start.timestamp() if start is not None else None
    high = end.timestamp() if end is not None else None
    out = [
        session_record(r)
        for r in dated_runs(state)
        if (low is None or r["start_timestamp"] >= low)
        and (high is None or r["start_timestamp"] < high)
    ]
    if limit is not None:
        out = out[-limit:] if limit > 0 else []
    return out


def session_history_attributes(state: QuipState) -> dict[str, Any]:
    """Attributes for the Session history sensor.

    sessions: the newest 30 with a start, newest first. undated: the runs
    held without one, which get_sessions leaves out.
    """
    dated = dated_runs(state)
    return {
        "sessions": [session_record(r) for r in reversed(dated[-HISTORY_SIZE:])],
        "undated": len(state.runs) - len(dated),
    }
