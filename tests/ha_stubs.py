"""Light stand-ins for the Home Assistant modules this integration imports.

The test machine has no Home Assistant install. install() puts small fake
modules into sys.modules so the integration modules import and their own
logic can be exercised. The fakes copy the 2026.11 call signatures the
integration relies on; they do not reproduce Home Assistant behaviour beyond
that. tests/test_real_ha.py checks the same modules against a real core when
QUIP_HA_PYTHON is set.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime, tzinfo
import enum
import json
import sys
import time
import types
from collections.abc import Callable
from typing import Any, Generic, TypeVar

_T = TypeVar("_T")

_INSTALLED = False


def _module(name: str, **attrs: Any) -> types.ModuleType:
    mod = sys.modules.get(name)
    if mod is None or not getattr(mod, "__ha_stub__", False):
        mod = types.ModuleType(name)
        mod.__ha_stub__ = True
        mod.__path__ = []  # allow submodules
        sys.modules[name] = mod
    for key, value in attrs.items():
        setattr(mod, key, value)
    parent, _, child = name.rpartition(".")
    if parent:
        setattr(sys.modules[parent], child, mod)
    return mod


# --- const -------------------------------------------------------------------


class Platform(enum.StrEnum):
    BINARY_SENSOR = "binary_sensor"
    BUTTON = "button"
    SENSOR = "sensor"


class EntityCategory(enum.StrEnum):
    CONFIG = "config"
    DIAGNOSTIC = "diagnostic"


class UnitOfTime(enum.StrEnum):
    SECONDS = "s"
    DAYS = "d"


# --- core / exceptions -------------------------------------------------------


class HomeAssistant:
    """Marker class. Tests use FakeHass instances."""


def callback(func: Callable) -> Callable:
    return func


class HomeAssistantError(Exception):
    def __init__(
        self,
        *args: Any,
        translation_domain: str | None = None,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
    ) -> None:
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class AbortFlow(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- config entries ----------------------------------------------------------


class ConfigEntry(Generic[_T]):
    def __init__(
        self,
        *,
        data: dict[str, Any],
        unique_id: str | None = None,
        title: str = "quip Rev Smart EE01",
        options: dict[str, Any] | None = None,
        entry_id: str = "entry1",
        domain: str = "quip_ble",
    ) -> None:
        self.data = dict(data)
        self.unique_id = unique_id
        self.title = title
        self.options = dict(options or {})
        self.entry_id = entry_id
        self.domain = domain
        self.runtime_data: Any = None
        self.unload_callbacks: list[Callable] = []
        self.background_tasks: list[asyncio.Task] = []

    def async_on_unload(self, func: Callable) -> None:
        self.unload_callbacks.append(func)

    def async_create_background_task(
        self, hass: Any, target: Any, name: str, eager_start: bool = True
    ) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(target, name=name)
        self.background_tasks.append(task)
        return task


class _FlowBase:
    hass: Any = None

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema: Any = None,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
            "description_placeholders": description_placeholders,
        }

    def async_abort(self, *, reason: str) -> dict[str, Any]:
        return {"type": "abort", "reason": reason}


class ConfigFlow(_FlowBase):
    handler_domain: str | None = None

    def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if domain is not None:
            cls.handler_domain = domain

    @property
    def context(self) -> dict[str, Any]:
        if not hasattr(self, "_ctx"):
            self._ctx: dict[str, Any] = {}
        return self._ctx

    @property
    def unique_id(self) -> str | None:
        return self.context.get("unique_id")

    async def async_set_unique_id(
        self, unique_id: str | None = None, *, raise_on_progress: bool = True
    ) -> None:
        self.context["unique_id"] = unique_id

    def _abort_if_unique_id_configured(
        self, updates: dict[str, Any] | None = None, **_: Any
    ) -> None:
        for entry in self.hass.config_entries.async_entries(self.handler_domain):
            if entry.unique_id == self.unique_id:
                if updates:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, **updates}
                    )
                raise AbortFlow("already_configured")

    def _async_current_ids(self, include_ignore: bool = True) -> set[str | None]:
        return {e.unique_id for e in self.hass.config_entries.async_entries(self.handler_domain)}

    def _set_confirm_only(self) -> None:
        self.context["confirm_only"] = True

    def async_create_entry(
        self,
        *,
        title: str,
        data: dict[str, Any],
        description: str | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return {"type": "create_entry", "title": title, "data": data}


class OptionsFlow(_FlowBase):
    config_entry: Any = None

    def async_create_entry(self, *, data: dict[str, Any]) -> dict[str, Any]:
        return {"type": "create_entry", "data": data}


# --- helpers -----------------------------------------------------------------


@dataclasses.dataclass(kw_only=True)
class DeviceInfo:
    connections: set[tuple[str, str]] | None = None
    identifiers: set[tuple[str, str]] | None = None
    manufacturer: str | None = None
    model: str | None = None
    model_id: str | None = None
    sw_version: str | None = None
    name: str | None = None


@dataclasses.dataclass
class DeviceEntry:
    id: str
    identifiers: set[tuple[str, str]]
    sw_version: str | None = None
    model: str | None = None
    model_id: str | None = None
    config_entry_id: str = "entry1"


class FakeDeviceRegistry:
    def __init__(self) -> None:
        self.devices: dict[str, DeviceEntry] = {}

    # async_get_device is deprecated in 2026.11.3 (breaks in 2027.8.0), so the
    # stand-in does not offer it: a call to it fails the suite.
    def async_get_device_by_identifier(
        self, identifier: tuple[str, str], config_entry_id: str
    ) -> DeviceEntry | None:
        for device in self.devices.values():
            if identifier in device.identifiers and device.config_entry_id == config_entry_id:
                return device
        return None

    def async_update_device(self, device_id: str, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self.devices[device_id], key, value)


def device_registry_async_get(hass: Any) -> FakeDeviceRegistry:
    return hass.device_registry


class NumberSelectorMode(enum.StrEnum):
    BOX = "box"
    SLIDER = "slider"


@dataclasses.dataclass(kw_only=True)
class NumberSelectorConfig:
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit_of_measurement: str | None = None
    mode: NumberSelectorMode = NumberSelectorMode.SLIDER


class NumberSelector:
    def __init__(self, config: NumberSelectorConfig | None = None) -> None:
        self.config = config

    def __call__(self, value: Any) -> float:
        value = float(value)
        if self.config and self.config.min is not None and value < self.config.min:
            raise ValueError("below min")
        if self.config and self.config.max is not None and value > self.config.max:
            raise ValueError("above max")
        return value


class BooleanSelector:
    def __init__(self, config: Any = None) -> None:
        self.config = config

    def __call__(self, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("expected bool")
        return value


def async_track_time_interval(hass: Any, action: Callable, interval: Any) -> Callable:
    hass.interval_trackers.append((action, interval))
    return lambda: hass.interval_trackers.remove((action, interval))


def async_track_time_change(hass: Any, action: Callable, **when: Any) -> Callable:
    hass.time_trackers.append((action, when))
    return lambda: hass.time_trackers.remove((action, when))


# Shared in-memory storage, so a "restart" can load what was saved.
FAKE_STORAGE: dict[str, Any] = {}


class Store(Generic[_T]):
    def __init__(self, hass: Any, version: int, key: str, private: bool = False, **_: Any) -> None:
        self.hass = hass
        self.version = version
        self.key = key
        self.saves = 0
        self.delayed: list[tuple[Callable, float]] = []

    async def async_load(self) -> Any:
        raw = FAKE_STORAGE.get(self.key)
        return None if raw is None else json.loads(raw)["data"]

    async def async_save(self, data: Any) -> None:
        # JSON round trip, as the real Store writes JSON.
        FAKE_STORAGE[self.key] = json.dumps({"version": self.version, "data": data})
        self.saves += 1

    def async_delay_save(self, data_func: Callable[[], Any], delay: float = 0) -> None:
        self.delayed.append((data_func, delay))

    async def async_flush(self) -> None:
        while self.delayed:
            func, _ = self.delayed.pop(0)
            await self.async_save(func())

    async def async_remove(self) -> None:
        FAKE_STORAGE.pop(self.key, None)


# dt_util: tests set NOW and TZ.
class _DtState:
    tz: tzinfo = UTC
    now: datetime | None = None


DT = _DtState()


def dt_now(time_zone: tzinfo | None = None) -> datetime:
    current = DT.now or datetime.now(UTC)
    return current.astimezone(time_zone or DT.tz)


def dt_utcnow() -> datetime:
    return (DT.now or datetime.now(UTC)).astimezone(UTC)


def dt_get_default_time_zone() -> tzinfo:
    return DT.tz


# --- entity descriptions and entities ----------------------------------------


@dataclasses.dataclass(frozen=True, kw_only=True)
class EntityDescription:
    key: str
    translation_key: str | None = None
    device_class: Any = None
    entity_category: Any = None
    entity_registry_enabled_default: bool = True
    name: Any = None


@dataclasses.dataclass(frozen=True, kw_only=True)
class SensorEntityDescription(EntityDescription):
    native_unit_of_measurement: str | None = None
    state_class: Any = None
    options: list[str] | None = None


@dataclasses.dataclass(frozen=True, kw_only=True)
class BinarySensorEntityDescription(EntityDescription):
    pass


@dataclasses.dataclass(frozen=True, kw_only=True)
class ButtonEntityDescription(EntityDescription):
    pass


class SensorDeviceClass(enum.StrEnum):
    BATTERY = "battery"
    DURATION = "duration"
    SIGNAL_STRENGTH = "signal_strength"
    TIMESTAMP = "timestamp"


class SensorStateClass(enum.StrEnum):
    MEASUREMENT = "measurement"
    TOTAL = "total"
    TOTAL_INCREASING = "total_increasing"


class Entity:
    hass: Any = None
    entity_description: Any = None
    _attr_has_entity_name = False
    _attr_should_poll = True
    _attr_unique_id: str | None = None
    _attr_device_info: Any = None
    _unrecorded_attributes: frozenset[str] = frozenset()

    @property
    def unique_id(self) -> str | None:
        return self._attr_unique_id

    @property
    def device_info(self) -> Any:
        return self._attr_device_info

    def async_on_remove(self, func: Callable) -> None:
        if not hasattr(self, "_on_remove"):
            self._on_remove: list[Callable] = []
        self._on_remove.append(func)

    def async_write_ha_state(self) -> None:
        self.writes = getattr(self, "writes", 0) + 1

    async def async_added_to_hass(self) -> None:
        return None


class SensorEntity(Entity):
    pass


class BinarySensorEntity(Entity):
    pass


class ButtonEntity(Entity):
    pass


# --- bluetooth ---------------------------------------------------------------


class BluetoothScanningMode(enum.Enum):
    PASSIVE = "passive"
    ACTIVE = "active"


class BluetoothChange(enum.Enum):
    ADVERTISEMENT = "advertisement"


class BluetoothServiceInfoBleak:
    def __init__(
        self,
        *,
        address: str,
        manufacturer_data: dict[int, bytes],
        rssi: int = -60,
        source: str = "proxy-a",
        name: str = "nimble",
        connectable: bool = True,
        time: float | None = None,
    ) -> None:
        self.time = monotonic() if time is None else time
        self.address = address
        self.manufacturer_data = manufacturer_data
        self.rssi = rssi
        self.source = source
        self.name = name
        self.connectable = connectable


class _Clock:
    value: float | None = None


CLOCK = _Clock()


def monotonic() -> float:
    return time.monotonic() if CLOCK.value is None else CLOCK.value


def BluetoothCallbackMatcher(**kwargs: Any) -> dict[str, Any]:  # noqa: N802
    return dict(kwargs)


def _not_patched(*_: Any, **__: Any) -> Any:
    raise AssertionError("bluetooth API called without a test patch")


def async_register_callback(hass: Any, cb: Callable, matcher: Any, mode: Any, **_: Any) -> Callable:
    hass.bt_callbacks.append((cb, matcher, mode))
    return lambda: hass.bt_callbacks.remove((cb, matcher, mode))


# --- install -----------------------------------------------------------------


def install() -> None:
    """Install the fake modules. Safe to call more than once."""
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True

    _module("homeassistant")
    _module(
        "homeassistant.const",
        Platform=Platform,
        EntityCategory=EntityCategory,
        UnitOfTime=UnitOfTime,
        PERCENTAGE="%",
        SIGNAL_STRENGTH_DECIBELS_MILLIWATT="dBm",
    )
    _module(
        "homeassistant.core",
        HomeAssistant=HomeAssistant,
        callback=callback,
        CALLBACK_TYPE=Callable[[], None],
    )
    _module("homeassistant.exceptions", HomeAssistantError=HomeAssistantError)
    _module("homeassistant.data_entry_flow", AbortFlow=AbortFlow)
    _module(
        "homeassistant.config_entries",
        ConfigEntry=ConfigEntry,
        ConfigFlow=ConfigFlow,
        ConfigFlowResult=dict,
        OptionsFlow=OptionsFlow,
    )
    _module("homeassistant.helpers")
    _module(
        "homeassistant.helpers.device_registry",
        CONNECTION_BLUETOOTH="bluetooth",
        DeviceInfo=DeviceInfo,
        async_get=device_registry_async_get,
    )
    _module("homeassistant.helpers.entity", Entity=Entity, EntityDescription=EntityDescription)
    _module("homeassistant.helpers.entity_platform", AddConfigEntryEntitiesCallback=Callable)
    _module(
        "homeassistant.helpers.event",
        async_track_time_change=async_track_time_change,
        async_track_time_interval=async_track_time_interval,
    )
    _module("homeassistant.helpers.storage", Store=Store)
    _module(
        "homeassistant.helpers.selector",
        BooleanSelector=BooleanSelector,
        NumberSelector=NumberSelector,
        NumberSelectorConfig=NumberSelectorConfig,
        NumberSelectorMode=NumberSelectorMode,
    )
    _module("homeassistant.util")
    _module(
        "homeassistant.util.dt",
        now=dt_now,
        utcnow=dt_utcnow,
        get_default_time_zone=dt_get_default_time_zone,
    )
    _module("homeassistant.components")
    _module(
        "homeassistant.components.bluetooth",
        BluetoothScanningMode=BluetoothScanningMode,
        BluetoothServiceInfoBleak=BluetoothServiceInfoBleak,
        BluetoothCallbackMatcher=BluetoothCallbackMatcher,
        BluetoothChange=BluetoothChange,
        MONOTONIC_TIME=monotonic,
        async_register_callback=async_register_callback,
        async_ble_device_from_address=_not_patched,
        async_discovered_service_info=_not_patched,
        async_last_service_info=_not_patched,
    )
    _module(
        "homeassistant.components.sensor",
        SensorDeviceClass=SensorDeviceClass,
        SensorEntity=SensorEntity,
        SensorEntityDescription=SensorEntityDescription,
        SensorStateClass=SensorStateClass,
    )
    _module(
        "homeassistant.components.binary_sensor",
        BinarySensorEntity=BinarySensorEntity,
        BinarySensorEntityDescription=BinarySensorEntityDescription,
    )
    _module(
        "homeassistant.components.button",
        ButtonEntity=ButtonEntity,
        ButtonEntityDescription=ButtonEntityDescription,
    )

    if "bleak_retry_connector" not in sys.modules:
        try:
            import bleak_retry_connector  # noqa: F401
        except ImportError:

            class BleakClientWithServiceCache:
                pass

            _module(
                "bleak_retry_connector",
                BleakClientWithServiceCache=BleakClientWithServiceCache,
                establish_connection=_not_patched,
            )

    if "probatio" not in sys.modules:
        try:
            import probatio  # noqa: F401
        except ImportError:
            import voluptuous

            sys.modules["probatio"] = voluptuous


class FakeConfigEntries:
    def __init__(self, entries: list[ConfigEntry] | None = None) -> None:
        self.entries = list(entries or [])
        self.forwarded: list[tuple[Any, list]] = []

    def async_entries(self, domain: str | None = None) -> list[ConfigEntry]:
        return list(self.entries)

    def async_update_entry(self, entry: ConfigEntry, *, data: dict[str, Any]) -> bool:
        entry.data = dict(data)
        return True

    async def async_forward_entry_setups(self, entry: ConfigEntry, platforms: list) -> None:
        self.forwarded.append((entry, list(platforms)))

    async def async_unload_platforms_or_raise(self, entry: ConfigEntry, platforms: list) -> None:
        self.forwarded = [f for f in self.forwarded if f[0] is not entry]


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, dict(event_data or {})))


class FakeHass:
    def __init__(self, entries: list[ConfigEntry] | None = None) -> None:
        self.config_entries = FakeConfigEntries(entries)
        self.bus = FakeBus()
        self.device_registry = FakeDeviceRegistry()
        self.time_trackers: list[tuple[Callable, dict]] = []
        self.interval_trackers: list[tuple[Callable, Any]] = []
        self.bt_callbacks: list[tuple[Callable, Any, Any]] = []
        self.is_stopping = False
