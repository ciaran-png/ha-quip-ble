"""Config flow for quip Smart toothbrushes.

docs/02: the brush needs no password and no bonding, so the flow only picks
a brush. Entries are keyed by the brush_uuid from the advert, so a brush
heard under different addresses maps to one entry.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_ADDRESS,
    CONF_AUTO_SYNC,
    CONF_MIN_INTERVAL,
    DEFAULT_AUTO_SYNC,
    DEFAULT_MIN_INTERVAL_SECONDS,
    DOMAIN,
    MIN_INTERVAL_LOWER_SECONDS,
    MIN_INTERVAL_UPPER_SECONDS,
)
from .models import brush_title, decode_manufacturer_data, hw_model_hex

try:  # Home Assistant 2026.11 ships probatio, a drop-in for voluptuous.
    import probatio as vol
except ImportError:  # Older cores.
    import voluptuous as vol


def _title(info: BluetoothServiceInfoBleak) -> str | None:
    adv = decode_manufacturer_data(info.manufacturer_data)
    if adv is None:
        return None
    return brush_title(adv, hw_model_hex(info.manufacturer_data))


class QuipConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for quip Smart toothbrushes."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return QuipOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a brush found by Bluetooth discovery."""
        adv = decode_manufacturer_data(discovery_info.manufacturer_data)
        if adv is None:
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(adv.brush_uuid)
        self._abort_if_unique_id_configured(updates={CONF_ADDRESS: discovery_info.address})
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info) or ""}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered brush."""
        assert self._discovery_info is not None
        title = _title(self._discovery_info) or "quip"
        if user_input is not None:
            return self._create_entry(self._discovery_info)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm", description_placeholders={"name": title}
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a brush that Home Assistant has heard."""
        if user_input is not None:
            brush_uuid = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(brush_uuid, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create_entry(self._discovered[brush_uuid])

        current_ids = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, False):
            adv = decode_manufacturer_data(info.manufacturer_data)
            if adv is None or adv.brush_uuid in current_ids:
                continue
            self._discovered.setdefault(adv.brush_uuid, info)

        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        choices = {key: _title(info) or key for key, info in self._discovered.items()}
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(choices)}),
        )

    @callback
    def _create_entry(self, info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        return self.async_create_entry(
            title=_title(info) or "quip",
            data={CONF_ADDRESS: info.address},
        )


class QuipOptionsFlow(OptionsFlow):
    """Turn auto-sync on or off and set the minimum gap between syncs."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_AUTO_SYNC: bool(user_input[CONF_AUTO_SYNC]),
                    CONF_MIN_INTERVAL: int(user_input[CONF_MIN_INTERVAL]),
                }
            )
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_AUTO_SYNC,
                        default=options.get(CONF_AUTO_SYNC, DEFAULT_AUTO_SYNC),
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_MIN_INTERVAL,
                        default=options.get(CONF_MIN_INTERVAL, DEFAULT_MIN_INTERVAL_SECONDS),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_INTERVAL_LOWER_SECONDS,
                            max=MIN_INTERVAL_UPPER_SECONDS,
                            step=1,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )
