"""Poll the V380 alarm service while an entity is listening."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .alarms import CloudAlarm
from .api import CloudError, V380CloudClient

POLL_INTERVAL = timedelta(seconds=15)
_MAX_CONCURRENT = 4

type AlarmListener = Callable[[list[CloudAlarm]], None]


class V380AlarmPoller:
    """Share one request per camera between its motion and event entities."""

    def __init__(self, hass: HomeAssistant, client: V380CloudClient) -> None:
        self._hass = hass
        self._client = client
        self._listeners: dict[str, list[AlarmListener]] = {}
        self._failures: dict[str, int] = {}
        self._cancel: CALLBACK_TYPE | None = None
        self._polling = False
        self._limit = asyncio.Semaphore(_MAX_CONCURRENT)

    def reachable(self, device_id: str) -> bool:
        """Tolerate brief outages before reporting detection as unavailable."""
        return self._failures.get(device_id, 0) < 4

    @callback
    def async_subscribe(self, device_id: str, listener: AlarmListener) -> CALLBACK_TYPE:
        """Listen for one camera; polling runs only while someone listens."""
        self._listeners.setdefault(device_id, []).append(listener)
        if self._cancel is None:
            self._cancel = async_track_time_interval(
                self._hass, self.async_poll, POLL_INTERVAL, cancel_on_shutdown=True)

        @callback
        def unsubscribe() -> None:
            listeners = self._listeners.get(device_id, [])
            if listener in listeners:
                listeners.remove(listener)
            if not listeners:
                self._listeners.pop(device_id, None)
            if not self._listeners and self._cancel is not None:
                self._cancel()
                self._cancel = None

        return unsubscribe

    async def async_poll(self, _now: datetime | None = None) -> None:
        """Check every subscribed camera once, skipping overlapping runs."""
        if self._polling:
            return
        self._polling = True
        try:
            await asyncio.gather(*(self._poll_camera(device_id) for device_id in tuple(self._listeners)))
        finally:
            self._polling = False

    async def _poll_camera(self, device_id: str) -> None:
        was_reachable = self.reachable(device_id)
        alarms: list[CloudAlarm] = []
        try:
            async with self._limit:
                # Known cameras only: a removed one must not trigger a catalog
                # refresh every few seconds.
                if device_id not in self._client.devices:
                    return
                alarms = await self._client.async_new_alarms(device_id)
        except CloudError:
            self._failures[device_id] = min(self._failures.get(device_id, 0) + 1, 1000)
        else:
            self._failures[device_id] = 0
        if alarms or was_reachable != self.reachable(device_id):
            for listener in tuple(self._listeners.get(device_id, ())):
                listener(alarms)
