"""Config flow for selve integration."""

from __future__ import annotations

import logging
import os
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_PORT
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from selve import Selve

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _get_serial_ports() -> list[str]:
    """Return list of available serial port paths (sync, runs in executor)."""
    try:
        gateway = Selve(None, discover=False)
        return [p.device for p in gateway.list_ports()]
    except Exception:
        return []


async def _check_port(port: str) -> str | None:
    """Return a config flow error key if no Selve gateway answers on the port."""
    gateway = Selve(None, discover=False, logger=_LOGGER)
    try:
        found = await gateway.check_port(port)
    except Exception:  # pylint: disable=broad-except
        _LOGGER.debug("Checking port %s failed", port, exc_info=True)
        return "cannot_connect"
    finally:
        try:
            await gateway.stopGateway()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("Closing port %s failed", port, exc_info=True)
    return None if found else "invalid_port"


def _same_port(port_a: str, port_b: str) -> bool:
    """True if both paths lead to the same device (sync, runs in executor)."""
    return os.path.realpath(port_a) == os.path.realpath(port_b)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for selve."""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry):
        return OptionsFlowHandler()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            port = user_input[CONF_PORT].strip()
            if not port:
                errors["base"] = "invalid_port"
            else:
                # One entry per serial port: two Selve instances on the same port
                # fight over the same gateway and duplicate every entity.
                await self.async_set_unique_id(port)
                self._abort_if_unique_id_configured()
                if error := await _check_port(port):
                    errors["base"] = error
                else:
                    return self.async_create_entry(title="Selve Gateway", data={CONF_PORT: port})

        ports = await self.hass.async_add_executor_job(_get_serial_ports)
        default = (user_input or {}).get(CONF_PORT) or (ports[0] if ports else "")

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PORT, default=default): SelectSelector(
                        SelectSelectorConfig(
                            options=ports,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )


class OptionsFlowHandler(config_entries.OptionsFlow):

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        current_port = self.config_entry.data.get(CONF_PORT, "")
        if user_input is not None:
            new_port = user_input.get(CONF_PORT, "").strip()
            options_data = {k: v for k, v in user_input.items() if k != CONF_PORT}
            if not new_port:
                errors["base"] = "invalid_port"
            elif new_port == current_port:
                return self.async_create_entry(title="", data=options_data)
            elif any(
                entry.entry_id != self.config_entry.entry_id and entry.data.get(CONF_PORT) == new_port
                for entry in self.hass.config_entries.async_entries(DOMAIN)
            ):
                errors["base"] = "port_in_use"
            # /dev/ttyUSB0 -> /dev/serial/by-id/...: the running entry holds this
            # very device open, so a check would only compete for its replies.
            elif not await self.hass.async_add_executor_job(
                _same_port, new_port, current_port
            ) and (error := await _check_port(new_port)):
                errors["base"] = error
            else:
                # Write data and options in one go: updating them separately
                # fires the update listener twice and starts two overlapping
                # reloads on the same serial port.
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={**self.config_entry.data, CONF_PORT: new_port},
                    options=options_data,
                    unique_id=new_port,
                )
                if not self.config_entry.update_listeners:
                    # Not set up (waiting for the next retry): no listener
                    # reloads the entry, so do it here.
                    self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return self.async_abort(reason="reconfigure_successful")

        ports = await self.hass.async_add_executor_job(_get_serial_ports)
        shown_port = (user_input or {}).get(CONF_PORT) or current_port
        all_ports = list(dict.fromkeys([current_port] + ports)) if current_port else ports

        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PORT, default=shown_port): SelectSelector(
                        SelectSelectorConfig(
                            options=all_ports,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        "open_close_fix",
                        default=self.config_entry.options.get("open_close_fix", False),
                    ): bool,
                }
            ),
        )
