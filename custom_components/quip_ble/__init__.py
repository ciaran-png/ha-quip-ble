"""The quip Smart toothbrush integration.

Home Assistant imports stay inside the functions, so the pure modules
(parser, gatt, models, const) import on a machine without Home Assistant,
for the tests and tools/quip_ble_probe.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import QuipConfigEntry

PLATFORMS: list[str] = ["binary_sensor", "button", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: QuipConfigEntry) -> None:
    """Set up one brush. Restores from the Store; never connects here."""
    from homeassistant.helpers.storage import Store

    from .const import STORAGE_VERSION
    from .coordinator import QuipCoordinator, store_key
    from .services import async_setup_services

    store: Store = Store(hass, STORAGE_VERSION, store_key(entry.entry_id))
    coordinator = QuipCoordinator(hass, entry, store)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    # get_sessions reads the Store only, never the brush.
    async_setup_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start only after every platform has subscribed.
    entry.async_on_unload(coordinator.async_start())


async def async_unload_entry(hass: HomeAssistant, entry: QuipConfigEntry) -> None:
    """Unload a config entry. Home Assistant cancels the entry's background tasks."""
    from .services import async_remove_services

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    async_remove_services(hass, entry.entry_id)
    coordinator = entry.runtime_data
    # Stop the advert callback and timers first, so no advert can schedule a
    # delayed write during or after the final save. on_unload calls it again,
    # which is harmless.
    coordinator.async_stop()
    await coordinator.async_save()


async def async_remove_entry(hass: HomeAssistant, entry: QuipConfigEntry) -> None:
    """Delete the stored history when the entry is removed."""
    from homeassistant.helpers.storage import Store

    from .const import STORAGE_VERSION
    from .coordinator import store_key

    await Store(hass, STORAGE_VERSION, store_key(entry.entry_id)).async_remove()
