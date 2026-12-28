"""Tests for Wyze authentication: error detection, connect ladder, recovery."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from wyze_sdk.errors import WyzeApiError, WyzeClientError

from custom_components.simple_wyze_vac.auth import (
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    WyzeAuth,
    is_auth_error,
)
from custom_components.simple_wyze_vac.const import DOMAIN

from pytest_homeassistant_custom_component.common import MockConfigEntry

from tests.common import (
    TEST_API_KEY,
    TEST_KEY_ID,
    TEST_PASSWORD,
    TEST_USERNAME,
    make_entry_data,
    make_vacuum,
)

CLIENT_PATCH = "custom_components.simple_wyze_vac.auth.Client"


def _api_error(response: object) -> Exception:
    """Build a WyzeApiError carrying the given response payload."""
    return WyzeApiError("boom", response)


def _auth_error() -> WyzeApiError:
    """Build a WyzeApiError that means 'the session is dead'."""
    return WyzeApiError("session gone", {"code": "2001"})


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        # Raw dict response shapes.
        ({"code": "2001"}, True),
        ({"code": 2001}, True),
        ({"msg": "AccessTokenError"}, True),
        ({"errorCode": "2001"}, True),
        ({"description": "AccessTokenError"}, True),
        ({"code": "1000", "msg": "ok"}, False),
        ({}, False),
        # WyzeResponse wrapper shape.
        (MagicMock(data={"code": "2001"}), True),
        (MagicMock(data={"msg": "AccessTokenError"}), True),
        (MagicMock(data={"code": "9999"}), False),
        (MagicMock(data=None), False),
        (MagicMock(data="not-a-dict"), False),
    ],
)
def test_is_auth_error_wyze_api(payload: object, expected: bool) -> None:
    """WyzeApiError is an auth error when the payload signals a dead session."""
    assert is_auth_error(_api_error(payload)) is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, True), (403, True), (500, False), (200, False)],
)
def test_is_auth_error_http(status: int, expected: bool) -> None:
    """HTTP 401/403 count as auth errors; other statuses do not."""
    response = MagicMock()
    response.status_code = status
    assert is_auth_error(requests.HTTPError(response=response)) is expected


def test_is_auth_error_no_response() -> None:
    """An HTTPError without a response is not an auth error."""
    assert is_auth_error(requests.HTTPError(response=None)) is False


def test_is_auth_error_other_exception() -> None:
    """Unrelated exceptions are never auth errors."""
    assert is_auth_error(requests.ConnectionError("down")) is False
    assert is_auth_error(ValueError("nope")) is False


# ----------------------------------------------------------------------
# Connect ladder helpers
# ----------------------------------------------------------------------


def _make_entry(hass: HomeAssistant, **data_overrides) -> MockConfigEntry:
    """Return a config entry with the test credentials, added to hass."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, data=make_entry_data(**data_overrides)
    )
    entry.add_to_hass(hass)
    return entry


def _client_with_vacuums(vacuums: list | None = None) -> MagicMock:
    """Return a fake wyze_sdk Client whose probe succeeds."""
    client = MagicMock()
    client.vacuums.list.return_value = (
        [make_vacuum()] if vacuums is None else vacuums
    )
    # wyze-sdk keeps session tokens on private attributes that
    # _persist_tokens reads; give every fake client string tokens so
    # entry data stays JSON-serializable.
    client._token = "fake-access-token"
    client._refresh_token = "fake-refresh-token"
    return client


# ----------------------------------------------------------------------
# async_connect ladder
# ----------------------------------------------------------------------


async def test_connect_uses_stored_token(hass: HomeAssistant) -> None:
    """A working stored access token ends the ladder on the first rung."""
    entry = _make_entry(
        hass, access_token="stored-access", refresh_token="stored-refresh"
    )
    auth = WyzeAuth(hass, entry)
    client = _client_with_vacuums()
    client._token = "stored-access"
    client._refresh_token = "stored-refresh"

    with patch(CLIENT_PATCH, return_value=client) as client_cls:
        vacuums = await auth.async_connect()

    assert vacuums == client.vacuums.list.return_value
    client_cls.assert_called_once_with(
        token="stored-access",
        refresh_token="stored-refresh",
        key_id=TEST_KEY_ID,
        api_key=TEST_API_KEY,
        totp_key=None,
    )
    assert auth.client is client
    # Tokens are unchanged, so the entry data is not rewritten.
    assert entry.data[CONF_ACCESS_TOKEN] == "stored-access"
    assert entry.data[CONF_REFRESH_TOKEN] == "stored-refresh"


async def test_connect_falls_back_to_refresh_token(hass: HomeAssistant) -> None:
    """A rejected access token drops to the refresh-token rung."""
    entry = _make_entry(
        hass, access_token="dead-access", refresh_token="good-refresh"
    )
    auth = WyzeAuth(hass, entry)
    dead = MagicMock()
    dead.vacuums.list.side_effect = _auth_error()
    good = _client_with_vacuums()
    good._token = "fresh-access"
    good._refresh_token = "fresh-refresh"

    with patch(CLIENT_PATCH, side_effect=[dead, good]) as client_cls:
        vacuums = await auth.async_connect()

    assert vacuums == good.vacuums.list.return_value
    assert client_cls.call_count == 2
    # Second rung: a logged-out client carrying only the refresh token.
    assert client_cls.call_args_list[1].kwargs == {
        "token": None,
        "refresh_token": "good-refresh",
        "key_id": TEST_KEY_ID,
        "api_key": TEST_API_KEY,
        "totp_key": None,
    }
    good.refresh_token.assert_called_once()
    assert auth.client is good
    # The refreshed tokens were persisted onto the entry.
    assert entry.data[CONF_ACCESS_TOKEN] == "fresh-access"
    assert entry.data[CONF_REFRESH_TOKEN] == "fresh-refresh"


async def test_connect_falls_back_to_full_login(hass: HomeAssistant) -> None:
    """When both tokens are dead, a fresh email/password login takes over."""
    entry = _make_entry(
        hass, access_token="dead-access", refresh_token="dead-refresh"
    )
    auth = WyzeAuth(hass, entry)
    dead_access = MagicMock()
    dead_access.vacuums.list.side_effect = _auth_error()
    dead_refresh = MagicMock()
    dead_refresh.refresh_token.side_effect = WyzeClientError("expired")
    login = _client_with_vacuums()

    with patch(
        CLIENT_PATCH, side_effect=[dead_access, dead_refresh, login]
    ) as client_cls:
        vacuums = await auth.async_connect()

    assert vacuums == login.vacuums.list.return_value
    assert client_cls.call_count == 3
    assert client_cls.call_args_list[2].kwargs["email"] == TEST_USERNAME
    assert client_cls.call_args_list[2].kwargs["password"] == TEST_PASSWORD
    assert auth.client is login


async def test_connect_without_tokens_logs_in(hass: HomeAssistant) -> None:
    """With no stored tokens the ladder goes straight to a full login."""
    entry = _make_entry(hass)
    auth = WyzeAuth(hass, entry)
    login = _client_with_vacuums()

    with patch(CLIENT_PATCH, return_value=login) as client_cls:
        vacuums = await auth.async_connect()

    assert vacuums == login.vacuums.list.return_value
    client_cls.assert_called_once()
    assert client_cls.call_args.kwargs["email"] == TEST_USERNAME
    assert auth.client is login


async def test_connect_all_rungs_fail(hass: HomeAssistant) -> None:
    """Every rung rejecting the session raises ConfigEntryAuthFailed."""
    entry = _make_entry(hass, access_token="dead", refresh_token="dead")
    auth = WyzeAuth(hass, entry)
    clients = []
    for _ in range(3):
        client = MagicMock()
        client.vacuums.list.side_effect = _auth_error()
        client.refresh_token.side_effect = WyzeClientError("no")
        clients.append(client)

    with patch(CLIENT_PATCH, side_effect=clients):
        with pytest.raises(ConfigEntryAuthFailed):
            await auth.async_connect()


@pytest.mark.parametrize(
    "error",
    [WyzeApiError("boom", {"code": "9999"}), requests.ConnectionError("down")],
    ids=["api-error", "network-error"],
)
async def test_connect_probe_error_not_auth_propagates(
    hass: HomeAssistant, error: Exception
) -> None:
    """Non-auth probe failures surface instead of burning the ladder."""
    entry = _make_entry(hass, access_token="stored-access")
    auth = WyzeAuth(hass, entry)
    client = MagicMock()
    client.vacuums.list.side_effect = error

    with patch(CLIENT_PATCH, return_value=client):
        with pytest.raises(type(error)):
            await auth.async_connect()


# ----------------------------------------------------------------------
# async_recover
# ----------------------------------------------------------------------


async def test_recover_refreshes_live_client(hass: HomeAssistant) -> None:
    """Recovery first refreshes the live client's token in place."""
    entry = _make_entry(hass)
    auth = WyzeAuth(hass, entry)
    client = _client_with_vacuums()
    client._token = "new-access"
    client._refresh_token = "new-refresh"
    auth._client = client

    vacuums = await auth.async_recover()

    client.refresh_token.assert_called_once()
    assert vacuums == client.vacuums.list.return_value
    assert entry.data[CONF_ACCESS_TOKEN] == "new-access"
    assert entry.data[CONF_REFRESH_TOKEN] == "new-refresh"


async def test_recover_falls_back_to_ladder(hass: HomeAssistant) -> None:
    """If the in-place refresh fails, recovery retries from the ladder."""
    entry = _make_entry(hass, refresh_token="good-refresh")
    auth = WyzeAuth(hass, entry)
    live = MagicMock()
    live.refresh_token.side_effect = WyzeClientError("dead")
    auth._client = live

    dead_refresh = MagicMock()
    dead_refresh.refresh_token.side_effect = WyzeClientError("dead")
    dead_refresh.vacuums.list.side_effect = _auth_error()
    login = _client_with_vacuums()

    with patch(CLIENT_PATCH, side_effect=[dead_refresh, login]):
        vacuums = await auth.async_recover()

    assert vacuums == login.vacuums.list.return_value
    assert auth.client is login


async def test_recover_returns_none_when_all_fail(hass: HomeAssistant) -> None:
    """Recovery gives up quietly; the caller decides to start reauth."""
    entry = _make_entry(hass, access_token="dead", refresh_token="dead")
    auth = WyzeAuth(hass, entry)
    live = MagicMock()
    live.refresh_token.side_effect = WyzeClientError("dead")
    auth._client = live
    clients = []
    for _ in range(2):
        client = MagicMock()
        client.vacuums.list.side_effect = _auth_error()
        client.refresh_token.side_effect = WyzeClientError("dead")
        clients.append(client)

    with patch(CLIENT_PATCH, side_effect=clients):
        assert await auth.async_recover() is None


# ----------------------------------------------------------------------
# Token persistence
# ----------------------------------------------------------------------


def test_client_property_requires_setup() -> None:
    """Accessing the client before connect raises a clear error."""
    auth = WyzeAuth(MagicMock(), MagicMock())
    with pytest.raises(RuntimeError):
        auth.client


async def test_persist_tokens_skips_partial_tokens(hass: HomeAssistant) -> None:
    """Half a token pair is never written to the entry."""
    entry = _make_entry(hass)
    auth = WyzeAuth(hass, entry)
    client = MagicMock()
    client._token = "access"
    client._refresh_token = None
    auth._client = client

    with patch.object(hass.config_entries, "async_update_entry") as update:
        auth._persist_tokens()

    update.assert_not_called()
    assert CONF_REFRESH_TOKEN not in entry.data