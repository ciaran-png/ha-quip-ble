"""Binary sensor for quip Smart toothbrushes."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import KEY_LAST_SESSION_QUALIFYING
from .coordinator import QuipConfigEntry
from .entity import QuipEntity

QUALIFYING_DESCRIPTION = BinarySensorEntityDescription(
    key=KEY_LAST_SESSION_QUALIFYING,
    translation_key=KEY_LAST_SESSION_QUALIFYING,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QuipConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the qualifying session binary sensor."""
    async_add_entities([QuipQualifyingSensor(entry.runtime_data, QUALIFYING_DESCRIPTION)])


class QuipQualifyingSensor(QuipEntity, BinarySensorEntity):
    """On when the latest synced session met the 2 minute goal (115 s or more)."""

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.values().get(KEY_LAST_SESSION_QUALIFYING)
