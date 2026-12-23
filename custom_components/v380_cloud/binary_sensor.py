"""Motion and person detection from the camera's V380 alarm messages."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import V380ConfigEntry
from .alarms import MOTION_KINDS, CloudAlarm
from .api import CloudDevice
from .entity import V380ControlEntity, add_supported_entities

PARALLEL_UPDATES = 0
# Alarms are single messages without an end; a new one extends the state.
CLEAR_AFTER_SECONDS = 30


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add detection sensors for each supported camera."""
    add_supported_entities(entry, async_add_entities, lambda device: (
        V380DetectionSensor(entry, device, "motion", MOTION_KINDS, BinarySensorDeviceClass.MOTION),
        V380DetectionSensor(entry, device, "person", frozenset({"person"}),
                            BinarySensorDeviceClass.OCCUPANCY),
    ))


class V380DetectionSensor(V380ControlEntity, BinarySensorEntity):
    """On for a short time after each matching alarm message."""

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice, key: str,
                 kinds: frozenset[str], device_class: BinarySensorDeviceClass) -> None:
        super().__init__(entry, device, key)
        self._kinds = kinds
        self._attr_device_class = device_class
        self._attr_is_on = False
        self._cancel_timer: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        return super().available and self._entry.runtime_data.alarms.reachable(self._device_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._entry.runtime_data.alarms.async_subscribe(
            self._device_id, self._async_alarms))
        self.async_on_remove(self._clear_timer)

    @callback
    def _clear_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _async_alarms(self, alarms: list[CloudAlarm]) -> None:
        if any(self._kinds.intersection(alarm.kinds) for alarm in alarms):
            self._clear_timer()
            self._attr_is_on = True
            self._cancel_timer = async_call_later(self.hass, CLEAR_AFTER_SECONDS, self._async_clear)
        self.async_write_ha_state()

    @callback
    def _async_clear(self, _now: Any) -> None:
        self._cancel_timer = None
        self._attr_is_on = False
        self.async_write_ha_state()
