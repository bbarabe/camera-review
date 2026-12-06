"""Update one paired Echo widget using the linked user's camera permissions."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
import re
import secrets
from time import monotonic

from aiohttp import ClientError, web
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util
from uiprotect.data import EventType
from uiprotect.exceptions import NvrError

DOMAIN = "camera_review"
ENDPOINTS = {"https://api.amazonalexa.com", "https://api.eu.amazonalexa.com",
             "https://api.fe.amazonalexa.com"}
EVENT_TYPES = [EventType.MOTION, EventType.RING, EventType.SMART_DETECT,
               EventType.SMART_DETECT_LINE, EventType.SMART_AUDIO_DETECT]
LOG = logging.getLogger(__name__)
IMAGE_LIFETIME = 900
DEVICE_ID = vol.All(str, vol.Length(max=2048), vol.Match(r"^amzn1\.ask\.device\.[A-Za-z0-9._-]+$"))


@dataclass
class WidgetImage:
    expires: float
    target: dict
    entity: str
    event: str
    api: object
    camera_id: str
    jpeg: bytes


def event_row(raw, cameras):
    camera = cameras.get(raw.get("camera"))
    start, end = raw.get("start"), raw.get("end")
    event_id = raw.get("id", "")
    if (not camera or not isinstance(start, (float, int)) or not isinstance(end, (float, int))
            or not 0 < end - start <= 600000 or not isinstance(event_id, str)
            or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", event_id)):
        return None
    if raw.get("type") == "motion" and raw.get("smartDetectEvents"):
        return None
    labels = raw.get("smartDetectTypes") or []
    kind = {"motion": "Motion", "ring": "Doorbell", "smartAudioDetect": "Sound"}.get(
        raw.get("type"), "Detection")
    if labels:
        kind = ", ".join(str(label).replace("_", " ").title() for label in labels[:3])
    when = dt_util.as_local(datetime.fromtimestamp(start / 1000, timezone.utc))
    return {"id": event_id, "cameraKey": camera[0], "camera": camera[1], "kind": kind,
            "time": when.strftime("%b %d · %I:%M %p"), "start": start}


class RecentWidget:
    def __init__(self, hass, entry, entities):
        self.hass, self.entry, self.entities = hass, entry, entities
        self.pending = None
        self.lock = asyncio.Lock()
        self.last = None
        self.sent_at = 0
        self.token = None
        self.token_until = 0
        self.credentials = None
        self.images = {}
        self.selection = None
        self.delivered = {}
        self.images_served = 0

    async def playback(self, call):
        """Pass one tapped event to the paired display's next full-screen launch."""
        opts = self.entry.options
        target = opts.get("target") or {}
        user_id, device_id = call.context.user_id, call.data["device_id"]
        if (not user_id or not opts.get("enabled") or user_id != target.get("user_id")
                or device_id != target.get("device_id") or not opts.get("picker_script")):
            return {}
        user = await self.hass.auth.async_get_user(user_id)
        if not user or not user.is_active:
            return {}
        now = monotonic()
        selection = self.selection
        if "event_id" not in call.data:
            self.selection = None
            if (selection and selection[:2] == (user_id, device_id) and now < selection[4]
                    and user.permissions.check_entity(selection[2], POLICY_READ)):
                return {"entity_id": selection[2], "event_id": selection[3]}
            return {}
        entity, event = call.data["camera_entity"], call.data["event_id"]
        script = opts["picker_script"]
        if (entity not in self.entities or not user.permissions.check_entity(entity, POLICY_READ)
                or not user.permissions.check_entity(script, POLICY_CONTROL)):
            raise HomeAssistantError("Playback unavailable")
        queued = (user_id, device_id, entity, event, now + 30)
        self.selection = queued
        if selection and selection[:2] == queued[:2] and selection[4] > now:
            return {"queued": True}
        try:
            await self.hass.services.async_call("script", "turn_on", {"entity_id": script},
                                                blocking=True, context=call.context)
        except Exception:
            self.selection = None
            raise
        return {"queued": True}

    def start(self):
        async def tick(_now):
            try:
                await self.update()
            except (ClientError, TimeoutError, NvrError, HomeAssistantError, ValueError) as err:
                LOG.warning("Recent events widget update failed: %s", str(err) if isinstance(err, HomeAssistantError) else type(err).__name__)

        self.entry.async_on_unload(async_track_time_interval(self.hass, tick, timedelta(minutes=1)))

    async def connect(self, call):
        user = await self.hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if not user or not user.is_active or not any(user.permissions.check_entity(e, POLICY_READ) for e in self.entities):
            raise HomeAssistantError("Read access to a configured camera is required")
        target = {**call.data, "user_id": user.id}
        if target == self.entry.options.get("target") and self.entry.options.get("enabled"):
            self.last = None
            return {"connected": True}
        code = sha256(target["device_id"].encode()).hexdigest()[:6].upper()
        self.pending = (target, code, monotonic() + 900)
        return {"connected": False, "code": code}

    async def collect(self, user_id):
        user = await self.hass.auth.async_get_user(user_id)
        if not user or not user.is_active:
            return [], {}
        recorders = {}
        sources = {}
        registry, devices = er.async_get(self.hass), dr.async_get(self.hass)
        for entity_id in sorted(self.entities):
            if not user.permissions.check_entity(entity_id, POLICY_READ):
                continue
            entity = registry.async_get(entity_id)
            if not entity or entity.disabled_by or entity.platform != "unifiprotect":
                continue
            device = devices.async_get(entity.device_id) if entity.device_id else None
            source = self.hass.config_entries.async_get_entry(entity.config_entry_id)
            if not device or not source or not getattr(source, "runtime_data", None):
                continue
            api = source.runtime_data.api
            cameras = recorders.setdefault(source.entry_id, (api, {}))[1]
            for cam in api.bootstrap.cameras.values():
                if ((dr.CONNECTION_NETWORK_MAC, dr.format_mac(cam.mac)) in device.connections
                        and cam.can_read_media(api.bootstrap.auth_user)):
                    key = sha256(entity_id.encode()).hexdigest()[:16]
                    cameras[cam.id] = (key, device.name_by_user or cam.name or device.name)
                    sources[key] = (entity_id, api, cam.id)
                    break

        rows = []
        now = dt_util.utcnow()
        for api, cameras in recorders.values():
            if not cameras:
                continue
            local = {}
            offset = 0
            while len(local) < 5:
                page = await api.get_events_raw(start=now - timedelta(days=7), end=now,
                    types=EVENT_TYPES, sorting="desc", limit=100, offset=offset)
                for raw in page:
                    row = event_row(raw, cameras)
                    if row:
                        local[row["id"]] = row
                if len(page) < 100:
                    break
                offset += len(page)
            rows.extend(local.values())
        return sorted(rows, key=lambda row: (row["start"], row["cameraKey"], row["id"]), reverse=True)[:5], sources

    async def image_rows(self, rows, sources, target):
        try:
            origin = get_url(self.hass, allow_internal=False, require_ssl=True, prefer_cloud=True)
        except NoURLAvailableError:
            return rows
        now = monotonic()
        self.images = {key: image for key, image in self.images.items()
                       if image.expires > now and image.target == target}

        async def with_image(row):
            entity, api, camera_id = sources[row["cameraKey"]]
            for key, image in self.images.items():
                if image.entity == entity and image.event == row["id"] and image.expires > now + 180:
                    return {**row, "thumbnail": f"{origin}/api/camera_review_widget/{key}.jpg"}
            try:
                async with asyncio.timeout(6):
                    data = await api.get_event_thumbnail(row["id"], width=320, retry_timeout=3)
            except (ClientError, TimeoutError, NvrError):
                return row
            if not data or not data.startswith(b"\xff\xd8") or len(data) > 256 * 1024:
                return row
            key = secrets.token_urlsafe(32)
            self.images[key] = WidgetImage(now + IMAGE_LIFETIME, target, entity, row["id"], api, camera_id, data)
            return {**row, "thumbnail": f"{origin}/api/camera_review_widget/{key}.jpg"}

        return await asyncio.gather(*(with_image(row) for row in rows))

    async def access_token(self, session, options):
        credentials = (options["client_id"], options["client_secret"])
        if self.credentials != credentials or monotonic() >= self.token_until or not self.token:
            async with session.post("https://api.amazon.com/auth/o2/token", allow_redirects=False,
                    data={"grant_type": "client_credentials", "scope": "alexa::datastore",
                          "client_id": credentials[0], "client_secret": credentials[1]}) as response:
                if response.status != 200:
                    raise HomeAssistantError(f"Amazon credential check returned HTTP {response.status}")
                body = await response.json()
            self.token = body["access_token"]
            self.credentials = credentials
            self.token_until = monotonic() + max(0, int(body["expires_in"]) - 90)
        return self.token

    async def update(self):
        opts = self.entry.options
        target = opts.get("target")
        if not target or not opts.get("enabled") or self.lock.locked():
            return
        async with self.lock, asyncio.timeout(50):
            rows, sources = await self.collect(target["user_id"])
            images = opts.get("thumbnails", False)
            snapshot = (target, images, rows)
            if self.last == snapshot and monotonic() - self.sent_at < (120 if images else 1800):
                return
            if images:
                rows = await self.image_rows(rows, sources, target)
            session = async_get_clientsession(self.hass)
            token = await self.access_token(session, opts)
            if opts != self.entry.options:
                return
            command = {"type": "PUT_OBJECT", "namespace": "protect", "key": "recent",
                       "content": {"rows": rows, "ready": True}}
            async with session.post(target["endpoint"] + "/v1/datastore/commands",
                    allow_redirects=False, headers={"Authorization": "Bearer " + token},
                    json={"commands": [command], "target": {"type": "DEVICES", "items": [target["device_id"]]}}) as response:
                if response.status != 200:
                    if response.status == 401:
                        self.token = None
                    raise HomeAssistantError(f"Amazon device update returned HTTP {response.status}")
                result = await response.json()
            if not any(item.get("deviceId") == target["device_id"] and item.get("type") == "SUCCESS"
                       for item in result.get("results", [])):
                raise HomeAssistantError("Amazon has not delivered the widget update")
            self.last, self.sent_at = snapshot, monotonic()
            self.delivered = {"events": len(rows), "thumbnails": sum("thumbnail" in r for r in rows),
                              "time": dt_util.utcnow().isoformat()}


class WidgetImageView(HomeAssistantView):
    url = "/api/camera_review_widget/{key}.jpg"
    name = "api:camera_review:widget_image"
    requires_auth = False  # An opaque, expiring capability authorizes exactly one image.

    def __init__(self, hass):
        self.hass = hass

    async def get(self, request, key):
        cache = self.hass.data.get(DOMAIN)
        widget = cache.widget if cache else None
        image = widget.images.get(key) if widget else None
        if not image:
            raise web.HTTPNotFound()
        opts = widget.entry.options
        if (image.expires <= monotonic() or not opts.get("enabled") or not opts.get("thumbnails")
                or image.target != opts.get("target") or image.entity not in widget.entities):
            raise web.HTTPNotFound()
        user = await self.hass.auth.async_get_user(image.target["user_id"])
        camera = image.api.bootstrap.cameras.get(image.camera_id)
        if (not user or not user.is_active or not user.permissions.check_entity(image.entity, POLICY_READ)
                or not camera or not camera.can_read_media(image.api.bootstrap.auth_user)):
            raise web.HTTPNotFound()
        widget.images_served += 1
        return web.Response(body=image.jpeg, content_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    head = get


def register_widget(hass):
    hass.http.register_view(WidgetImageView(hass))
    async def connect(call):
        cache = hass.data.get(DOMAIN)
        if not cache:
            raise HomeAssistantError("Camera Review is unavailable")
        return await cache.widget.connect(call)

    hass.services.async_register(DOMAIN, "connect_widget", connect,
        schema=vol.Schema({vol.Required("device_id"): DEVICE_ID,
                           vol.Required("endpoint"): vol.In(ENDPOINTS)}),
        supports_response=SupportsResponse.ONLY)

    async def playback(call):
        cache = hass.data.get(DOMAIN)
        return await cache.widget.playback(call) if cache else {}

    hass.services.async_register(DOMAIN, "widget_playback", playback,
        schema=vol.Schema({vol.Required("device_id"): DEVICE_ID,
                           vol.Inclusive("camera_entity", "recording"): str,
                           vol.Inclusive("event_id", "recording"): vol.All(str, vol.Match(r"^[A-Za-z0-9-]{1,80}\Z"))}),
        supports_response=SupportsResponse.ONLY)
