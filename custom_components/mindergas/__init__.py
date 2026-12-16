"""The MinderGas integration."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from random import randint
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api import MinderGasAPI, MinderGasAuthError, MinderGasError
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
    SENSOR_PLATFORM,
)
from .util import POST_WINDOW_END, POST_WINDOW_START, parse_time

_LOGGER = logging.getLogger(__name__)

PLATFORMS: Final = [SENSOR_PLATFORM]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Service/Action names
SERVICE_UPDATE_STATS = "update_stats"
SERVICE_POST_METER_READING = "post_meter_reading"

# Event fired after new statistics were stored, so the sensors refresh.
EVENT_STATS_UPDATED = f"{DOMAIN}_stats_updated"

ACCEPTED_METER_UNITS = {UnitOfVolume.CUBIC_METERS, "m3"}


def get_option(entry: ConfigEntry, key: str, default: Any = None) -> Any:
    """Return an option value, falling back to the initial setup data."""
    value = entry.options.get(key, entry.data.get(key))
    return default if value is None else value


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the MinderGas actions once for all config entries."""

    def _loaded_entries() -> list[ConfigEntry]:
        entries = [
            entry
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.entry_id in hass.data.get(DOMAIN, {})
        ]
        if not entries:
            raise ServiceValidationError("MinderGas is not set up or not loaded")
        return entries

    async def handle_update_stats(call: ServiceCall) -> None:
        """Handle the update_stats action."""
        for entry in _loaded_entries():
            try:
                await async_update_stats(hass, entry)
            except MinderGasError as err:
                raise HomeAssistantError(
                    f"Updating MinderGas statistics failed: {err}"
                ) from err

    async def handle_post_meter_reading(call: ServiceCall) -> None:
        """Handle the post_meter_reading action."""
        for entry in _loaded_entries():
            await async_post_meter_reading(hass, entry)

    hass.services.async_register(DOMAIN, SERVICE_UPDATE_STATS, handle_update_stats)
    hass.services.async_register(
        DOMAIN, SERVICE_POST_METER_READING, handle_post_meter_reading
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up MinderGas from a config entry."""
    api = MinderGasAPI(entry.data[CONF_API_KEY], async_get_clientsession(hass))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "api": api,
        "yearly_usage": None,
        "forecast": None,
        "degree_day": None,
    }

    if get_option(entry, CONF_UPDATE_STATS):
        try:
            await async_update_stats(hass, entry)
        except MinderGasAuthError as err:
            hass.data[DOMAIN].pop(entry.entry_id)
            raise ConfigEntryError("MinderGas rejected the API key") from err
        except MinderGasError as err:
            # Not fatal: the sensors stay unknown until the next scheduled update.
            _LOGGER.warning("Failed to fetch initial MinderGas statistics: %s", err)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _async_schedule_jobs(hass, entry)

    entry.async_on_unload(entry.add_update_listener(async_update_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def async_update_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry after its options changed."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_update_stats(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Fetch all statistics from MinderGas and refresh the sensors.

    Raises MinderGasError when a request fails.
    """
    data = hass.data[DOMAIN][entry.entry_id]
    api: MinderGasAPI = data["api"]

    results = {
        "yearly_usage": await api.get_yearly_usage(),
        "forecast": await api.get_yearly_forecast(),
        "degree_day": await api.get_usage_per_degree_day(),
    }
    for key, value in results.items():
        # None means MinderGas has no data (yet): keep what we had.
        if value is not None:
            data[key] = value
    _LOGGER.debug("MinderGas statistics updated: %s", results)

    hass.bus.async_fire(EVENT_STATS_UPDATED, {"entry_id": entry.entry_id})


async def async_post_meter_reading(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Post the current state of the configured meter entity to MinderGas.

    Raises HomeAssistantError (with a readable message) on any failure.
    """
    api: MinderGasAPI = hass.data[DOMAIN][entry.entry_id]["api"]
    meter_entity_id = get_option(entry, CONF_POST_METER_ENTITY_ID)

    if not meter_entity_id:
        raise ServiceValidationError("No meter reading entity is configured")

    state = hass.states.get(meter_entity_id)
    if state is None:
        raise HomeAssistantError(f"Meter entity {meter_entity_id} not found")
    if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        raise HomeAssistantError(
            f"Meter entity {meter_entity_id} is {state.state}; no reading posted"
        )
    try:
        reading = float(state.state)
    except ValueError as err:
        raise HomeAssistantError(
            f"Meter entity {meter_entity_id} has a non-numeric state: {state.state}"
        ) from err

    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit is not None and unit not in ACCEPTED_METER_UNITS:
        raise HomeAssistantError(
            f"Meter entity {meter_entity_id} reports {unit}; MinderGas expects m³"
        )

    date_str = dt_util.now().date().isoformat()
    try:
        await api.post_meter_reading(date_str, reading)
    except MinderGasError as err:
        raise HomeAssistantError(f"Posting meter reading failed: {err}") from err

    _LOGGER.info("Posted meter reading %s m³ for %s to MinderGas", reading, date_str)


@callback
def _async_schedule_jobs(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Schedule the daily meter upload and statistics update.

    Every listener is cancelled through entry.async_on_unload, so a reload
    (for example after changing the options) starts with a clean schedule.
    """

    async def _scheduled_post(_now: datetime) -> None:
        try:
            await async_post_meter_reading(hass, entry)
        except HomeAssistantError as err:
            _LOGGER.error("Scheduled MinderGas meter upload failed: %s", err)

    async def _scheduled_stats(_now: datetime) -> None:
        try:
            await async_update_stats(hass, entry)
        except MinderGasError as err:
            _LOGGER.error("Scheduled MinderGas statistics update failed: %s", err)

    if get_option(entry, CONF_POST_METER_READING) and get_option(
        entry, CONF_POST_METER_ENTITY_ID
    ):
        if get_option(entry, CONF_RANDOMIZE_POST_TIME):
            window = timedelta(
                hours=POST_WINDOW_END.hour - POST_WINDOW_START.hour,
                minutes=POST_WINDOW_END.minute - POST_WINDOW_START.minute,
            )
            cancel_pending: Callable[[], None] | None = None

            @callback
            def _start_post_window(_now: datetime) -> None:
                """At the window start, pick today's random moment."""
                nonlocal cancel_pending
                delay = randint(0, int(window.total_seconds()))
                _LOGGER.debug("Posting meter reading in %s seconds", delay)
                cancel_pending = async_call_later(hass, delay, _scheduled_post)

            @callback
            def _cancel_pending() -> None:
                if cancel_pending is not None:
                    cancel_pending()

            entry.async_on_unload(
                async_track_time_change(
                    hass,
                    _start_post_window,
                    hour=POST_WINDOW_START.hour,
                    minute=POST_WINDOW_START.minute,
                    second=0,
                )
            )
            entry.async_on_unload(_cancel_pending)
            _LOGGER.debug(
                "Meter upload scheduled at a random time between %s and %s",
                POST_WINDOW_START,
                POST_WINDOW_END,
            )
        else:
            post_time = parse_time(get_option(entry, CONF_POST_TIME)) or parse_time(
                DEFAULT_POST_TIME
            )
            entry.async_on_unload(
                async_track_time_change(
                    hass,
                    _scheduled_post,
                    hour=post_time.hour,
                    minute=post_time.minute,
                    second=0,
                )
            )
            _LOGGER.debug("Meter upload scheduled daily at %s", post_time)

    if get_option(entry, CONF_UPDATE_STATS):
        update_time = parse_time(get_option(entry, CONF_UPDATE_TIME)) or parse_time(
            DEFAULT_UPDATE_TIME
        )
        entry.async_on_unload(
            async_track_time_change(
                hass,
                _scheduled_stats,
                hour=update_time.hour,
                minute=update_time.minute,
                second=0,
            )
        )
        _LOGGER.debug("Statistics update scheduled daily at %s", update_time)
