"""Resolve an event into an authenticated, range-capable MP4 endpoint."""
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
        if not cache or entity not in cache.entities or not EVENT_ID.fullmatch(event):
            raise Unresolvable("Camera or event unavailable")
        return PlayMedia(f"/api/camera_review/{entity}/{event}.mp4", "video/mp4")

    async def async_browse_media(self, item):
        # Protect remains the source of the catalog, times and thumbnails.
        return BrowseMediaSource(domain=DOMAIN, identifier=None, title=self.name,
            media_class=MediaClass.DIRECTORY, media_content_type="", can_play=False,
            can_expand=True, children=[])
