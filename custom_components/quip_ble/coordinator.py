"""Coordinator for one quip brush: passive adverts plus short event-driven syncs.

Why not ActiveBluetoothProcessorCoordinator: its processor entities report
unavailable whenever the device stops advertising (processor.available), and
this brush stops advertising about 30 s after each wake. Processor entities also
appear only after an advert, while these must exist at setup from the Store,
and the today counts and streak must change at local midnight with no advert.
So this coordinator registers its own passive callback, keeps a Store-backed
state, and borrows the "decide per advert whether to poll" idea from
ActiveBluetoothProcessorCoordinator.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date, datetime, timedelta
import logging
import struct
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .astor import AstorAdvertisement
from .const import (
    ASTOR_ENTITY_KEYS,
    ASTOR_HW_MODEL,
    AWAKE_MAX_AGE_SECONDS,
    CACHE_CHECK_SECONDS,
    CONF_ADDRESS,
    CONF_AUTO_SYNC,
    CONF_HW_MODEL,
    CONF_MIN_INTERVAL,
    CONNECT_MAX_ATTEMPTS,
    DEFAULT_AUTO_SYNC,
    DEFAULT_MIN_INTERVAL_SECONDS,
    DISCONNECT_TIMEOUT_SECONDS,
    DOMAIN,
    EVENT_BRUSH_RUN,
    FAILURE_BACKOFF_SECONDS,
    HISTORY_SIZE,
    MANUFACTURER,
    PENDING_MIN_SPACING_SECONDS,
    SYNC_SESSION_TIMEOUT_SECONDS,
    VERIFIED_SYNC_HW_MODELS,
)
from .gatt import fetch_snapshot
from .models import (
    QuipState,
    backoff_seconds,
    decode_manufacturer_data,
    event_data,
    hw_model_hex,
    model_name,
    sensor_values,
    should_auto_sync,
)
from .parser import QUIP_COMPANY_ID

_LOGGER = logging.getLogger(__name__)

type QuipConfigEntry = ConfigEntry[QuipCoordinator]

# Errors a sync can raise: link errors, timeouts, a non-zero brush status
# (RuntimeError), a CRC or length mismatch (ValueError) and short replies
# (struct.error, IndexError, EOFError).
SYNC_ERRORS = (
    BleakError,
    TimeoutError,
    RuntimeError,
    ValueError,
    IndexError,
    EOFError,
    struct.error,
    OSError,
)

# Delay before a debounced Store write after an advert.
ADVERT_SAVE_DELAY_SECONDS = 30


def store_key(entry_id: str) -> str:
    """Return the Store key for one config entry."""
    return f"{DOMAIN}.{entry_id}"


class QuipCoordinator:
    """Hold one brush's state and run its passive listener and syncs."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, store: Store) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store
        self.state = QuipState()
        assert entry.unique_id is not None
        self.unique_id: str = entry.unique_id
        self.rssi: int | None = None
        self.last_seen: float | None = None
        self.last_sync_error: str | None = None
        self._listeners: dict[Callable[[], None], Callable[[], None]] = {}
        self._sync_lock = asyncio.Lock()
        self._last_attempt: float | None = None
        self._sync_task: asyncio.Task | None = None
        # Consecutive failed connections. Spaces the next attempts out.
        self.failures = 0
        # Wall-clock time the back-off next allows an attempt. Stored once per
        # failure, so the Last sync attributes do not change on every read.
        self._next_attempt: datetime | None = None
        self._unsubs: list[CALLBACK_TYPE] = []

    # --- setup and persistence --------------------------------------------

    @property
    def address(self) -> str:
        return self.entry.data[CONF_ADDRESS]

    async def async_load(self) -> None:
        """Restore the state from the Store. Never touches the radio."""
        self.state = QuipState.from_store(await self.store.async_load())
        if self.is_astor and self.state.hw_model != ASTOR_HW_MODEL:
            # The Store write after an astor advert was lost.
            self.state.set_astor()

    def _data_to_store(self) -> dict[str, Any]:
        return self.state.to_store()

    async def async_save(self) -> None:
        try:
            await self.store.async_save(self._data_to_store())
        except WriteError as err:
            # Raised from Home Assistant 2027.1 on, logged there before. A sync
            # or an unload goes on without the write.
            _LOGGER.error("Could not save the state of %s: %s", self.entry.title, err)

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            # No Bluetooth connection here: the address can change, and the
            # device registry would keep every old one. The brush ID is stable.
            identifiers={(DOMAIN, self.unique_id)},
            manufacturer=MANUFACTURER,
            model=model_name(self.state.hw_model),
            model_id=self.state.hw_model,
            sw_version=self.state.firmware_version,
            name=self.entry.title,
        )

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start listening. Returns the stop callback (async_stop)."""
        self._unsubs = [
            bluetooth.async_register_callback(
                self.hass,
                self._async_handle_advert,
                BluetoothCallbackMatcher(manufacturer_id=QUIP_COMPANY_ID, connectable=False),
                BluetoothScanningMode.PASSIVE,
            ),
            bluetooth.async_register_callback(
                self.hass,
                self._async_handle_advert,
                BluetoothCallbackMatcher(manufacturer_id=QUIP_COMPANY_ID, connectable=True),
                BluetoothScanningMode.ACTIVE,
            ),
            async_track_time_change(
                self.hass, self._async_handle_midnight, hour=0, minute=0, second=1
            ),
            async_track_time_interval(
                self.hass, self._async_check_cache, timedelta(seconds=CACHE_CHECK_SECONDS)
            ),
        ]
        return self.async_stop

    @callback
    def async_stop(self) -> None:
        """Stop the advert callback and timers. Safe to call more than once."""
        unsubs, self._unsubs = self._unsubs, []
        for unsub in unsubs:
            unsub()

    # --- listeners ---------------------------------------------------------

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        @callback
        def remove() -> None:
            self._listeners.pop(remove, None)

        self._listeners[remove] = update_callback
        return remove

    @callback
    def async_update_listeners(self) -> None:
        for update_callback in list(self._listeners.values()):
            update_callback()

    @callback
    def _async_check_cache(self, _now: datetime | None = None) -> None:
        """Feed a newer (or still-fresh unsynced) cached advert through the handler.

        Reads Home Assistant's memory only. It never scans or connects by
        itself; the handler applies the same freshness and spacing rules.
        """
        info = bluetooth.async_last_service_info(
            self.hass, self.address, connectable=True
        ) or bluetooth.async_last_service_info(self.hass, self.address, connectable=False)
        if info is None:
            return
        is_newer = self.last_seen is None or info.time > self.last_seen
        needs_retry = (
            (
                self.state.sync_pending
                or not self.state.has_synced
                or self.state.activations != self.state.synced_activations
            )
            and (bluetooth.MONOTONIC_TIME() - info.time) <= AWAKE_MAX_AGE_SECONDS
        )
        if not is_newer and not needs_retry:
            return
        self._async_handle_advert(info, BluetoothChange.ADVERTISEMENT)

    @callback
    def _async_handle_midnight(self, _now: datetime) -> None:
        """Roll the today counts and the streak over at local midnight."""
        self.async_update_listeners()

    # --- values --------------------------------------------------------------

    def today(self) -> date:
        return dt_util.now().date()

    def values(self) -> dict[str, Any]:
        return sensor_values(self.state, today=self.today(), rssi=self.rssi)

    @property
    def options(self) -> dict[str, Any]:
        return {
            CONF_AUTO_SYNC: self.entry.options.get(CONF_AUTO_SYNC, DEFAULT_AUTO_SYNC),
            CONF_MIN_INTERVAL: float(
                self.entry.options.get(CONF_MIN_INTERVAL, DEFAULT_MIN_INTERVAL_SECONDS)
            ),
        }

    @property
    def sync_supported(self) -> bool:
        """True only for hardware whose GATT protocol docs/02 verified."""
        return self.state.hw_model in VERIFIED_SYNC_HW_MODELS

    @property
    def is_astor(self) -> bool:
        """True once the entry is settled as the older brush.

        Kept in the config entry, which stays in memory across a reload. A
        Store write can fail or be put off without an error reaching us.
        """
        return self.entry.data.get(CONF_HW_MODEL) == ASTOR_HW_MODEL

    def supports_entity(self, key: str) -> bool:
        """False for an entity this brush model can never fill in."""
        return not self.is_astor or key in ASTOR_ENTITY_KEYS

    @callback
    def async_remove_unsupported_entities(self) -> None:
        """Drop registry entries made before the brush model was known."""
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
            if not self.supports_entity(entity.unique_id.removeprefix(f"{self.unique_id}-")):
                registry.async_remove(entity.entity_id)

    @property
    def sync_running(self) -> bool:
        return self._sync_lock.locked() or (
            self._sync_task is not None and not self._sync_task.done()
        )

    # --- adverts -------------------------------------------------------------

    @callback
    def _async_handle_advert(
        self, service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        adv = decode_manufacturer_data(service_info.manufacturer_data)
        if adv is None or adv.brush_uuid != self.unique_id:
            return
        adv, settles_astor = self.state.read_advertisement(
            service_info.manufacturer_data, is_astor=self.is_astor
        )
        if adv is None:
            return
        if service_info.address != self.address:
            # The brush was heard under a new address. Keep the entry current
            # so the next connection uses it.
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_ADDRESS: service_info.address}
            )
        before = (self.state.hw_model, self.state.firmware_version)
        if isinstance(adv, AstorAdvertisement):
            self.state.apply_astor_advertisement(adv)
        else:
            self.state.apply_advertisement(
                adv, hw_model_hex(service_info.manufacturer_data)
            )
        if (self.state.hw_model, self.state.firmware_version) != before:
            self._async_update_device()
        self.rssi = service_info.rssi
        self.last_seen = service_info.time
        self.async_update_listeners()
        self.store.async_delay_save(self._data_to_store, ADVERT_SAVE_DELAY_SECONDS)

        if settles_astor:
            # The entities were set up before the model was known. Set up again
            # with the ones it has. The entry data keeps this to one reload.
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_HW_MODEL: ASTOR_HW_MODEL}
            )
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
        if not self.sync_supported:
            return
        now = bluetooth.MONOTONIC_TIME()
        opts = self.options
        if should_auto_sync(
            auto_sync=opts[CONF_AUTO_SYNC],
            sync_pending=self.state.sync_pending,
            has_synced=self.state.has_synced,
            activations=adv.lifetime_motor_activations,
            synced_activations=self.state.synced_activations,
            now=now,
            last_attempt=self._last_attempt,
            min_interval=opts[CONF_MIN_INTERVAL],
            pending_spacing=PENDING_MIN_SPACING_SECONDS,
            advert_age=now - service_info.time,
            awake_max_age=AWAKE_MAX_AGE_SECONDS,
            busy=self.sync_running or self.hass.is_stopping,
            backoff=backoff_seconds(self.failures, FAILURE_BACKOFF_SECONDS),
        ):
            if (
                bluetooth.async_ble_device_from_address(
                    self.hass, self.address, connectable=True
                )
                is None
            ):
                # Passive-only scanner heard the wake before any connectable
                # proxy. Arm sync_pending WITHOUT stamping _last_attempt so the
                # connectable proxy's advert 1 s later is not throttled.
                self.last_sync_error = "no_connectable_scanner"
                self.state.sync_pending = True
                self.async_update_listeners()
                _LOGGER.debug(
                    "Auto-sync armed for %s (act=%s): waiting for connectable scanner",
                    self.entry.title,
                    adv.lifetime_motor_activations,
                )
                return
            self._last_attempt = now
            _LOGGER.debug(
                "Starting auto-sync for %s (act=%s, synced=%s, rssi=%s)",
                self.entry.title,
                adv.lifetime_motor_activations,
                self.state.synced_activations,
                service_info.rssi,
            )
            self._sync_task = self.entry.async_create_background_task(
                self.hass, self.async_sync(), f"{DOMAIN} sync {self.entry.title}"
            )

    # --- syncing -------------------------------------------------------------

    @property
    def next_attempt(self) -> datetime | None:
        """Earliest time the back-off allows another attempt, or None."""
        return self._next_attempt if self.failures > 0 else None

    def brush_awake(self) -> bool:
        """Return True when the newest advert is recent enough to connect."""
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=False)
        if info is None:
            return False
        return bluetooth.MONOTONIC_TIME() - info.time <= AWAKE_MAX_AGE_SECONDS

    async def async_request_sync(self) -> str:
        """Handle the Sync button.

        Returns "unsupported", "running", "queued", "synced" or "failed". If
        the brush is awake, sync now. If it is asleep, arm a sync for its next
        wake without connecting. A failed attempt also stays armed.
        """
        if not self.sync_supported:
            return "unsupported"
        if self.sync_running:
            return "running"
        # A press is the user's own retry, so it clears the back-off.
        self.failures = 0
        self._next_attempt = None
        if not self.brush_awake():
            self.state.sync_pending = True
            await self.async_save()
            self.async_update_listeners()
            return "queued"
        self._last_attempt = bluetooth.MONOTONIC_TIME()
        if await self.async_sync():
            return "synced"
        self.state.sync_pending = True
        await self.async_save()
        self.async_update_listeners()
        return "failed"

    async def async_sync(self) -> bool:
        """Connect once, pull new runs, disconnect. Return True on success.

        One connection at a time (lock), capped in time, and always closed in
        the finally block. The cursor and counters change only on success.
        """
        if self._sync_lock.locked():
            return False
        async with self._sync_lock:
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                self.last_sync_error = "no_connectable_scanner"
                self.state.sync_pending = True
                self.async_update_listeners()
                return False
            activations = self.state.activations
            client = None
            try:
                # bleak-retry-connector bounds the connect itself. It returns
                # a client only once connected, so the finally below always
                # has something to close.
                client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self.entry.title,
                    max_attempts=CONNECT_MAX_ATTEMPTS,
                )
                async with asyncio.timeout(SYNC_SESSION_TIMEOUT_SECONDS):
                    snapshot = await fetch_snapshot(
                        client,
                        self.state.cursor,
                        HISTORY_SIZE,
                        initial=not self.state.has_synced,
                        known_at_cursor=self.state.start_timestamp_of(self.state.cursor),
                        newest_known_ts=self.state.newest_start_timestamp(),
                    )
            except SYNC_ERRORS as err:
                self.failures += 1
                self._next_attempt = dt_util.utcnow() + timedelta(
                    seconds=backoff_seconds(self.failures, FAILURE_BACKOFF_SECONDS)
                )
                self.last_sync_error = type(err).__name__
                _LOGGER.debug("Sync with %s failed: %s", self.entry.title, type(err).__name__)
                self.async_update_listeners()
                return False
            finally:
                if client is not None:
                    try:
                        async with asyncio.timeout(DISCONNECT_TIMEOUT_SECONDS):
                            await client.disconnect()
                    except (BleakError, TimeoutError, OSError):
                        _LOGGER.debug("Disconnect after sync failed for %s", self.entry.title)

            initial = not self.state.has_synced
            new_runs = self.state.apply_sync(
                runs=snapshot.new_runs,
                stored_run_count=snapshot.status.stored_run_count,
                battery_percent=snapshot.battery_percent,
                intensity=snapshot.status.intensity,
                firmware_version=snapshot.status.firmware_version,
                activations=activations,
                synced_at=dt_util.utcnow(),
                tz=dt_util.get_default_time_zone(),
                fetched_through=snapshot.fetched_through,
                more_pending=snapshot.more_pending,
            )
            self.failures = 0
            self._next_attempt = None
            self.last_sync_error = None
            await self.async_save()
            self._async_update_device()
            device_id = self._device_id()
            for run in new_runs:
                data = event_data(run, initial_sync=initial)
                data["entry_id"] = self.entry.entry_id
                data["device_id"] = device_id
                data["name"] = self.entry.title
                self.hass.bus.async_fire(EVENT_BRUSH_RUN, data)
            self.async_update_listeners()
            _LOGGER.debug("Synced %s: %d new runs", self.entry.title, len(new_runs))
            return True

    def _device_id(self) -> str | None:
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self.unique_id), self.entry.entry_id
        )
        return device.id if device else None

    @callback
    def _async_update_device(self) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, self.unique_id), self.entry.entry_id
        )
        if device is None:
            return
        changes = {
            "sw_version": self.state.firmware_version,
            "model": model_name(self.state.hw_model),
            "model_id": self.state.hw_model,
        }
        changes = {k: v for k, v in changes.items() if getattr(device, k, None) != v}
        if changes:
            registry.async_update_device(device.id, **changes)
