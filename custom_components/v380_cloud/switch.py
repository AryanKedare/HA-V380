"""Motion alerts and motion tracking switches."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import V380ConfigEntry
from .api import CloudDevice, CloudError
from .commands import tracking_packet
from .entity import V380ControlEntity, add_supported_entities

PARALLEL_UPDATES = 0
# Each read opens a camera session, so keep it rare. This is not HA polling,
# which would also re-read immediately after every switch.
READ_INTERVAL = timedelta(minutes=30)


async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches of each supported camera."""
    add_supported_entities(entry, async_add_entities, lambda device: (
        V380MotionAlertsSwitch(entry, device), V380MotionTrackingSwitch(entry, device)))


class V380MotionAlertsSwitch(V380ControlEntity, SwitchEntity):
    """The camera's own alarm switch, as shown in V380 Pro."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "motion_alerts")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(
            self.hass, self._async_read, READ_INTERVAL, cancel_on_shutdown=True))
        self._entry.async_create_background_task(
            self.hass, self._async_read(), "v380_cloud motion alerts")

    async def _async_read(self, _now: datetime | None = None) -> None:
        """Keep the last known state when a camera cannot be read."""
        if not self.available:
            return
        try:
            enabled = await self._entry.runtime_data.client.async_motion_alerts(self._device_id)
        except (CloudError, TimeoutError, OSError):
            return
        self._attr_is_on = enabled
        self.async_write_ha_state()

    async def _async_set(self, enabled: bool) -> None:
        try:
            await self._async_control(
                self._entry.runtime_data.client.async_set_motion_alerts(self._device_id, enabled))
        except BaseException:
            self._attr_is_on = None  # The camera may or may not have changed.
            self.async_write_ha_state()
            raise
        self._attr_is_on = enabled
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)


class V380MotionTrackingSwitch(V380ControlEntity, SwitchEntity):
    """Let a pan/tilt camera follow movement; the camera gives no readback."""

    _attr_assumed_state = True

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "motion_tracking")

    @property
    def is_on(self) -> bool | None:
        return self._requested("motion_tracking")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_command(tracking_packet(True), "motion_tracking", True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(tracking_packet(False), "motion_tracking", False)
        self.async_write_ha_state()
