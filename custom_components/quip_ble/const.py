"""Constants for the quip Smart toothbrush integration.

This module imports nothing from Home Assistant, so tests and tools can use it.
"""

from __future__ import annotations

DOMAIN = "quip_ble"
MANUFACTURER = "quip"

# Config entry data and option keys.
CONF_ADDRESS = "address"
CONF_AUTO_SYNC = "auto_sync"
CONF_MIN_INTERVAL = "min_sync_interval"

DEFAULT_AUTO_SYNC = True
# Default gap between sync attempts.
DEFAULT_MIN_INTERVAL_SECONDS = 60
MIN_INTERVAL_LOWER_SECONDS = 30
MIN_INTERVAL_UPPER_SECONDS = 86400

# docs/02 section 1: after a wake the brush advertises about every 3 s for
# about 30 s, then sleeps. An advert older than this means the brush is
# probably asleep, so no connection is tried. Replayed adverts from Home
# Assistant's cache after a restart are older than this too.
AWAKE_MAX_AGE_SECONDS = 12
# A sync the user asked for (button) is retried on the next wake. Attempts
# for it are spaced at least this far apart.
PENDING_MIN_SPACING_SECONDS = 15
# Wait after 1, 2, 3 and 4 or more failed syncs in a row, in seconds
# (1 min, 5 min, 30 min, then 6 h). Reset by a success or the Sync button.
FAILURE_BACKOFF_SECONDS = (60, 300, 1800, 21600)
# bleak-retry-connector attempts per connection.
CONNECT_MAX_ATTEMPTS = 2
# Hard cap on one session, from the first command to the last reply, after
# bleak-retry-connector has connected (it bounds the connect itself). The wake
# window is about 30 s, so a session that runs longer is not going to finish.
SYNC_SESSION_TIMEOUT_SECONDS = 30
# Cap on the disconnect call in the finally block.
DISCONNECT_TIMEOUT_SECONDS = 5

# Runs shown in the history attributes, and the most runs one connection reads.
HISTORY_SIZE = 30
# Runs kept in the Store for get_sessions. 240 is eight weeks at four a day,
# as far back as toothbrush-card's week view pages. Past the cap the oldest
# are dropped in a batch, down to SESSION_PRUNE_TO, so the held count (the
# Session history state) changes on every sync that adds a run. A drop of
# one per new run would leave it standing at the cap.
SESSION_RETENTION = 240
SESSION_PRUNE_TO = 200
# Per-day summaries kept for the streak.
DAY_SUMMARY_RETENTION_DAYS = 400
# quip's timer is 2 minutes in four 30 s quadrants (product spec, docs/01).
TARGET_DURATION_SECONDS = 120
ZONE_TARGET_SECONDS = 30
ZONE_COUNT = 4
# Run timestamps before this (2020-01-01 UTC) are treated as an unset brush
# clock and left out of the day maths.
MIN_VALID_TIMESTAMP = 1_577_836_800

STORAGE_VERSION = 1

EVENT_BRUSH_RUN = "quip_ble_brush_run"

# Action (service) that returns the stored runs.
SERVICE_GET_SESSIONS = "get_sessions"

# Sensor keys. They double as translation keys where one is needed.
KEY_BATTERY = "battery"
KEY_MOTOR_ACTIVATIONS = "motor_activations"
KEY_LAST_SESSION = "last_session"
KEY_LAST_SESSION_DURATION = "last_session_duration"
KEY_ZONE_DURATION = "zone_{}_duration"
KEY_ZONE_COVERAGE = "zone_{}_coverage"
KEY_PRESSURE_OR_IDLE = "pressure_or_idle_duration"
KEY_INTENSITY = "intensity"
KEY_STORED_SESSIONS = "stored_sessions"
KEY_QUALIFYING_TOTAL = "qualifying_sessions_total"
KEY_SESSIONS_TODAY = "sessions_today"
KEY_QUALIFYING_TODAY = "qualifying_sessions_today"
KEY_STREAK = "streak"
KEY_LAST_SYNC = "last_sync"
KEY_RSSI = "signal_strength"
KEY_SESSION_HISTORY = "session_history"

# Binary sensor keys.
KEY_LAST_SESSION_QUALIFYING = "last_session_qualifying"

# Button keys.
KEY_SYNC = "sync"

# Model names for hardware tuples documented in docs/02 section 2.
HW_MODEL_NAMES = {"060102": "Rev Smart"}
# Hardware tuples whose GATT protocol docs/02 verified. Other quip hardware
# gets the passive values only and is never connected to.
VERIFIED_SYNC_HW_MODELS = frozenset({"060102"})
# Home Assistant calls back only when an advert's payload changes. Every
# CACHE_CHECK_SECONDS the coordinator re-reads Home Assistant's advert cache
# (memory only), so a repeated payload still refreshes RSSI and can start an
# armed sync.
CACHE_CHECK_SECONDS = 5
