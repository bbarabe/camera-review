"""Select the Protect camera entities that can serve converted recordings."""
import voluptuous as vol
import asyncio
from time import monotonic
from aiohttp import ClientError

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import selector

from . import DOMAIN


def camera_form(current=None):
    current = current or {}
    cameras = selector.EntitySelector(selector.EntitySelectorConfig(
        domain="camera", integration="unifiprotect", multiple=True))
    return vol.Schema({
        vol.Required("cameras", default=current.get("cameras", [])): cameras,
        vol.Optional("recordings_only", default=current.get("recordings_only", [])): cameras,
    })


class CameraReviewFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return WidgetOptions()

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input and user_input.get("cameras"):
            return self.async_create_entry(title="Camera Review", data=user_input)
        return self.async_show_form(step_id="user", data_schema=camera_form())

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        if user_input and user_input.get("cameras"):
            return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(step_id="reconfigure", data_schema=camera_form(entry.data))


class WidgetOptions(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        options = dict(self.config_entry.options)
        widget = self.hass.data[DOMAIN].widget
        errors = {}
        if user_input is not None:
            options["enabled"] = user_input["enabled"]
            options["thumbnails"] = user_input.get("thumbnails", False)
            options["picker_script"] = user_input.get("picker_script")
            for key in ("client_id", "client_secret"):
                if value := user_input.get(key, "").strip():
                    options[key] = value
            if code := user_input.get("pairing_code", "").strip().upper():
                pending = widget.pending
                if not pending or code != pending[1] or pending[2] < monotonic():
                    errors["pairing_code"] = "invalid_pairing"
                else:
                    options["target"] = pending[0]
            if options["enabled"] and not errors:
                if not options.get("client_id") or not options.get("client_secret"):
                    errors["base"] = "missing_credentials"
                else:
                    try:
                        async with asyncio.timeout(10):
                            await widget.access_token(async_get_clientsession(self.hass), options)
                    except (ClientError, TimeoutError, HomeAssistantError, ValueError):
                        errors["base"] = "invalid_credentials"
            if not errors:
                if code:
                    widget.pending = None
                widget.last = None
                return self.async_create_entry(title="", data=options)
        return self.async_show_form(step_id="init", errors=errors, data_schema=vol.Schema({
            vol.Required("enabled", default=options.get("enabled", True)): bool,
            vol.Required("thumbnails", default=options.get("thumbnails", False)): bool,
            vol.Optional("picker_script", description={"suggested_value": options.get("picker_script")}):
                selector.EntitySelector(selector.EntitySelectorConfig(domain="script")),
            vol.Optional("client_id", default=options.get("client_id", "")): str,
            vol.Optional("client_secret"): selector.TextSelector(selector.TextSelectorConfig(
                type=selector.TextSelectorType.PASSWORD)),
            vol.Optional("pairing_code"): str,
        }))
