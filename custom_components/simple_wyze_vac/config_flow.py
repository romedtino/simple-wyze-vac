"""Config flow for the Simple Wyze Vacuum integration."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import voluptuous as vol
from requests.exceptions import HTTPError

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from wyze_sdk import Client
from wyze_sdk.errors import WyzeClientConfigurationError, WyzeClientError

from .const import (
    CONF_ACTIVE_SCAN_INTERVAL,
    CONF_KEY_ID,
    CONF_POLLING,
    CONF_TOTP,
    DOMAIN,
    WYZE_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

LOGIN_TIMEOUT = 15

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_KEY_ID): str,
        vol.Required(CONF_API_KEY): str,
        vol.Optional(CONF_TOTP, default=""): TextSelector(
            TextSelectorConfig(type="text")
        ),
    }
)


def _validate_credentials(user_input: dict[str, Any]) -> None:
    """Validate Wyze credentials by logging in and listing vacuums.

    ``Client.__init__`` performs the login automatically when no token is
    given, so no explicit ``login()`` call is needed.

    Raises ``WyzeClientError`` subclasses on failure. Runs in an executor.
    """
    client = Client(
        email=user_input[CONF_USERNAME],
        password=user_input[CONF_PASSWORD],
        key_id=user_input[CONF_KEY_ID],
        api_key=user_input[CONF_API_KEY],
        totp_key=user_input.get(CONF_TOTP) or None,
    )
    # Touch the API to confirm the session works end to end.
    list(client.vacuums.list())


def _http_error_detail(err: HTTPError) -> str:
    """Best-effort extraction of the response body from a requests HTTPError.

    wyze-sdk raises the raw ``requests`` HTTPError from ``raise_for_status()``
    before parsing the body, so Wyze's own error message (which explains *why*
    the request was rejected) would otherwise be lost.
    """
    response = getattr(err, "response", None)
    if response is None:
        return ""
    try:
        body = response.json()
    except ValueError:
        return (response.text or "").strip()
    if isinstance(body, dict):
        # Wyze errors commonly nest the human-readable message.
        for key in ("message", "msg", "error", "error_message", "error_description"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value
        try:
            return json.dumps(body)
        except (TypeError, ValueError):
            pass
    return str(body)


def _map_login_error(err: Exception) -> str:
    """Map a wyze-sdk exception to a config-flow error key."""
    if isinstance(err, WyzeClientConfigurationError):
        return "connection_error"
    if isinstance(err, HTTPError):
        status = err.response.status_code if err.response is not None else None
        detail = _http_error_detail(err)
        # Wyze signals throttling with non-standard headers (see
        # ha-wyzeapi#1032); log whatever it tells us about the limit.
        hints = []
        if err.response is not None:
            for header in (
                "Retry-After",
                "x-ratelimit-remaining",
                "x-ratelimit-reset-by",
            ):
                value = err.response.headers.get(header)
                if value:
                    hints.append(f"{header}: {value}")
        _LOGGER.error(
            "Wyze login rejected (HTTP %s)%s: %s",
            status,
            f" ({', '.join(hints)})" if hints else "",
            detail or "<no body>",
        )
        if status == 429:
            # Wyze rate-limits logins per account/IP; retrying sooner only
            # makes it worse.
            return "rate_limited"
        # 400/401/403 from the login endpoint mean the credentials or the API
        # key pair were rejected, not a connectivity problem.
        if status in (400, 401, 403):
            return "invalid_auth"
        return "cannot_connect"
    if isinstance(err, WyzeClientError):
        _LOGGER.error("Wyze login failed: %s", err)
        return "cannot_connect"
    _LOGGER.exception("Unexpected error while logging in to Wyze")
    return "unknown"


class SimpleWyzeVacConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Simple Wyze Vacuum."""

    VERSION = 2

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._async_abort_entries_match(
                {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_KEY_ID: user_input[CONF_KEY_ID],
                }
            )

            try:
                async with asyncio.timeout(LOGIN_TIMEOUT):
                    await self.hass.async_add_executor_job(
                        _validate_credentials, user_input
                    )
            except TimeoutError:
                errors["base"] = "timeout"
            except Exception as err:  # noqa: BLE001
                errors["base"] = _map_login_error(err)

            if not errors:
                return self.async_create_entry(
                    title=f"{user_input[CONF_USERNAME]}'s Wyze account",
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=CREDENTIALS_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauth because the stored credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-enter credentials when the stored ones fail."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            # Drop any stale session tokens; a fresh login replaces them.
            merged = {
                key: value
                for key, value in entry.data.items()
                if key not in ("access_token", "refresh_token")
            }
            merged.update(user_input)

            try:
                async with asyncio.timeout(LOGIN_TIMEOUT):
                    await self.hass.async_add_executor_job(
                        _validate_credentials, merged
                    )
            except TimeoutError:
                errors["base"] = "timeout"
            except Exception as err:  # noqa: BLE001
                errors["base"] = _map_login_error(err)

            if not errors:
                return self.async_update_reload_and_abort(entry, data=merged)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self._reauth_schema(),
            errors=errors,
            description_placeholders={
                "username": str(entry.data.get(CONF_USERNAME, ""))
            },
        )

    def _reauth_schema(self) -> vol.Schema:
        """Schema for the reauth form, pre-filled with stored key info."""
        entry = self._get_reauth_entry()
        return vol.Schema(
            {
                vol.Optional(
                    CONF_USERNAME, default=entry.data.get(CONF_USERNAME)
                ): str,
                vol.Required(CONF_PASSWORD): str,
                vol.Optional(
                    CONF_KEY_ID, default=entry.data.get(CONF_KEY_ID)
                ): str,
                vol.Optional(
                    CONF_API_KEY, default=entry.data.get(CONF_API_KEY)
                ): str,
                vol.Optional(
                    CONF_TOTP, default=entry.data.get(CONF_TOTP, "")
                ): TextSelector(TextSelectorConfig(type="text")),
            }
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler.

        OptionsFlow exposes the entry via the ``config_entry`` property
        (since HA 2024.12); it takes no constructor arguments.
        """
        return SimpleWyzeVacOptionsFlow()


class SimpleWyzeVacOptionsFlow(OptionsFlow):
    """Handle options for Simple Wyze Vacuum."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_POLLING,
                        default=self.config_entry.options.get(CONF_POLLING, False),
                    ): bool,
                    vol.Optional(
                        WYZE_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            WYZE_SCAN_INTERVAL, "04:00:00"
                        ),
                    ): str,
                    vol.Optional(
                        CONF_ACTIVE_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_ACTIVE_SCAN_INTERVAL, "00:01:00"
                        ),
                    ): str,
                }
            ),
        )
