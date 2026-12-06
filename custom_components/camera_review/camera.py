"""A single stream following the four most recently active Protect cameras."""
from functools import partial
from time import time

from homeassistant.components.camera import Camera, CameraEntityFeature, async_get_stream_source
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util.dt import parse_datetime

from .activity import ActivityTiles
from . import DOMAIN, live_cameras
from .live import LiveSegments
from .mosaic import Mosaic


async def async_setup_entry(hass, entry, async_add_entities):
    registry = er.async_get(hass)
    names, signals = {}, {}
    for camera, device in live_cameras(hass, entry):
        entity_id = camera.entity_id
        names[entity_id] = device.name_by_user or device.name or entity_id
        for item in er.async_entries_for_device(registry, device.id):
            if item.platform != "unifiprotect" or item.disabled_by:
                continue
            if item.domain == "event" or (
                item.domain == "binary_sensor" and (
                    (item.device_class or item.original_device_class) in {"motion", "occupancy", "sound"}
                    or (item.translation_key or "").endswith("_detected")
                )
            ):
                signals[item.entity_id] = entity_id
    async_add_entities([ActivityCamera(hass, entry, names, signals)])


class ActivityCamera(Camera):
    _attr_name = "Activity Monitor"
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_should_poll = False

    def __init__(self, hass, entry, names, signals):
        super().__init__()
        self._attr_unique_id = f"{entry.entry_id}_activity_monitor"
        self.signals = signals
        self.focus_signal = f"camera_review_focus_{entry.entry_id}"
        self.selection = ActivityTiles()
        self.live = None
        self.mosaic = Mosaic(get_ffmpeg_manager(hass).binary, self.selection, names,
                             partial(async_get_stream_source, hass))

    def activity_time(self, state):
        if state.domain == "event":
            stamp = parse_datetime(state.state)
            return stamp.timestamp() if stamp else 0
        return state.last_changed.timestamp() if state.state == "on" else 0

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        await self.mosaic.start()
        self.live = LiveSegments(self.mosaic.binary, self.mosaic.url, self.entity_id)
        self.hass.data[DOMAIN].live = self.live
        # Core first checks providers before async_added_to_hass, when our
        # loopback source has no URL yet. Register the now-ready source.
        await self.async_refresh_providers(write_state=False)
        self.async_on_remove(self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._stop))
        recent = {}
        for signal, entity_id in self.signals.items():
            if state := self.hass.states.get(signal):
                recent[entity_id] = max(recent.get(entity_id, 0), self.activity_time(state))
        for entity_id in sorted(recent, key=recent.get, reverse=True):
            self.selection.record(entity_id, recent[entity_id])
        self.async_on_remove(async_track_state_change_event(self.hass, list(self.signals), self._activity))
        self.async_on_remove(async_dispatcher_connect(self.hass, self.focus_signal, self._focus))

    @callback
    def _focus(self, entity_id):
        if entity_id in self.mosaic.names and self.selection.record(entity_id, time()):
            self.async_write_ha_state()

    @callback
    def _activity(self, event):
        state = event.data["new_state"]
        old = event.data["old_state"]
        if not state or (old and old.state == state.state):
            return
        if state.domain == "binary_sensor" and (not old or old.state != "off"):
            return
        entity_id = self.signals[state.entity_id]
        if self.selection.record(entity_id, self.activity_time(state)):
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        return {"tile_cameras": list(self.selection.tiles),
                "latest_camera": max(self.selection.times, key=self.selection.times.get, default=None)}

    async def stream_source(self):
        return self.mosaic.url

    async def async_camera_image(self, width=None, height=None):
        return await self.mosaic.image()

    async def _stop(self, event):
        if self.live:
            await self.live.close()
        await self.mosaic.close()

    async def async_will_remove_from_hass(self):
        await self._stop(None)
        await super().async_will_remove_from_hass()
