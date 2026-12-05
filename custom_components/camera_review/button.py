"""Bring a selected Protect camera into the current monitor stream."""
from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import live_cameras


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(MonitorButton(entry.entry_id, source, device)
                       for source, device in live_cameras(hass, entry))


class MonitorButton(ButtonEntity):
    _attr_icon = "mdi:monitor-eye"

    def __init__(self, entry_id, source, device):
        self._attr_unique_id = f"{entry_id}_focus_{device.id}"
        self._attr_name = f"{device.name_by_user or device.name or source.entity_id} on monitor"
        self.source = source.entity_id
        self.signal = f"camera_review_focus_{entry_id}"

    async def async_press(self):
        async_dispatcher_send(self.hass, self.signal, self.source)
