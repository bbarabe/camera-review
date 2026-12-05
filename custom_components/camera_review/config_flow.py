"""Select the Protect camera entities that can serve converted recordings."""
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers import selector

from . import DOMAIN


class CameraReviewFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input and user_input.get("cameras"):
            return self.async_create_entry(title="Camera Review", data=user_input)
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("cameras"): selector.EntitySelector(selector.EntitySelectorConfig(
                domain="camera", integration="unifiprotect", multiple=True
            ))
        }))
