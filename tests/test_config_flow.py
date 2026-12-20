"""Tests for the Simple Wyze Vacuum config flow."""

import time
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from wyze_sdk.errors import WyzeClientConfigurationError, WyzeClientError

from custom_components.simple_wyze_vac.const import (
    CONF_ACTIVE_SCAN_INTERVAL,
    CONF_KEY_ID,
    CONF_POLLING,
    CONF_TOTP,
    DOMAIN,
    WYZE_SCAN_INTERVAL,
)

from tests.common import TEST_ENTRY_DATA, make_entry_data, patched_wyze_setup

VALID_INPUT = {
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "hunter2",
    CONF_KEY_ID: "key-id",
    CONF_API_KEY: "api-key",
    CONF_TOTP: "",
}


async def test_user_step_shows_form(hass: HomeAssistant) -> None:
    """The initial step presents the credentials form."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_user_step_creates_entry(hass: HomeAssistant) -> None:
    """Valid credentials create a config entry titled after the account."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    ssl_patch, connect_patch, update_patch = patched_wyze_setup()

    def _ok_validate(_input: dict) -> None:
        """Pretend the credentials log in fine."""

    with (
        patch(
            "custom_components.simple_wyze_vac.config_flow._validate_credentials",
            new=_ok_validate,
        ),
        ssl_patch,
        connect_patch,
        update_patch,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "user@example.com's Wyze account"
    assert result["data"] == VALID_INPUT


async def test_user_step_duplicate_account_aborts(hass: HomeAssistant) -> None:
    """The same Wyze account cannot be added twice."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    existing = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data=make_entry_data(),
    )
    existing.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=dict(VALID_INPUT)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_step_login_failure(hass: HomeAssistant) -> None:
    """A rejected Wyze login re-shows the form with a cannot_connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    def _fail_validate(_input: dict) -> None:
        raise WyzeClientError("bad credentials")

    # Plain function on purpose: see the note in test_user_step_login_timeout.
    with patch(
        "custom_components.simple_wyze_vac.config_flow._validate_credentials",
        new=_fail_validate,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_step_invalid_auth_from_http_error(hass: HomeAssistant) -> None:
    """A 400/401/403 from Wyze maps to invalid_auth, not a generic unknown."""
    from requests.exceptions import HTTPError

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    class _FakeResponse:
        status_code = 400
        text = '{"code": 400, "message": "invalid password"}'
        headers: dict[str, str] = {}

        def json(self) -> dict:
            return {"code": 400, "message": "invalid password"}

    def _fail_validate(_input: dict) -> None:
        raise HTTPError("400 Client Error", response=_FakeResponse())

    with patch(
        "custom_components.simple_wyze_vac.config_flow._validate_credentials",
        new=_fail_validate,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_http_error_5xx_maps_to_cannot_connect(hass: HomeAssistant) -> None:
    """A server-side 5xx is a connectivity problem, not invalid credentials."""
    from requests.exceptions import HTTPError

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    class _FakeResponse:
        status_code = 503
        text = "service unavailable"
        headers: dict[str, str] = {}

        def json(self):
            raise ValueError("not json")

    def _fail_validate(_input: dict) -> None:
        raise HTTPError("503 Server Error", response=_FakeResponse())

    with patch(
        "custom_components.simple_wyze_vac.config_flow._validate_credentials",
        new=_fail_validate,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_http_error_429_maps_to_rate_limited(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Wyze login throttling maps to rate_limited and logs its limit headers."""
    from requests.exceptions import HTTPError

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    class _FakeResponse:
        status_code = 429
        text = ""
        headers = {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset-by": "Mon Dec 15 00:16:00 UTC 2026",
        }

        def json(self):
            raise ValueError("not json")

    def _fail_validate(_input: dict) -> None:
        raise HTTPError("429 Too Many Requests", response=_FakeResponse())

    with (
        patch(
            "custom_components.simple_wyze_vac.config_flow._validate_credentials",
            new=_fail_validate,
        ),
        caplog.at_level("ERROR"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "rate_limited"}
    assert "x-ratelimit-remaining: 0" in caplog.text
    assert "x-ratelimit-reset-by" in caplog.text


async def test_user_step_configuration_error(hass: HomeAssistant) -> None:
    """Wyze SDK configuration problems map to connection_error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    def _fail_validate(_input: dict) -> None:
        raise WyzeClientConfigurationError("bad key")

    with patch(
        "custom_components.simple_wyze_vac.config_flow._validate_credentials",
        new=_fail_validate,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "connection_error"}


async def test_user_step_login_timeout(hass: HomeAssistant) -> None:
    """A hung Wyze login surfaces as a timeout error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    def _slow_validate(_input: dict) -> None:
        time.sleep(0.5)

    # NOTE: patch with a plain function (``new=``), not a Mock side effect.
    # The PHACC harness runs Mock targets of ``async_add_executor_job``
    # synchronously on the event loop, which would block the loop and keep
    # ``asyncio.timeout`` from ever firing. A plain function goes through
    # the real executor, exactly like production.
    with (
        patch(
            "custom_components.simple_wyze_vac.config_flow._validate_credentials",
            new=_slow_validate,
        ),
        patch("custom_components.simple_wyze_vac.config_flow.LOGIN_TIMEOUT", 0.05),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=dict(VALID_INPUT)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "timeout"}


async def test_reauth_flow_updates_entry_and_drops_tokens(hass: HomeAssistant) -> None:
    """Reauth replaces credentials and removes stale session tokens."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={
            **make_entry_data(),
            "access_token": "stale-access",
            "refresh_token": "stale-refresh",
        },
    )
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        # Load the entry first so reauth reloads a running integration.
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"
        assert (
            result["description_placeholders"]["username"]
            == TEST_ENTRY_DATA[CONF_USERNAME]
        )

        new_password = "new-password"
        def _ok_validate(_input: dict) -> None:
            """Pretend the fresh credentials log in fine."""

        with patch(
            "custom_components.simple_wyze_vac.config_flow._validate_credentials",
            new=_ok_validate,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input={
                    CONF_USERNAME: TEST_ENTRY_DATA[CONF_USERNAME],
                    CONF_PASSWORD: new_password,
                    CONF_KEY_ID: TEST_ENTRY_DATA[CONF_KEY_ID],
                    CONF_API_KEY: TEST_ENTRY_DATA[CONF_API_KEY],
                    CONF_TOTP: "",
                },
            )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == new_password
    assert "access_token" not in entry.data
    assert "refresh_token" not in entry.data
    # The entry reloads cleanly with the new credentials.
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_flow_login_failure(hass: HomeAssistant) -> None:
    """A failed reauth keeps the form open with an error."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=make_entry_data())
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
    )
    def _fail_validate(_input: dict) -> None:
        raise WyzeClientError("nope")

    with patch(
        "custom_components.simple_wyze_vac.config_flow._validate_credentials",
        new=_fail_validate,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_ENTRY_DATA[CONF_USERNAME],
                CONF_PASSWORD: "whatever",
                CONF_KEY_ID: TEST_ENTRY_DATA[CONF_KEY_ID],
                CONF_API_KEY: TEST_ENTRY_DATA[CONF_API_KEY],
                CONF_TOTP: "",
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_options_flow_updates_polling_settings(hass: HomeAssistant) -> None:
    """The options flow opens and stores the polling settings.

    Regression test for the sandbox crash: HA instantiates the options
    flow without arguments — the entry is available through the
    ``config_entry`` property — so passing the entry to the constructor
    raised a TypeError.
    """
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=make_entry_data())
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_POLLING: True, WYZE_SCAN_INTERVAL: "01:30:00"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_POLLING: True,
        WYZE_SCAN_INTERVAL: "01:30:00",
        CONF_ACTIVE_SCAN_INTERVAL: "00:01:00",
    }