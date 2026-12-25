"""Tests for the Rohlik.cz config and reauth flows."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

import pytest
from rohlik_api import (
    SITES,
    InvalidCredentialsError,
    LoginBlockedError,
    RohlikAPIError,
    SessionExpiredError,
)

from custom_components.rohlikcz.config_flow import validate_input
from custom_components.rohlikcz.const import CONF_SESSION_COOKIE, CONF_SITE, DOMAIN

VALID = {"title": "Test User", "user_id": "123456"}
USER_INPUT = {CONF_EMAIL: "test@example.com", CONF_PASSWORD: "secret"}
VALIDATE = "custom_components.rohlikcz.config_flow.validate_input"
SETUP = "custom_components.rohlikcz.async_setup_entry"


async def _choose(hass: HomeAssistant, result: dict, option: str) -> dict:
    """Pick a way to sign in from the menu the flow is showing."""
    assert result["type"] == FlowResultType.MENU
    assert option in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": option}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == option
    return result


async def test_user_flow_success(hass: HomeAssistant) -> None:
    """Full happy-path: credentials -> analytics -> entry created."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")

    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ), patch(
        "custom_components.rohlikcz.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        assert result["step_id"] == "analytics"

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test User"
    assert result["result"].unique_id == "123456"
    # The shop defaults to Rohlík.cz when not picked.
    assert result["data"] == {**USER_INPUT, CONF_SITE: "cz"}


async def test_user_flow_other_site(hass: HomeAssistant) -> None:
    """Picking another shop validates against it and stores it on the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")

    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ) as mock_validate, patch(
        "custom_components.rohlikcz.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_SITE: "de"}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_SITE: "de"}
    assert mock_validate.call_args.args[1][CONF_SITE] == "de"


async def test_validate_input_uses_site_base_url(hass: HomeAssistant) -> None:
    """The login check goes to the selected shop, and to Rohlík.cz by default."""
    with patch("custom_components.rohlikcz.config_flow.RohlikAPI") as mock_api:
        client = mock_api.return_value
        client.login = AsyncMock(
            return_value={"data": {"user": {"name": "Test User", "id": 123456}}}
        )
        client.close = AsyncMock()

        assert await validate_input(hass, {**USER_INPUT, CONF_SITE: "hu"}) == VALID
        assert mock_api.call_args.kwargs["base_url"] == "https://www.kifli.hu"

        await validate_input(hass, USER_INPUT)
        assert mock_api.call_args.kwargs["base_url"] == "https://www.rohlik.cz"


async def test_user_flow_invalid_auth(hass: HomeAssistant) -> None:
    """Wrong credentials surface an invalid_auth error on the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        side_effect=InvalidCredentialsError("bad"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_cannot_connect(hass: HomeAssistant) -> None:
    """A network/API error surfaces a cannot_connect error on the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        side_effect=RohlikAPIError("rohlik down"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_unknown_error(hass: HomeAssistant) -> None:
    """Unexpected errors surface as 'unknown'."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        side_effect=RuntimeError("boom"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


async def test_duplicate_account_aborts(hass: HomeAssistant) -> None:
    """A second entry for the same account id aborts."""
    MockConfigEntry(domain=DOMAIN, unique_id="123456", data=USER_INPUT).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_success(hass: HomeAssistant) -> None:
    """Reauth updates the password and reloads the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await _choose(hass, result, "reauth_confirm")

    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ), patch("custom_components.rohlikcz.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"


async def test_reauth_keeps_site(hass: HomeAssistant) -> None:
    """Reauth logs in to the entry's own shop and keeps it on the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old", CONF_SITE: "at"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await _choose(hass, result, "reauth_confirm")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ) as mock_validate, patch(
        "custom_components.rohlikcz.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )

    assert result["reason"] == "reauth_successful"
    assert mock_validate.call_args.args[1][CONF_SITE] == "at"
    assert entry.data[CONF_SITE] == "at"


async def test_reconfigure_moves_entry_to_other_site(hass: HomeAssistant) -> None:
    """An entry from before site selection can be switched to Knuspr.de."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "reconfigure_password")

    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ) as mock_validate, patch(
        "custom_components.rohlikcz.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "de", CONF_EMAIL: "test@example.com", CONF_PASSWORD: "new-password"}
        )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_validate.call_args.args[1][CONF_SITE] == "de"
    assert entry.data == {
        CONF_EMAIL: "test@example.com",
        CONF_PASSWORD: "new-password",
        CONF_SITE: "de",
    }


async def test_reconfigure_invalid_auth(hass: HomeAssistant) -> None:
    """Credentials the chosen shop rejects keep the form open."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "reconfigure_password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        side_effect=InvalidCredentialsError("bad"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "de", CONF_EMAIL: "test@example.com", CONF_PASSWORD: "wrong"}
        )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert CONF_SITE not in entry.data


async def test_reconfigure_wrong_account(hass: HomeAssistant) -> None:
    """Reconfiguring onto a different account aborts with wrong_account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "reconfigure_password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        return_value={"title": "Other", "user_id": "999999"},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "de", CONF_EMAIL: "test@example.com", CONF_PASSWORD: "new-password"}
        )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "wrong_account"


async def test_reconfigure_legacy_entry_without_unique_id(hass: HomeAssistant) -> None:
    """An entry created before unique ids existed can still be reconfigured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=None,
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "reconfigure_password")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input", return_value=VALID
    ), patch(
        "custom_components.rohlikcz.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "de", CONF_EMAIL: "test@example.com", CONF_PASSWORD: "new-password"}
        )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == VALID["user_id"]
    assert entry.data[CONF_SITE] == "de"


async def test_reauth_wrong_account(hass: HomeAssistant) -> None:
    """Reauth with a different account id aborts with wrong_account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={CONF_EMAIL: "test@example.com", CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await _choose(hass, result, "reauth_confirm")
    with patch(
        "custom_components.rohlikcz.config_flow.validate_input",
        return_value={"title": "Other", "user_id": "999999"},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "wrong_account"


def test_every_site_has_a_translated_option() -> None:
    """The shop list comes from rohlik-api; each shop needs a selector label."""
    translations = Path(__file__).parent.parent / "custom_components" / "rohlikcz" / "translations"
    for path in translations.glob("*.json"):
        options = json.loads(path.read_text(encoding="utf-8"))["selector"]["site"]["options"]
        assert set(options) == set(SITES), path.name


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (LoginBlockedError("Check failed"), "login_blocked"),
        (RohlikAPIError("HTTP 502"), "cannot_connect"),
    ],
)
async def test_sign_in_failures_are_logged(
    hass: HomeAssistant, caplog, error: Exception, shown: str
) -> None:
    """A blocked login has its own message, and the reason is in the log."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "password")
    with patch(VALIDATE, side_effect=error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["errors"] == {"base": shown}
    assert str(error) in caplog.text
    assert USER_INPUT[CONF_PASSWORD] not in caplog.text


@pytest.mark.parametrize(
    ("site", "pasted", "stored"),
    [
        ("cz", "abc123", "PHPSESSION=abc123"),
        ("de", "abc123", "PHPSESSION_de-production=abc123"),
        ("cz", "lang=cs; PHPSESSION=abc123; other=1", "PHPSESSION=abc123"),
    ],
)
async def test_browser_session_setup(
    hass: HomeAssistant, site: str, pasted: str, stored: str
) -> None:
    """A browser session is stored without a password, and only its own cookie."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "browser_session")
    with patch(
        VALIDATE, return_value={**VALID, "email": "test@example.com"}
    ), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: site, CONF_SESSION_COOKIE: pasted}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == VALID["user_id"]
    assert result["data"] == {
        CONF_SITE: site,
        CONF_SESSION_COOKIE: stored,
        CONF_EMAIL: "test@example.com",
    }


async def test_browser_session_errors(hass: HomeAssistant) -> None:
    """Text without a session cookie and a logged-out session are told apart."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _choose(hass, result, "browser_session")
    with patch(VALIDATE, side_effect=SessionExpiredError("logged out")) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "cz", CONF_SESSION_COOKIE: "lang=cs; a=b"}
        )
        assert result["errors"] == {CONF_SESSION_COOKIE: "invalid_cookie"}
        validate.assert_not_called()

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "cz", CONF_SESSION_COOKIE: "abc123"}
        )
        assert result["errors"] == {"base": "session_not_logged_in"}


async def test_validate_input_with_browser_session(hass: HomeAssistant) -> None:
    """The session is checked with the cookie client and never with a password login."""
    with patch("custom_components.rohlikcz.config_flow.RohlikAPI") as mock_api:
        client = mock_api.from_session_cookie.return_value
        client.login = AsyncMock(
            return_value={
                "data": {"user": {"name": "Test User", "id": 123456, "email": "a@b.cz"}}
            }
        )
        client.close = AsyncMock()
        info = await validate_input(
            hass, {CONF_SITE: "hu", CONF_SESSION_COOKIE: "PHPSESSION_prod=abc"}
        )
    assert info == {**VALID, "email": "a@b.cz"}
    mock_api.assert_not_called()
    mock_api.from_session_cookie.assert_called_once_with(
        "PHPSESSION_prod=abc", base_url="https://www.kifli.hu"
    )
    client.close.assert_awaited_once()


async def test_reauth_password_entry_can_switch_to_session(hass: HomeAssistant) -> None:
    """A blocked password entry moves to a browser session and stays the same entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        data={**USER_INPUT, CONF_SITE: "at"},
        options={"analytics": ["l1"]},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await _choose(hass, result, "reauth_session")
    with patch(VALIDATE, return_value=VALID) as validate, patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SESSION_COOKIE: "abc123"}
        )

    assert result["reason"] == "reauth_successful"
    assert validate.call_args.args[1][CONF_SITE] == "at"
    assert entry.data == {
        CONF_EMAIL: "test@example.com",
        CONF_SITE: "at",
        CONF_SESSION_COOKIE: "PHPSESSION=abc123",
    }
    assert entry.unique_id == "123456"
    assert entry.options == {"analytics": ["l1"]}


async def test_reauth_session_entry_asks_for_new_cookie(hass: HomeAssistant) -> None:
    """An ended session goes straight to the cookie form; another account is refused."""
    old = {CONF_SITE: "cz", CONF_SESSION_COOKIE: "PHPSESSION=old"}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="123456", data=old)
    entry.add_to_hass(hass)

    for account, reason, cookie in (
        ("999999", "wrong_account", "old"),
        ("123456", "reauth_successful", "new"),
    ):
        result = await entry.start_reauth_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_session"
        with patch(
            VALIDATE, return_value={"title": "X", "user_id": account}
        ), patch(SETUP, return_value=True):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_SESSION_COOKIE: "new"}
            )
        assert result["reason"] == reason
        assert entry.data[CONF_SESSION_COOKIE] == f"PHPSESSION={cookie}"


async def test_reconfigure_switches_both_ways(hass: HomeAssistant) -> None:
    """Switching keeps the entry and never leaves both a password and a cookie."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="123456", data=USER_INPUT)
    entry.add_to_hass(hass)

    with patch(VALIDATE, return_value=VALID), patch(SETUP, return_value=True):
        result = await entry.start_reconfigure_flow(hass)
        result = await _choose(hass, result, "reconfigure_session")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SITE: "cz", CONF_SESSION_COOKIE: "abc123"}
        )
        assert result["reason"] == "reconfigure_successful"
        assert entry.data == {
            CONF_EMAIL: "test@example.com",
            CONF_SITE: "cz",
            CONF_SESSION_COOKIE: "PHPSESSION=abc123",
        }

        result = await entry.start_reconfigure_flow(hass)
        result = await _choose(hass, result, "reconfigure_password")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_SITE: "cz"}
        )
        assert result["reason"] == "reconfigure_successful"
        assert entry.data == {**USER_INPUT, CONF_SITE: "cz"}


def test_every_step_and_error_is_translated() -> None:
    """Each menu option leads to a described step, in every language."""
    translations = Path(__file__).parent.parent / "custom_components" / "rohlikcz" / "translations"
    for path in translations.glob("*.json"):
        config = json.loads(path.read_text(encoding="utf-8"))["config"]
        for step in ("user", "reauth_method", "reconfigure"):
            for option in config["step"][step]["menu_options"]:
                assert config["step"][option]["description"], (path.name, option)
        assert {"login_blocked", "invalid_cookie", "session_not_logged_in"} <= set(config["error"])
