"""One event per V380 alarm message, for automations."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import V380ConfigEntry
from .alarms import ALARM_KINDS, CloudAlarm
from .api import CloudDevice
from .entity import V380ControlEntity, add_supported_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one alarm event entity per supported camera."""
    add_supported_entities(entry, async_add_entities, lambda device: (V380AlarmEvent(entry, device),))


class V380AlarmEvent(V380ControlEntity, EventEntity):
    """Report the kind of each new alarm the camera sends to V380."""

    _attr_event_types = ALARM_KINDS

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "alarm")

    @property
    def available(self) -> bool:
        return super().available and self._entry.runtime_data.alarms.reachable(self._device_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._entry.runtime_data.alarms.async_subscribe(
            self._device_id, self._async_alarms))

    @callback
    def _async_alarms(self, alarms: list[CloudAlarm]) -> None:
        for alarm in alarms:
            attributes: dict[str, object] = {"detected": list(alarm.kinds)}
            if 0 < alarm.time_ms < 4_102_444_800_000:
                attributes["camera_time"] = dt_util.utc_from_timestamp(alarm.time_ms / 1000).isoformat()
            if alarm.summary:
                attributes["summary"] = alarm.summary
            self._trigger_event(alarm.kinds[0], attributes)
            self.async_write_ha_state()
        if not alarms:
            self.async_write_ha_state()
