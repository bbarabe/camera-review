"""Serve short-lived H.264 copies of UniFi Protect event recordings."""
import asyncio
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import re
import tempfile

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from uiprotect.exceptions import NvrError

from .clips import encode
from .live import mp4_response
from .widget import RecentWidget, register_widget

DOMAIN = "camera_review"
EVENT_ID = re.compile(r"[A-Za-z0-9-]{1,80}")
CACHE_SECONDS = 600
MAX_CACHED = 8


def live_cameras(hass, entry):
    """Yield one configured live source and its Protect device per physical camera."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    seen = set()
    for entity_id in entry.data["cameras"]:
        source = entities.async_get(entity_id)
        if not source or source.disabled_by or source.platform != "unifiprotect" or not source.device_id:
            continue
        device = devices.async_get(source.device_id)
        if device and device.id not in seen:
            seen.add(device.id)
            yield source, device


async def async_setup(hass, config):
    register_widget(hass)
    hass.http.register_view(ClipView(hass))
    hass.http.register_view(LiveView(hass))
    hass.http.register_view(ContinuousView(hass))
    return True


async def async_setup_entry(hass, entry):
    cache = ClipCache(hass, [*entry.data["cameras"], *entry.data.get("recordings_only", [])])
    hass.data[DOMAIN] = cache
    cache.widget = RecentWidget(hass, entry, cache.entities)
    cache.widget.start()
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, cache.close))
    await hass.config_entries.async_forward_entry_setups(entry, ["camera", "button"])
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, ["camera", "button"]):
        return False
    await hass.data.pop(DOMAIN).close()
    return True


@dataclass
class Job:
    directory: tempfile.TemporaryDirectory
    task: asyncio.Task
    expiry: asyncio.TimerHandle | None = None


class ClipCache:
    def __init__(self, hass, entities):
        self.hass = hass
        self.entities = frozenset(entities)
        self.live = None
        self.jobs = {}
        self.slots = asyncio.Semaphore(1)
        self.closed = False

    async def get(self, entity, event_id):
        key = (entity, event_id)
        if self.closed:
            raise web.HTTPServiceUnavailable()
        if key not in self.jobs:
            if len(self.jobs) >= MAX_CACHED:
                oldest = next((k for k, job in self.jobs.items() if job.task.done()), None)
                if oldest is None:
                    raise web.HTTPServiceUnavailable(headers={"Retry-After": "5"})
                self.discard(oldest)
            directory = tempfile.TemporaryDirectory(prefix="camera-review-")
            task = self.hass.async_create_task(self.prepare(entity, event_id, Path(directory.name)))
            self.jobs[key] = Job(directory, task)
            task.add_done_callback(lambda done: self.finished(key, done))
        return await asyncio.shield(self.jobs[key].task)

    @callback
    def finished(self, key, task):
        job = self.jobs.get(key)
        failed = task.cancelled() or task.exception() is not None
        if not job or job.task is not task:
            return
        if failed:
            self.discard(key)
        else:
            job.expiry = self.hass.loop.call_later(CACHE_SECONDS, self.discard, key)

    @callback
    def discard(self, key):
        if job := self.jobs.pop(key, None):
            if job.expiry:
                job.expiry.cancel()
            self.hass.async_add_executor_job(job.directory.cleanup)

    async def close(self, event=None):
        self.closed = True
        jobs = list(self.jobs.items())
        for _, job in jobs:
            job.task.cancel()
        await asyncio.gather(*(job.task for _, job in jobs), return_exceptions=True)
        for key, _ in jobs:
            self.discard(key)

    async def prepare(self, entity_id, event_id, directory):
        entity = er.async_get(self.hass).async_get(entity_id)
        if not entity or entity.platform != "unifiprotect" or not entity.device_id:
            raise web.HTTPNotFound()
        device = dr.async_get(self.hass).async_get(entity.device_id)
        entry = self.hass.config_entries.async_get_entry(entity.config_entry_id)
        if not device or not entry or not getattr(entry, "runtime_data", None):
            raise web.HTTPServiceUnavailable()
        api = entry.runtime_data.api
        async with self.slots, asyncio.timeout(180):
            event = api.bootstrap.events.get(event_id) or await api.get_event(event_id)
            camera = event.camera
            if not camera or not event.start or not event.end:
                raise web.HTTPNotFound()
            # A recorder serves many cameras. Match the actual event camera to
            # the HA device before asking Protect to export any footage.
            if (dr.CONNECTION_NETWORK_MAC, dr.format_mac(camera.mac)) not in device.connections:
                raise web.HTTPNotFound()
            if not camera.can_read_media(api.bootstrap.auth_user):
                raise web.HTTPForbidden()
            if event.end - event.start > timedelta(minutes=10):
                raise web.HTTPUnprocessableEntity(reason="Recording exceeds the ten-minute export limit")
            source, target = directory / "source.mp4", directory / "play.mp4"
            await camera.get_video(event.start, event.end, output_file=source)
            await encode(get_ffmpeg_manager(self.hass).binary, source, target)
            await self.hass.async_add_executor_job(source.unlink)
            return target


class LiveView(HomeAssistantView):
    url = "/api/camera_review_live/{generation}/{number}.mp4"
    name = "api:camera_review:live"
    requires_auth = True

    def __init__(self, hass):
        self.hass = hass

    def authorized_monitor(self, request):
        cache = self.hass.data.get(DOMAIN)
        live = cache.live if cache else None
        if not live:
            raise web.HTTPNotFound()
        if not request[KEY_HASS_USER].permissions.check_entity(live.entity_id, POLICY_READ):
            raise web.HTTPForbidden()
        return live

    async def get(self, request, generation, number):
        live = self.authorized_monitor(request)
        if not re.fullmatch(r"[0-9]{1,10}", number):
            raise web.HTTPNotFound()
        try:
            block = await live.get(generation, int(number))
        except TimeoutError as err:
            raise web.HTTPGatewayTimeout() from err
        return mp4_response(request, block)

    head = get


class ContinuousView(LiveView):
    url = "/api/camera_review_live/monitor.mp4"
    name = "api:camera_review:continuous"

    async def get(self, request):
        return await self.authorized_monitor(request).stream(request)

    head = get


class ClipView(HomeAssistantView):
    url = "/api/camera_review/{entity_id}/{event_id}.mp4"
    name = "api:camera_review:clip"
    requires_auth = True

    def __init__(self, hass):
        self.hass = hass

    async def get(self, request, entity_id, event_id):
        cache = self.hass.data.get(DOMAIN)
        if not cache or entity_id not in cache.entities or not EVENT_ID.fullmatch(event_id):
            raise web.HTTPNotFound()
        if not request[KEY_HASS_USER].permissions.check_entity(entity_id, POLICY_READ):
            raise web.HTTPForbidden()
        try:
            path = await cache.get(entity_id, event_id)
        except TimeoutError as err:
            raise web.HTTPGatewayTimeout() from err
        except (NvrError, OSError, RuntimeError) as err:
            raise web.HTTPBadGateway(reason="Could not prepare this Protect recording") from err
        return web.FileResponse(path, headers={"Content-Type": "video/mp4", "Cache-Control": "private, no-store"})
