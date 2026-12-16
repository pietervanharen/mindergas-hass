"""Config flow for MinderGas integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    MinderGasAPI,
    MinderGasAuthError,
    MinderGasError,
    MinderGasPaymentRequiredError,
)
from .const import (
    CONF_API_KEY,
    CONF_POST_METER_ENTITY_ID,
    CONF_POST_METER_READING,
    CONF_POST_TIME,
    CONF_RANDOMIZE_POST_TIME,
    CONF_UPDATE_STATS,
    CONF_UPDATE_TIME,
    DEFAULT_POST_TIME,
    DEFAULT_UPDATE_TIME,
    DOMAIN,
    POST_METER_WINDOW_END,
    POST_METER_WINDOW_START,
)
from .util import is_time_in_post_window

_LOGGER = logging.getLogger(__name__)

METER_ENTITY_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor")
)
TIME_SELECTOR = selector.TimeSelector(selector.TimeSelectorConfig())

WINDOW_PLACEHOLDERS = {
    "window_start": POST_METER_WINDOW_START,
    "window_end": POST_METER_WINDOW_END,
}


def _validate_meter_input(user_input: dict[str, Any]) -> dict[str, str]:
    """Validate the meter upload settings, returning form errors."""
    errors: dict[str, str] = {}
    if not user_input.get(CONF_POST_METER_READING):
        return errors
    if not user_input.get(CONF_POST_METER_ENTITY_ID):
        errors[CONF_POST_METER_ENTITY_ID] = "required"
    if not user_input.get(CONF_RANDOMIZE_POST_TIME):
        if not user_input.get(CONF_POST_TIME):
            errors[CONF_POST_TIME] = "required"
        elif not is_time_in_post_window(user_input[CONF_POST_TIME]):
            errors[CONF_POST_TIME] = "time_out_of_window"
    return errors


class MinderGasConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MinderGas."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self.api_key: str | None = None
        self.meter_config: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> MinderGasOptionsFlow:
        """Return the options flow."""
        return MinderGasOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key and check it with MinderGas."""
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            api = MinderGasAPI(api_key, async_get_clientsession(self.hass))
            try:
                # Data may be None (no usage yet); only errors mean a bad key.
                await api.get_yearly_usage()
            except MinderGasAuthError:
                errors["base"] = "invalid_auth"
            except MinderGasPaymentRequiredError:
                errors["base"] = "payment_required"
            except MinderGasError as err:
                _LOGGER.warning("Error validating MinderGas API key: %s", err)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(api_key)
                self._abort_if_unique_id_configured()
                self.api_key = api_key
                return await self.async_step_meter_config()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): str}),
            errors=errors,
        )

    async def async_step_meter_config(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure meter reading settings."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_meter_input(user_input)
            if not errors:
                self.meter_config = user_input
                return await self.async_step_stats_config()

        schema = vol.Schema(
            {
                vol.Required(CONF_POST_METER_READING, default=True): bool,
                vol.Optional(CONF_POST_METER_ENTITY_ID): METER_ENTITY_SELECTOR,
                vol.Optional(CONF_RANDOMIZE_POST_TIME, default=False): bool,
                vol.Optional(CONF_POST_TIME, default=DEFAULT_POST_TIME): TIME_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="meter_config",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
            description_placeholders=WINDOW_PLACEHOLDERS,
        )

    async def async_step_stats_config(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure statistics update settings."""
        if user_input is not None:
            return self.async_create_entry(
                title="MinderGas",
                data={
                    CONF_API_KEY: self.api_key,
                    **self.meter_config,
                    **user_input,
                },
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_UPDATE_STATS, default=True): bool,
                vol.Optional(
                    CONF_UPDATE_TIME, default=DEFAULT_UPDATE_TIME
                ): TIME_SELECTOR,
            }
        )
        return self.async_show_form(step_id="stats_config", data_schema=schema)


class MinderGasOptionsFlow(config_entries.OptionsFlow):
    """Options flow for MinderGas integration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_meter_input(user_input)
            if not errors:
                return self.async_create_entry(data=user_input)

        # Current settings: options if changed before, else the setup values.
        current = {**self.config_entry.data, **self.config_entry.options}
        current.pop(CONF_API_KEY, None)
        if not current.get(CONF_POST_TIME):
            current[CONF_POST_TIME] = DEFAULT_POST_TIME
        if not current.get(CONF_UPDATE_TIME):
            current[CONF_UPDATE_TIME] = DEFAULT_UPDATE_TIME

        schema = vol.Schema(
            {
                vol.Required(CONF_POST_METER_READING, default=True): bool,
                vol.Optional(CONF_POST_METER_ENTITY_ID): METER_ENTITY_SELECTOR,
                vol.Optional(CONF_RANDOMIZE_POST_TIME, default=False): bool,
                vol.Optional(CONF_POST_TIME): TIME_SELECTOR,
                vol.Required(CONF_UPDATE_STATS, default=True): bool,
                vol.Optional(CONF_UPDATE_TIME): TIME_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input if user_input is not None else current
            ),
            errors=errors,
            description_placeholders=WINDOW_PLACEHOLDERS,
        )
