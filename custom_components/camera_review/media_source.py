"""Resolve an event into an authenticated, range-capable MP4 endpoint."""
import re
from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_source import BrowseMediaSource, MediaSource, PlayMedia, Unresolvable

from . import DOMAIN, EVENT_ID


async def async_get_media_source(hass):
    return ReviewMediaSource(hass)


class ReviewMediaSource(MediaSource):
    name = "Camera Review"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item):
        entity, _, event = (item.identifier or "").partition("/")
        cache = self.hass.data.get(DOMAIN)
        if entity == "live" and cache and cache.live and not cache.live.closed:
            live = cache.live
            if event == "continuous":
                return PlayMedia("/api/camera_review_live/monitor.mp4", "video/mp4")
            if event == "start":
                generation, number = live.start_position()
            else:
                match = re.fullmatch(r"(next|part)/([0-9a-f]{16})/([0-9]{1,10})", event)
                if not match:
                    raise Unresolvable("Invalid live segment")
                generation, number = match[2], int(match[3])
                if match[1] == "next":
                    generation, number = live.start_position((generation, number))
                elif not live.contains_position(generation, number):
                    raise Unresolvable("Live segment expired")
            return PlayMedia(f"/api/camera_review_live/{generation}/{number}.mp4", "video/mp4")
        if not cache or entity not in cache.entities or not EVENT_ID.fullmatch(event):
            raise Unresolvable("Camera or event unavailable")
        return PlayMedia(f"/api/camera_review/{entity}/{event}.mp4", "video/mp4")

    async def async_browse_media(self, item):
        # Protect remains the source of the catalog, times and thumbnails.
        return BrowseMediaSource(domain=DOMAIN, identifier=None, title=self.name,
            media_class=MediaClass.DIRECTORY, media_content_type="", can_play=False,
            can_expand=True, children=[])
