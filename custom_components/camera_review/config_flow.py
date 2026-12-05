"""Select the Protect camera entities that can serve converted recordings."""
import voluptuous as vol

from homeassistant import config_entries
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
