"""Sync button for quip Smart toothbrushes.

docs/02 verifies no command that buzzes the brush, so the button only syncs.
The commands it sends (get time, set time, get status, get battery, fetch
runs) are the ones docs/02 lists. docs/02 notes the battery read is silent.
"""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, KEY_SYNC
from .coordinator import QuipConfigEntry
from .entity import QuipEntity

_LOGGER = logging.getLogger(__name__)

SYNC_DESCRIPTION = ButtonEntityDescription(key=KEY_SYNC, translation_key=KEY_SYNC)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QuipConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Sync button."""
    async_add_entities([QuipSyncButton(entry.runtime_data, SYNC_DESCRIPTION)])


class QuipSyncButton(QuipEntity, ButtonEntity):
    """Sync now if the brush is awake, or on its next wake if it is asleep."""

    async def async_press(self) -> None:
        result = await self.coordinator.async_request_sync()
        if result == "queued":
            _LOGGER.info(
                "%s is asleep. The sync runs the next time it wakes", self.coordinator.entry.title
            )
        elif result == "unsupported":
            raise HomeAssistantError(
                "Syncing is only verified on the quip Rev Smart. This brush shows passive values only.",
                translation_domain=DOMAIN,
                translation_key="sync_not_verified",
            )
        elif result == "failed":
            raise HomeAssistantError(
                "Could not sync with the brush. It will sync the next time it wakes.",
                translation_domain=DOMAIN,
                translation_key="sync_failed",
            )
