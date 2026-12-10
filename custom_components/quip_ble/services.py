"""The get_sessions action: the runs held in the Store, for charts and cards.

It answers from the Store only. It never connects to the brush or wakes it.
The request and the answer follow philips_sonicare_ble's get_sessions, so
toothbrush-card's week view can ask either integration the same way.

Registered with the first loaded entry rather than in async_setup: that
would need a module-level CONFIG_SCHEMA in __init__.py, and that module
keeps its Home Assistant imports inside functions (see its docstring).
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SERVICE_GET_SESSIONS
from .models import sessions_between

try:  # Home Assistant 2026.11 ships probatio, a drop-in for voluptuous.
    import probatio as vol
except ImportError:  # Older cores.
    import voluptuous as vol

ATTR_ENTRY_ID = "entry_id"
ATTR_ENTITY_ID = "entity_id"
ATTR_DEVICE_ID = "device_id"
ATTR_START = "start"
ATTR_END = "end"
ATTR_LIMIT = "limit"

GET_SESSIONS_SCHEMA = vol.Schema(
    {
        # One way to name the brush, or none when only one is set up.
        vol.Exclusive(ATTR_ENTRY_ID, "brush"): cv.string,
        vol.Exclusive(ATTR_ENTITY_ID, "brush"): cv.entity_id,
        vol.Exclusive(ATTR_DEVICE_ID, "brush"): cv.string,
        vol.Optional(ATTR_START): cv.datetime,
        vol.Optional(ATTR_END): cv.datetime,
        vol.Optional(ATTR_LIMIT): vol.All(vol.Coerce(int), vol.Range(min=1)),
    }
)


def _no_answer(status: str) -> dict[str, Any]:
    return {"status": status, "sessions": []}


@callback
def _named_entry_id(hass: HomeAssistant, data: dict[str, Any]) -> str | None:
    """The entry the call names through any of its ids, "" for an unknown one.

    None means the call names no brush at all.
    """
    if entity_id := data.get(ATTR_ENTITY_ID):
        entity = er.async_get(hass).async_get(entity_id)
        if entity is None or entity.platform != DOMAIN:
            return ""
        return entity.config_entry_id or ""
    if device_id := data.get(ATTR_DEVICE_ID):
        device = dr.async_get(hass).async_get(device_id)
        if device is None:
            return ""
        return getattr(device, "config_entry_id", None) or ""
    return data.get(ATTR_ENTRY_ID)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register get_sessions once, with the first entry that loads."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS):
        return

    async def async_get_sessions(call: ServiceCall) -> ServiceResponse:
        loaded = {e.entry_id: e for e in hass.config_entries.async_loaded_entries(DOMAIN)}
        entry_id = _named_entry_id(hass, call.data)
        if entry_id is None:
            if len(loaded) > 1:
                # Nothing names the brush and there is more than one: the
                # first one's sessions would pass for whichever was meant.
                return _no_answer("ambiguous")
            entry = next(iter(loaded.values()), None)
        else:
            # Never another brush in place of one not found.
            entry = loaded.get(entry_id)
        if entry is None:
            return _no_answer("no_device")
        start = call.data.get(ATTR_START)
        end = call.data.get(ATTR_END)
        return {
            "status": "ok",
            "entry_id": entry.entry_id,
            "sessions": sessions_between(
                entry.runtime_data.state,
                # Without a zone, the time is Home Assistant's own.
                dt_util.as_utc(start) if start else None,
                dt_util.as_utc(end) if end else None,
                call.data.get(ATTR_LIMIT),
            ),
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SESSIONS,
        async_get_sessions,
        schema=GET_SESSIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


@callback
def async_remove_services(hass: HomeAssistant, unloading_entry_id: str) -> None:
    """Remove get_sessions when the last loaded entry unloads."""
    if any(
        e.entry_id != unloading_entry_id
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
    ):
        return
    if hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS):
        hass.services.async_remove(DOMAIN, SERVICE_GET_SESSIONS)
