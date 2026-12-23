"""Carry a browser microphone to a camera speaker over Home Assistant's websocket."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.media_player import DATA_COMPONENT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import config_validation as cv

from .audio import PCMResampler
from .const import DOMAIN

CARD_URL = f"/{DOMAIN}/v380-talk-card.js"
_REGISTERED = f"{DOMAIN}_talk"
_QUEUE_CHUNKS = 64
_MAX_CHUNK = 65536
_IDLE_SECONDS = 15.0


async def async_register_talk(hass: HomeAssistant, version: str) -> None:
    """Register the command and dashboard card once per Home Assistant run."""
    if hass.data.get(_REGISTERED):
        return
    hass.data[_REGISTERED] = True
    websocket_api.async_register_command(hass, websocket_talk)
    if "frontend" in hass.config.components and hass.http is not None:
        path = Path(__file__).parent / "frontend" / "v380-talk-card.js"
        await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(path), True)])
        frontend.add_extra_js_url(hass, f"{CARD_URL}?v={version}")


class MicrophoneQueue:
    """Bounded microphone audio; drops the oldest sound instead of lagging."""

    def __init__(self, sample_rate: int) -> None:
        self._sample_rate = sample_rate
        self._chunks: asyncio.Queue[bytes] = asyncio.Queue(_QUEUE_CHUNKS)
        self._ended = False

    @callback
    def push(self, data: bytes) -> None:
        """Queue PCM; an empty chunk ends the talk after what is queued."""
        if self._ended or len(data) > _MAX_CHUNK:
            return
        self._ended = not data
        if self._chunks.full():
            self._chunks.get_nowait()
        self._chunks.put_nowait(data)

    async def source(self, sample_rate: int) -> AsyncIterator[bytes]:
        resampler = PCMResampler(self._sample_rate, sample_rate)
        while True:
            try:
                data = await asyncio.wait_for(self._chunks.get(), _IDLE_SECONDS)
            except TimeoutError:
                return
            if not data:
                return
            yield resampler.convert(data)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/talk",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("sample_rate"): vol.All(int, vol.Range(min=8000, max=96000)),
})
@websocket_api.async_response
async def websocket_talk(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Start talking; binary messages then carry mono 16-bit PCM."""
    from .media_player import V380Speaker

    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(entity_id=entity_id, permission=POLICY_CONTROL)
    component = hass.data.get(DATA_COMPONENT)
    speaker = component.get_entity(entity_id) if component else None
    if not isinstance(speaker, V380Speaker):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Not a V380 camera speaker")
        return
    if not speaker.available:
        connection.send_error(msg["id"], websocket_api.ERR_HOME_ASSISTANT_ERROR, "The camera is unavailable")
        return

    microphone = MicrophoneQueue(msg["sample_rate"])
    handler_id, unregister = connection.async_register_binary_handler(
        lambda _hass, _connection, data: microphone.push(data))
    current = asyncio.current_task()
    task: asyncio.Task[None] | None = None

    @callback
    def stop() -> None:
        """The browser unsubscribed or disconnected."""
        if task is not None:
            task.cancel()
        elif current is not None:
            current.cancel()

    connection.subscriptions[msg["id"]] = stop
    connection.send_result(msg["id"])
    try:
        try:
            task = await speaker.async_start_talk(microphone.source)
            connection.send_event(msg["id"], {"type": "ready", "handler_id": handler_id})
            await asyncio.wait({task})
            if not task.cancelled():
                task.result()
        except HomeAssistantError as err:
            connection.send_event(msg["id"], {"type": "error", "message": str(err)})
        else:
            connection.send_event(msg["id"], {"type": "ended"})
    finally:
        unregister()
        connection.subscriptions.pop(msg["id"], None)
