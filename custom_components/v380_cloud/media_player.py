"""The camera's speaker: announcements, text-to-speech and live talk."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseMedia, MediaPlayerDeviceClass, MediaPlayerEntity, MediaPlayerEntityFeature,
    MediaPlayerState, MediaType, async_process_play_media_url,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import V380ConfigEntry
from .api import CloudDevice
from .audio import TRACK_SAMPLE_RATE, PCMResampler, decode_media
from .entity import V380ControlEntity, add_supported_entities, control_error
from .talk import MAX_TALK_SECONDS, AudioSource

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one speaker per supported camera."""
    add_supported_entities(entry, async_add_entities, lambda device: (V380Speaker(entry, device),))


def pcm_source(pcm: bytes) -> AudioSource:
    """Yield decoded audio at whichever rate the camera uses."""

    async def source(sample_rate: int) -> AsyncIterator[bytes]:
        data = await asyncio.get_running_loop().run_in_executor(
            None, PCMResampler(TRACK_SAMPLE_RATE, sample_rate).convert, pcm)
        yield data

    return source


class V380Speaker(V380ControlEntity, MediaPlayerEntity):
    """Play one bounded sound at a time through the camera."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_media_content_type = MediaType.MUSIC
    _attr_state = MediaPlayerState.IDLE
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        | MediaPlayerEntityFeature.BROWSE_MEDIA | MediaPlayerEntityFeature.STOP
    )

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "speaker")
        self._talk: asyncio.Task[None] | None = None
        self._start_lock = asyncio.Lock()

    async def async_play_media(self, media_type: MediaType | str, media_id: str, **kwargs: Any) -> None:
        """Decode first, so that a bad file never opens a camera session."""
        if not self.available:
            raise control_error("camera_unavailable")
        if media_source.is_media_source_id(media_id):
            resolved = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
            media_id = resolved.url
        url = async_process_play_media_url(self.hass, media_id)
        if urlsplit(url).scheme not in ("http", "https"):
            raise control_error("unsupported_audio")
        try:
            pcm = await self.hass.async_add_executor_job(
                lambda: decode_media(url, max_seconds=MAX_TALK_SECONDS))
        except (OSError, ValueError):  # PyAV errors derive from these.
            raise control_error("unsupported_audio") from None
        if not pcm:
            raise control_error("unsupported_audio")
        await self.async_start_talk(pcm_source(pcm))

    async def async_start_talk(self, source: AudioSource) -> asyncio.Task[None]:
        """Replace any current audio; return once the camera accepts the new one."""
        async with self._start_lock:
            await self._async_stop_talk()
            started = asyncio.Event()
            task = self._entry.async_create_background_task(
                self.hass, self._async_talk(source, started), "v380_cloud speaker")
            self._talk = task
            waiter = asyncio.create_task(started.wait())
            try:
                await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
            except BaseException:
                task.cancel()
                raise
            finally:
                waiter.cancel()
            if task.done() and not started.is_set():
                if task.cancelled():
                    raise control_error("talk_failed")
                task.result()  # Raises the translated reason.
            return task

    async def _async_talk(self, source: AudioSource, started: asyncio.Event) -> None:
        async def mark_playing() -> None:
            await started.wait()
            self._attr_state = MediaPlayerState.PLAYING
            self.async_write_ha_state()

        marker = asyncio.create_task(mark_playing())
        try:
            await self._async_control(self._entry.runtime_data.client.async_talk(
                self._device_id, source, started=started), "talk_failed")
        finally:
            marker.cancel()
            self._attr_state = MediaPlayerState.IDLE
            if self.hass is not None and self.platform is not None:
                self.async_write_ha_state()

    async def _async_stop_talk(self) -> None:
        task, self._talk = self._talk, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def async_media_stop(self) -> None:
        await self._async_stop_talk()

    async def async_will_remove_from_hass(self) -> None:
        await self._async_stop_talk()
        await super().async_will_remove_from_hass()

    async def async_browse_media(
        self, media_content_type: MediaType | str | None = None, media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Offer Home Assistant's audio sources."""
        return await media_source.async_browse_media(
            self.hass, media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"))
