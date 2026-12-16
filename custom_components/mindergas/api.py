"""MinderGas API client."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

from .const import (
    API_BASE_URL,
    API_VERSION,
    ENDPOINT_GET_FORECAST,
    ENDPOINT_GET_USAGE_PER_DEGREE_DAY,
    ENDPOINT_GET_YEARLY_USAGE,
    ENDPOINT_POST_METER,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class MinderGasError(Exception):
    """Base error for the MinderGas API."""


class MinderGasConnectionError(MinderGasError):
    """MinderGas could not be reached or answered unexpectedly."""


class MinderGasAuthError(MinderGasError):
    """The API key was rejected (HTTP 401)."""


class MinderGasPaymentRequiredError(MinderGasError):
    """API access has expired and must be paid for (HTTP 402)."""


class MinderGasRateLimitError(MinderGasError):
    """API access is blocked because of too many requests (HTTP 403)."""


class MinderGasValidationError(MinderGasError):
    """MinderGas rejected the submitted data (HTTP 422)."""


class MinderGasAPI:
    """MinderGas API client."""

    def __init__(self, api_key: str, session: aiohttp.ClientSession) -> None:
        """Initialize the API client with Home Assistant's shared session."""
        self.api_key = api_key
        self.session = session

    def _get_headers(self) -> dict[str, str]:
        """Get required headers for API requests."""
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "API-VERSION": API_VERSION,
            "AUTH-TOKEN": self.api_key,
        }

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        json: dict[str, Any] | None = None,
        expected_status: int = 200,
        none_on_404: bool = False,
    ) -> Any:
        """Send a request and turn every failure into a MinderGasError."""
        url = f"{API_BASE_URL}{endpoint}"
        try:
            async with self.session.request(
                method,
                url,
                json=json,
                headers=self._get_headers(),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == expected_status:
                    if method == "GET":
                        return await resp.json(content_type=None)
                    return None
                if resp.status == 404 and none_on_404:
                    return None

                text = await resp.text()
                if resp.status == 401:
                    raise MinderGasAuthError("Invalid API key")
                if resp.status == 402:
                    raise MinderGasPaymentRequiredError(
                        "API access expired - payment required"
                    )
                if resp.status == 403:
                    raise MinderGasRateLimitError(
                        "API access blocked - too many requests"
                    )
                if resp.status == 422:
                    raise MinderGasValidationError(
                        f"MinderGas rejected the data: {text}"
                    )
                raise MinderGasConnectionError(
                    f"Unexpected status {resp.status} from {endpoint}: {text}"
                )
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise MinderGasConnectionError(
                f"Error communicating with MinderGas: {err}"
            ) from err

    async def post_meter_reading(self, date: str, reading: float) -> None:
        """Post a meter reading to MinderGas.

        Args:
            date: Date in format YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS
            reading: The meter reading value

        Raises:
            MinderGasError: if the reading was not accepted.
        """
        await self._request(
            "POST",
            ENDPOINT_POST_METER,
            json={"date": date, "reading": reading},
            expected_status=201,
        )
        _LOGGER.debug("Posted meter reading %s for %s", reading, date)

    async def get_yearly_usage(self) -> dict | None:
        """Get yearly usage data, or None if MinderGas has none yet."""
        return await self._request(
            "GET", ENDPOINT_GET_YEARLY_USAGE, none_on_404=True
        )

    async def get_yearly_forecast(self) -> dict | None:
        """Get yearly forecast data, or None if there is not enough data yet."""
        return await self._request("GET", ENDPOINT_GET_FORECAST, none_on_404=True)

    async def get_usage_per_degree_day(self) -> dict | None:
        """Get usage per degree day, or None if there is no data yet."""
        return await self._request(
            "GET", ENDPOINT_GET_USAGE_PER_DEGREE_DAY, none_on_404=True
        )
