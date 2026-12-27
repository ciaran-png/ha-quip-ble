"""Base entity for quip_ble."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription

from .coordinator import QuipCoordinator


class QuipEntity(Entity):
    """An entity that reads from the coordinator's stored state.

    Values come from the Store as well as from adverts, so they stay
    available while the brush sleeps. Home Assistant writes the state when
    the coordinator calls its listeners.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: QuipCoordinator, description: EntityDescription) -> None:
        self.coordinator = coordinator
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.unique_id}-{description.key}"
        self._attr_device_info = coordinator.device_info

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.coordinator.async_add_listener(self._handle_update))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        # Nothing here depends on the entity ID. Defining this lets Home
        # Assistant rename the entity without removing and adding it again.
        super().async_entity_id_changed(old_entity_id)

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()
