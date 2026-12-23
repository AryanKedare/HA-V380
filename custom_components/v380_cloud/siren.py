"""The camera's built-in alarm sound."""

from __future__ import annotations

from typing import Any

from homeassistant.components.siren import ATTR_DURATION, SirenEntity, SirenEntityFeature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import V380ConfigEntry
from .api import CloudDevice
from .commands import MAX_SIREN_SECONDS, siren_packet
from .entity import V380ControlEntity, add_supported_entities

PARALLEL_UPDATES = 0
DEFAULT_SECONDS = 30


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one siren per supported camera."""
    add_supported_entities(entry, async_add_entities, lambda device: (V380Siren(entry, device),))


class V380Siren(V380ControlEntity, SirenEntity):
    """Sound the camera alarm for at most a minute; the camera stops by itself."""

    _attr_assumed_state = True
    _attr_supported_features = (
        SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.DURATION
    )

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "siren")
        self._attr_is_on = False
        self._cancel_timer: CALLBACK_TYPE | None = None

    @callback
    def _clear_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    async def async_turn_on(self, **kwargs: Any) -> None:
        seconds = max(1, min(MAX_SIREN_SECONDS, int(kwargs.get(ATTR_DURATION) or DEFAULT_SECONDS)))
        await self._async_command(siren_packet(True, seconds))
        self._clear_timer()
        self._attr_is_on = True
        self._cancel_timer = async_call_later(self.hass, seconds, self._async_finished)
        self.async_write_ha_state()

    @callback
    def _async_finished(self, _now: Any) -> None:
        self._cancel_timer = None
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(siren_packet(False))
        self._clear_timer()
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._clear_timer()
        await super().async_will_remove_from_hass()
