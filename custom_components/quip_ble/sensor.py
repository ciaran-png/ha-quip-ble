"""Sensors for quip Smart toothbrushes."""

from __future__ import annotations

from collections.abc import Callable
import dataclasses
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    KEY_BATTERY,
    KEY_INTENSITY,
    KEY_LAST_SESSION,
    KEY_LAST_SESSION_DURATION,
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
    ZONE_COUNT,
)
from .coordinator import QuipConfigEntry, QuipCoordinator
from .entity import QuipEntity
from .models import last_session_attributes, session_history_attributes


@dataclasses.dataclass(frozen=True, kw_only=True)
class QuipSensorEntityDescription(SensorEntityDescription):
    """Sensor description with an optional attributes builder."""

    attrs_fn: Callable[[QuipCoordinator], dict[str, Any]] | None = None


def _last_sync_attrs(coordinator: QuipCoordinator) -> dict[str, Any]:
    next_attempt = coordinator.next_attempt
    return {
        "sync_pending": coordinator.state.sync_pending,
        "last_error": coordinator.last_sync_error,
        "cursor": coordinator.state.cursor,
        "consecutive_failures": coordinator.failures,
        "next_attempt": next_attempt.isoformat() if next_attempt else None,
    }


def _duration(key: str, translation_key: str | None = None) -> QuipSensorEntityDescription:
    return QuipSensorEntityDescription(
        key=key,
        translation_key=translation_key or key,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
    )


def _coverage(key: str) -> QuipSensorEntityDescription:
    return QuipSensorEntityDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    )


def _count(key: str, state_class: SensorStateClass) -> QuipSensorEntityDescription:
    return QuipSensorEntityDescription(key=key, translation_key=key, state_class=state_class)


# Order matters for toothbrush-card's generic fallback, which takes the first
# duration-class entity it finds as its "duration": Last session duration is
# created first.
SENSOR_DESCRIPTIONS: tuple[QuipSensorEntityDescription, ...] = (
    _duration(KEY_LAST_SESSION_DURATION),
    QuipSensorEntityDescription(
        key=KEY_LAST_SESSION,
        translation_key=KEY_LAST_SESSION,
        device_class=SensorDeviceClass.TIMESTAMP,
        attrs_fn=lambda c: last_session_attributes(c.state),
    ),
    QuipSensorEntityDescription(
        key=KEY_BATTERY,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    *(_duration(KEY_ZONE_DURATION.format(i + 1)) for i in range(ZONE_COUNT)),
    *(_coverage(KEY_ZONE_COVERAGE.format(i + 1)) for i in range(ZONE_COUNT)),
    _duration(KEY_PRESSURE_OR_IDLE),
    QuipSensorEntityDescription(key=KEY_INTENSITY, translation_key=KEY_INTENSITY),
    _count(KEY_SESSIONS_TODAY, SensorStateClass.MEASUREMENT),
    _count(KEY_QUALIFYING_TODAY, SensorStateClass.MEASUREMENT),
    QuipSensorEntityDescription(
        key=KEY_STREAK,
        translation_key=KEY_STREAK,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    _count(KEY_QUALIFYING_TOTAL, SensorStateClass.TOTAL_INCREASING),
        # A gauge: it drops when the brush memory is cleared.
    _count(KEY_STORED_SESSIONS, SensorStateClass.MEASUREMENT),
    _count(KEY_MOTOR_ACTIVATIONS, SensorStateClass.TOTAL_INCREASING),
    # How many stored runs have a start, with the newest of them listed, in
    # the shape philips_sonicare_ble's Session history sensor has.
    # toothbrush-card finds it by translation key, reloads its week when the
    # count changes, and cannot see it while disabled, so it stays enabled.
    QuipSensorEntityDescription(
        key=KEY_SESSION_HISTORY,
        translation_key=KEY_SESSION_HISTORY,
        icon="mdi:history",
        attrs_fn=lambda c: session_history_attributes(c.state),
    ),
    QuipSensorEntityDescription(
        key=KEY_LAST_SYNC,
        translation_key=KEY_LAST_SYNC,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        attrs_fn=_last_sync_attrs,
    ),
    QuipSensorEntityDescription(
        key=KEY_RSSI,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Changes on every advert while the brush is awake. Off by default,
        # as in Home Assistant's own Bluetooth integrations.
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QuipConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors. They restore from the Store without connecting."""
    coordinator = entry.runtime_data
    async_add_entities(QuipSensor(coordinator, d) for d in SENSOR_DESCRIPTIONS)


class QuipSensor(QuipEntity, SensorEntity):
    """A quip sensor."""

    entity_description: QuipSensorEntityDescription
    # The 30-run lists are for live dashboards. Keep them out of the recorder.
    _unrecorded_attributes = frozenset({"history", "sessions"})

    @property
    def native_value(self) -> Any:
        return self.coordinator.values().get(self.entity_description.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
