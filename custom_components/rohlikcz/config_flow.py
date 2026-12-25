import logging
from typing import Any, Mapping

from homeassistant.const import CONF_PASSWORD, CONF_EMAIL
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .const import (
    DOMAIN, CONF_ANALYTICS, ANALYTICS_OPTIONS, DEFAULT_ANALYTICS,
    CONF_TOP_N, DEFAULT_TOP_N, CONF_HIDE_DISCONTINUED, DEFAULT_HIDE_DISCONTINUED,
    CONF_SITE, DEFAULT_SITE, SITES, get_site, CONF_SESSION_COOKIE,
    CONF_LAST_MILE_LEAD, DEFAULT_LAST_MILE_LEAD,
    CONF_AUTO_REFRESH_ETA, DEFAULT_AUTO_REFRESH_ETA,
    CONF_ETA_REFRESH_INTERVAL, DEFAULT_ETA_REFRESH_INTERVAL,
)
from rohlik_api import (
    InvalidCredentialsError,
    LoginBlockedError,
    RohlikAPI,
    RohlikAPIError,
    SessionExpiredError,
)
from rohlik_api.session_auth import parse_session_cookie

_LOGGER = logging.getLogger(__name__)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    """Validate the user input allows us to connect.

    Returns the account title and unique user id on success, and the account's
    email for a browser session.
    """
    base_url = get_site(data.get(CONF_SITE)).base_url
    cookie = data.get(CONF_SESSION_COOKIE)
    # A one-shot client that owns (and on close fully tears down) its session.
    # Closing it does not end a browser session.
    if cookie:
        client = RohlikAPI.from_session_cookie(cookie, base_url=base_url)
    else:
        client = RohlikAPI(data[CONF_EMAIL], data[CONF_PASSWORD], base_url=base_url)
    try:
        reply = await client.login()
        user = reply["data"]["user"]
        info = {"title": user["name"], "user_id": str(user["id"])}
        if cookie:
            info["email"] = user.get("email") or ""
        return info
    finally:
        await client.close()


async def async_try_sign_in(
    hass: HomeAssistant, data: dict[str, Any], errors: dict[str, str]
) -> dict[str, str] | None:
    """Validate the input, or fill in ``errors`` for the form and return None."""
    shop = get_site(data.get(CONF_SITE)).name
    try:
        return await validate_input(hass, data)
    except SessionExpiredError:
        errors["base"] = "session_not_logged_in"
    except InvalidCredentialsError:
        errors["base"] = "invalid_auth"
    except LoginBlockedError as err:
        _LOGGER.warning("%s blocked the login: %s", shop, err)
        errors["base"] = "login_blocked"
    except RohlikAPIError as err:
        _LOGGER.warning("Could not sign in to %s: %s", shop, err)
        errors["base"] = "cannot_connect"
    except Exception:
        _LOGGER.exception("Unknown exception")
        errors["base"] = "unknown"
    return None


SITE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=list(SITES),
        mode=SelectSelectorMode.DROPDOWN,
        translation_key=CONF_SITE,
    )
)

COOKIE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

ANALYTICS_SCHEMA = vol.Schema({
    vol.Optional(CONF_ANALYTICS, default=DEFAULT_ANALYTICS): SelectSelector(
        SelectSelectorConfig(
            options=ANALYTICS_OPTIONS,
            multiple=True,
            mode=SelectSelectorMode.LIST,
            translation_key=CONF_ANALYTICS,
        )
    ),
    vol.Optional(CONF_TOP_N, default=DEFAULT_TOP_N): NumberSelector(
        NumberSelectorConfig(
            min=5,
            max=200,
            step=5,
            mode=NumberSelectorMode.BOX,
        )
    ),
    vol.Optional(CONF_HIDE_DISCONTINUED, default=DEFAULT_HIDE_DISCONTINUED): BooleanSelector(),
})


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    VERSION = 1

    def __init__(self) -> None:
        super().__init__()
        self._user_title: str | None = None
        self._user_data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to sign in."""
        return self.async_show_menu(
            step_id="user", menu_options=["password", "browser_session"]
        )

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in with email and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if info := await async_try_sign_in(self.hass, user_input, errors):
                return await self._async_continue_setup(info, user_input)

        return self.async_show_form(
            step_id="password",
            data_schema=vol.Schema({
                vol.Required(CONF_SITE, default=DEFAULT_SITE): SITE_SELECTOR,
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
        )

    async def async_step_browser_session(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use a session the user opened in a browser."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {CONF_SITE: user_input[CONF_SITE]}
            if info := await self._async_try_session(data, user_input, errors):
                return await self._async_continue_setup(info, data)

        return self.async_show_form(
            step_id="browser_session",
            data_schema=vol.Schema({
                vol.Required(CONF_SITE, default=DEFAULT_SITE): SITE_SELECTOR,
                vol.Required(CONF_SESSION_COOKIE): COOKIE_SELECTOR,
            }),
            errors=errors,
        )

    async def _async_try_session(
        self, data: dict[str, Any], user_input: dict[str, Any], errors: dict[str, str]
    ) -> dict[str, str] | None:
        """Check the pasted cookie and add it to ``data``, replacing any password."""
        try:
            morsel = parse_session_cookie(
                user_input[CONF_SESSION_COOKIE], get_site(data.get(CONF_SITE)).session_cookie
            )
        except ValueError:
            errors[CONF_SESSION_COOKIE] = "invalid_cookie"
            return None
        # Only the session cookie is kept, also when a whole header was pasted.
        data[CONF_SESSION_COOKIE] = f"{morsel.key}={morsel.value}"
        data.pop(CONF_PASSWORD, None)
        info = await async_try_sign_in(self.hass, data, errors)
        if info and info.get("email"):
            data[CONF_EMAIL] = info["email"]
        return info

    async def _async_continue_setup(
        self, info: dict[str, str], data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Go on to the analytics step with a validated new account."""
        await self.async_set_unique_id(info["user_id"])
        self._abort_if_unique_id_configured()
        self._user_title = info["title"]
        self._user_data = data
        return await self.async_step_analytics()

    async def _async_update_entry(
        self, entry: config_entries.ConfigEntry, info: dict[str, str], data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Store a new sign-in on an existing entry of the same account."""
        await self.async_set_unique_id(info["user_id"])
        if entry.unique_id is None:
            # Entries from before unique ids existed have nothing to
            # compare against: adopt the id unless another entry has it.
            self._abort_if_unique_id_configured()
        else:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
        return self.async_update_reload_and_abort(
            entry, unique_id=info["user_id"], data=data
        )

    async def async_step_analytics(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Second step: choose analytics levels."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._user_title,
                data=self._user_data,
                options={
                    CONF_ANALYTICS: user_input.get(CONF_ANALYTICS, []),
                    CONF_TOP_N: int(user_input.get(CONF_TOP_N, DEFAULT_TOP_N)),
                    CONF_HIDE_DISCONTINUED: user_input.get(CONF_HIDE_DISCONTINUED, DEFAULT_HIDE_DISCONTINUED),
                },
            )

        return self.async_show_form(
            step_id="analytics",
            data_schema=ANALYTICS_SCHEMA,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a sign-in that stopped working."""
        if CONF_SESSION_COOKIE in entry_data:
            return await self.async_step_reauth_session()
        return await self.async_step_reauth_method()

    async def async_step_reauth_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose between the password and a browser session.

        A password entry also gets here when the shop blocks the login, which
        entering the password again does not solve.
        """
        return self.async_show_menu(
            step_id="reauth_method",
            menu_options=["reauth_confirm", "reauth_session"],
            description_placeholders={"email": self._get_reauth_entry().data[CONF_EMAIL]},
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm re-authentication by re-entering the password."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            data = {
                **reauth_entry.data,
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }
            if info := await async_try_sign_in(self.hass, data, errors):
                return await self._async_update_entry(reauth_entry, info, data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
            description_placeholders={"email": reauth_entry.data[CONF_EMAIL]},
        )

    async def async_step_reauth_session(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Continue with a new browser session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            data = dict(entry.data)
            if info := await self._async_try_session(data, user_input, errors):
                return await self._async_update_entry(entry, info, data)

        return self.async_show_form(
            step_id="reauth_session",
            data_schema=vol.Schema({vol.Required(CONF_SESSION_COOKIE): COOKIE_SELECTOR}),
            errors=errors,
            description_placeholders={
                "account": entry.data.get(CONF_EMAIL) or entry.title,
                "shop": get_site(entry.data.get(CONF_SITE)).name,
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the shop or the way of signing in of an existing entry."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["reconfigure_password", "reconfigure_session"],
        )

    async def async_step_reconfigure_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign an existing entry in with email and password.

        Entries created before site selection existed all point at Rohlík.cz;
        this also lets them switch without being removed and re-added.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            data = {**entry.data, **user_input}
            data.pop(CONF_SESSION_COOKIE, None)
            if info := await async_try_sign_in(self.hass, data, errors):
                return await self._async_update_entry(entry, info, data)

        return self.async_show_form(
            step_id="reconfigure_password",
            data_schema=vol.Schema({
                vol.Required(
                    CONF_SITE, default=entry.data.get(CONF_SITE, DEFAULT_SITE)
                ): SITE_SELECTOR,
                vol.Required(CONF_EMAIL, default=entry.data.get(CONF_EMAIL, "")): str,
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
        )

    async def async_step_reconfigure_session(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Switch an existing entry to a browser session."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            data = {**entry.data, CONF_SITE: user_input[CONF_SITE]}
            if info := await self._async_try_session(data, user_input, errors):
                return await self._async_update_entry(entry, info, data)

        return self.async_show_form(
            step_id="reconfigure_session",
            data_schema=vol.Schema({
                vol.Required(
                    CONF_SITE, default=entry.data.get(CONF_SITE, DEFAULT_SITE)
                ): SITE_SELECTOR,
                vol.Required(CONF_SESSION_COOKIE): COOKIE_SELECTOR,
            }),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return RohlikOptionsFlowHandler()


class RohlikOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options for existing entries (analytics and delivery time)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_TOP_N] = int(user_input.get(CONF_TOP_N, DEFAULT_TOP_N))
            user_input[CONF_LAST_MILE_LEAD] = int(
                user_input.get(CONF_LAST_MILE_LEAD, DEFAULT_LAST_MILE_LEAD)
            )
            user_input[CONF_ETA_REFRESH_INTERVAL] = int(
                user_input.get(CONF_ETA_REFRESH_INTERVAL, DEFAULT_ETA_REFRESH_INTERVAL)
            )
            return self.async_create_entry(title="", data=user_input)

        current = self.config_entry.options.get(CONF_ANALYTICS, DEFAULT_ANALYTICS)
        current_top_n = self.config_entry.options.get(CONF_TOP_N, DEFAULT_TOP_N)
        current_hide = self.config_entry.options.get(CONF_HIDE_DISCONTINUED, DEFAULT_HIDE_DISCONTINUED)
        current_lead = self.config_entry.options.get(CONF_LAST_MILE_LEAD, DEFAULT_LAST_MILE_LEAD)
        current_auto = self.config_entry.options.get(CONF_AUTO_REFRESH_ETA, DEFAULT_AUTO_REFRESH_ETA)
        current_interval = self.config_entry.options.get(
            CONF_ETA_REFRESH_INTERVAL, DEFAULT_ETA_REFRESH_INTERVAL
        )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Optional(CONF_ANALYTICS, default=current): SelectSelector(
                    SelectSelectorConfig(
                        options=ANALYTICS_OPTIONS,
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                        translation_key=CONF_ANALYTICS,
                    )
                ),
                vol.Optional(CONF_TOP_N, default=current_top_n): NumberSelector(
                    NumberSelectorConfig(
                        min=5,
                        max=200,
                        step=5,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(CONF_HIDE_DISCONTINUED, default=current_hide): BooleanSelector(),
                vol.Optional(CONF_LAST_MILE_LEAD, default=current_lead): NumberSelector(
                    NumberSelectorConfig(
                        min=1, max=30, step=1,
                        unit_of_measurement="min",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(CONF_AUTO_REFRESH_ETA, default=current_auto): BooleanSelector(),
                vol.Optional(CONF_ETA_REFRESH_INTERVAL, default=current_interval): NumberSelector(
                    NumberSelectorConfig(
                        min=30, max=300, step=5,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }),
        )
