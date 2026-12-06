"""Report delivery counts without exposing household details or image links."""

from . import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    widget = hass.data[DOMAIN].widget
    return {"last_delivery": widget.delivered, "thumbnail_requests_served": widget.images_served}
