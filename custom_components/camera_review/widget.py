"""Update one paired Echo widget using the linked user's camera permissions."""
import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
import re
from time import monotonic

from aiohttp import ClientError
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from uiprotect.data import EventType
from uiprotect.exceptions import NvrError

DOMAIN = "camera_review"
ENDPOINTS = {"https://api.amazonalexa.com", "https://api.eu.amazonalexa.com",
             "https://api.fe.amazonalexa.com"}
EVENT_TYPES = [EventType.MOTION, EventType.RING, EventType.SMART_DETECT,
               EventType.SMART_DETECT_LINE, EventType.SMART_AUDIO_DETECT]
LOG = logging.getLogger(__name__)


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
            return []
        recorders = {}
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
                    cameras[cam.id] = (sha256(entity_id.encode()).hexdigest()[:16], device.name_by_user or cam.name or device.name)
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
        return sorted(rows, key=lambda row: (row["start"], row["cameraKey"], row["id"]), reverse=True)[:5]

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
            rows = await self.collect(target["user_id"])
            snapshot = (target["device_id"], rows)
            if self.last == snapshot and monotonic() - self.sent_at < 1800:
                return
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


def register_widget(hass):
    async def connect(call):
        cache = hass.data.get(DOMAIN)
        if not cache:
            raise HomeAssistantError("Camera Review is unavailable")
        return await cache.widget.connect(call)

    hass.services.async_register(DOMAIN, "connect_widget", connect,
        schema=vol.Schema({vol.Required("device_id"): vol.All(str, vol.Length(max=2048), vol.Match(r"^amzn1\.ask\.device\.[A-Za-z0-9._-]+$")),
                           vol.Required("endpoint"): vol.In(ENDPOINTS)}),
        supports_response=SupportsResponse.ONLY)
