"""Wyze cloud authentication for the Simple Wyze Vacuum integration."""

from __future__ import annotations

import logging
from typing import Any

import requests

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from wyze_sdk import Client
from wyze_sdk.errors import WyzeApiError, WyzeClientError

from .const import CONF_API_KEY, CONF_KEY_ID, CONF_TOTP

_LOGGER = logging.getLogger(__name__)

CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"

# Wyze response codes/messages that mean "your session is gone".
_AUTH_CODES = {"2001"}
_AUTH_MESSAGES = {"AccessTokenError"}


def _response_data(response: Any) -> dict[str, Any]:
    """Extract the JSON body from a WyzeApiError response.

    wyze-sdk raises ``WyzeApiError`` with either the raw response dict or a
    ``WyzeResponse`` wrapper, depending on the code path.
    """
    if isinstance(response, dict):
        return response
    data = getattr(response, "data", None)
    return data if isinstance(data, dict) else {}


def is_auth_error(err: Exception) -> bool:
    """Return True when the exception means the Wyze session is no longer valid.

    Wyze signals expired sessions in two ways: an API response with code
    2001 / ``AccessTokenError`` (surfaced as ``WyzeApiError``), or an HTTP
    401/403 from the request layer (surfaced as ``requests.HTTPError``).
    """
    if isinstance(err, WyzeApiError):
        data = _response_data(err.response)
        code = str(data.get("code", data.get("errorCode", "")))
        msg = str(data.get("msg", data.get("description", "")))
        return code in _AUTH_CODES or msg in _AUTH_MESSAGES
    if isinstance(err, requests.HTTPError):
        response = err.response
        return response is not None and response.status_code in (401, 403)
    return False


class WyzeAuth:
    """Establishes and maintains a Wyze cloud session for one config entry.

    Tokens obtained from a login or refresh are persisted back onto the
    config entry, so restarts can reuse them instead of triggering a fresh
    email/password login (which Wyze rate-limits).
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the auth manager."""
        self._hass = hass
        self._entry = entry
        self._client: Client | None = None

    @property
    def client(self) -> Client:
        """Return the authenticated client."""
        if self._client is None:
            raise RuntimeError("Wyze client has not been set up")
        return self._client

    # ------------------------------------------------------------------
    # Client construction (blocking; run in an executor)
    # ------------------------------------------------------------------

    def _api_kwargs(self) -> dict[str, Any]:
        data = self._entry.data
        return {
            "key_id": data[CONF_KEY_ID],
            "api_key": data[CONF_API_KEY],
            "totp_key": data.get(CONF_TOTP) or None,
        }

    def _client_from_tokens(self) -> Client | None:
        """Build a client from the stored access token, if any."""
        data = self._entry.data
        token = data.get(CONF_ACCESS_TOKEN)
        if not token:
            return None
        return Client(
            token=token,
            refresh_token=data.get(CONF_REFRESH_TOKEN),
            **self._api_kwargs(),
        )

    def _client_from_refresh_token(self) -> Client | None:
        """Build a logged-out client carrying only the stored refresh token."""
        refresh_token = self._entry.data.get(CONF_REFRESH_TOKEN)
        if not refresh_token:
            return None
        return Client(
            token=None,
            refresh_token=refresh_token,
            **self._api_kwargs(),
        )

    def _client_from_credentials(self) -> Client:
        """Build a client that performs a full email/password login.

        ``Client.__init__`` logs in automatically when no token is given.
        """
        data = self._entry.data
        return Client(
            email=data[CONF_USERNAME],
            password=data[CONF_PASSWORD],
            **self._api_kwargs(),
        )

    # ------------------------------------------------------------------
    # Session handling (event loop)
    # ------------------------------------------------------------------

    async def async_connect(self) -> list:
        """Establish a working session and return the account's vacuums.

        Tries the stored access token first, then the refresh token, then a
        full email/password login. ``requests.RequestException`` may
        propagate when the Wyze API is unreachable.

        Raises ConfigEntryAuthFailed when every attempt fails.
        """
        vacuums = await self._try_stored_token()
        if vacuums is None:
            vacuums = await self._try_refresh_token()
        if vacuums is None:
            vacuums = await self._try_full_login()
        if vacuums is None:
            raise ConfigEntryAuthFailed(
                "Could not authenticate with the Wyze API"
            )
        return vacuums

    async def async_recover(self) -> list | None:
        """Try to recover the session after a runtime auth error.

        Refreshes the live client's token in place first, then falls back
        to the full connect ladder (minus the token we know is bad).
        Returns the vacuum list when recovery succeeded, None otherwise.
        """
        client = self._client
        if client is not None:
            try:
                await self._hass.async_add_executor_job(client.refresh_token)
            except WyzeClientError as err:
                _LOGGER.debug("In-place Wyze token refresh failed: %s", err)
            else:
                vacuums = await self._probe(client)
                if vacuums is not None:
                    self._persist_tokens()
                    return vacuums

        vacuums = await self._try_refresh_token()
        if vacuums is None:
            vacuums = await self._try_full_login()
        return vacuums

    async def _try_stored_token(self) -> list | None:
        client = await self._hass.async_add_executor_job(self._client_from_tokens)
        if client is None:
            return None
        vacuums = await self._probe(client)
        if vacuums is None:
            _LOGGER.debug("Stored Wyze access token was rejected")
            return None
        self._adopt(client)
        return vacuums

    async def _try_refresh_token(self) -> list | None:
        client = await self._hass.async_add_executor_job(
            self._client_from_refresh_token
        )
        if client is None:
            return None
        try:
            await self._hass.async_add_executor_job(client.refresh_token)
        except WyzeClientError as err:
            _LOGGER.debug("Stored Wyze refresh token was rejected: %s", err)
            return None
        vacuums = await self._probe(client)
        if vacuums is None:
            return None
        self._adopt(client)
        return vacuums

    async def _try_full_login(self) -> list | None:
        try:
            client = await self._hass.async_add_executor_job(
                self._client_from_credentials
            )
        except WyzeClientError as err:
            _LOGGER.warning("Wyze login failed: %s", err)
            return None
        vacuums = await self._probe(client)
        if vacuums is None:
            return None
        self._adopt(client)
        return vacuums

    async def _probe(self, client: Client) -> list | None:
        """Fetch the vacuum list to verify a session.

        Returns None when the session was rejected (auth problem, so the
        caller can try the next rung of the ladder). Any other Wyze or
        network error is re-raised so it surfaces as a transient setup
        failure instead of a credential problem.
        """
        try:
            return await self._hass.async_add_executor_job(client.vacuums.list)
        except (WyzeClientError, requests.RequestException) as err:
            if is_auth_error(err):
                _LOGGER.debug("Wyze API probe was rejected: %s", err)
                return None
            raise

    def _adopt(self, client: Client) -> None:
        """Make ``client`` the live session and persist its tokens."""
        self._client = client
        self._persist_tokens()

    def _persist_tokens(self) -> None:
        """Store the current session tokens on the config entry.

        Must be called from the event loop. The wyze-sdk Client exposes no
        public getters for its session tokens, hence the private access.
        """
        client = self._client
        new_tokens = {
            CONF_ACCESS_TOKEN: client._token,  # noqa: SLF001
            CONF_REFRESH_TOKEN: client._refresh_token,  # noqa: SLF001
        }
        if not new_tokens[CONF_ACCESS_TOKEN] or not new_tokens[CONF_REFRESH_TOKEN]:
            return
        data = dict(self._entry.data)
        if any(data.get(key) != value for key, value in new_tokens.items()):
            data.update(new_tokens)
            self._hass.config_entries.async_update_entry(self._entry, data=data)
