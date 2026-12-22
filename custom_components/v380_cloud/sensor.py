"""Sanitized diagnostic state for authenticated V380 alarm-history probing.

No event contents, pictures, account tokens or camera IDs appear in attributes.
This is NOT a motion binary sensor; it must not trigger HomeKit recording.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import V380ConfigEntry, V380CloudCoordinator
from .account import CloudDevice
from .alarm_v2 import supports_alarm_probe
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def add_sensors() -> None:
        new = [device for device_id, device in coordinator.data.items()
               if device_id not in known and supports_alarm_probe(device_id)]
        known.update(device.device_id for device in new)
        async_add_entities(V380AlarmProbeSensor(entry, device) for device in new)

    add_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_sensors))


class V380AlarmProbeSensor(CoordinatorEntity[V380CloudCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "cloud_alarm_probe"
    _attr_icon = "mdi:bell-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        base = f"{entry.runtime_data.account_id}_{device.device_id}"
        self._attr_unique_id = f"{base}_cloud_alarm_probe"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)}, manufacturer="V380", name=device.name
        )

    @property
    def available(self) -> bool:
        client = self._entry.runtime_data.client
        return bool(client.cached_devices_available
                    and self._device_id in client.devices)

    @property
    def native_value(self) -> str:
        value = self._entry.runtime_data.client.alarm_probe_results.get(self._device_id)
        return value["status"] if value else "not_run"

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        value = self._entry.runtime_data.client.alarm_probe_results.get(self._device_id)
        if not value:
            return {}
        return {"event_count": value["event_count"],
                "event_fields": value["event_fields"]}
