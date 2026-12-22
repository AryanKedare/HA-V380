"""Restart supported V380 cameras through their authenticated cloud transport."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import V380CloudCoordinator, V380ConfigEntry
from .api import AuthError, CameraUnavailableError, CloudDevice, CloudError, UnsupportedError
from .const import DOMAIN
from .control import RestartUncertainError, supports_restart
from .ptz import supports_ptz

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add restart buttons for existing and newly discovered supported cameras."""
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def async_add_buttons() -> None:
        new_devices = [
            device
            for device_id, device in coordinator.data.items()
            if device_id not in known and supports_restart(device)
        ]
        known.update(device.device_id for device in new_devices)
        async_add_entities(V380RestartButton(entry, device) for device in new_devices)

    async_add_buttons()
    entry.async_on_unload(coordinator.async_add_listener(async_add_buttons))

    ptz_known: set[str] = set()

    @callback
    def async_add_ptz_buttons() -> None:
        devices = [
            device for device_id, device in coordinator.data.items()
            if device_id not in ptz_known and supports_ptz(device)
        ]
        ptz_known.update(device.device_id for device in devices)
        async_add_entities(
            entity for device in devices
            for entity in (
                *(V380PTZButton(entry, device, direction)
                  for direction in ("up", "down", "left", "right")),
                V380SpeakerTestButton(entry, device),
            )
        )

    async_add_ptz_buttons()
    entry.async_on_unload(coordinator.async_add_listener(async_add_ptz_buttons))


class V380RestartButton(CoordinatorEntity[V380CloudCoordinator], ButtonEntity):
    """Send one camera restart request for each explicit button press."""

    _attr_has_entity_name = True
    _attr_translation_key = "restart"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        device_unique_id = f"{entry.runtime_data.account_id}_{device.device_id}"
        self._attr_unique_id = f"{device_unique_id}_restart"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_unique_id)},
            manufacturer="V380",
            name=device.name,
        )

    @property
    def available(self) -> bool:
        """Keep controls independent of video health and transient metadata polls."""
        client = self._entry.runtime_data.client
        device = client.devices.get(self._device_id)
        return (
            client.cached_devices_available
            and device is not None
            and device.online is not False
            and supports_restart(device)
        )

    async def async_press(self) -> None:
        """Request a restart once; an uncertain result must never trigger a retry."""
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_unavailable"
            )
        try:
            await self._entry.runtime_data.client.async_restart(self._device_id)
        except AuthError:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except CameraUnavailableError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_unavailable"
            ) from None
        except UnsupportedError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unsupported_restart"
            ) from None
        except RestartUncertainError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_uncertain"
            ) from None
        except CloudError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_failed"
            ) from None


class V380PTZButton(CoordinatorEntity[V380CloudCoordinator], ButtonEntity):
    """One bounded PTZ movement via a separate authenticated cloud session."""

    _attr_has_entity_name = True
    _ICONS = {
        "up": "mdi:arrow-up-bold",
        "down": "mdi:arrow-down-bold",
        "left": "mdi:arrow-left-bold",
        "right": "mdi:arrow-right-bold",
    }

    def __init__(
        self, entry: V380ConfigEntry, device: CloudDevice, direction: str
    ) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        self._direction = direction
        self._attr_translation_key = f"ptz_{direction}"
        self._attr_icon = self._ICONS[direction]
        base_id = f"{entry.runtime_data.account_id}_{device.device_id}"
        self._attr_unique_id = f"{base_id}_ptz_{direction}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base_id)},
            manufacturer="V380",
            name=device.name,
        )

    @property
    def available(self) -> bool:
        client = self._entry.runtime_data.client
        device = client.devices.get(self._device_id)
        return bool(
            client.cached_devices_available
            and device is not None
            and device.online is not False
            and supports_ptz(device)
        )

    async def async_press(self) -> None:
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ptz_unavailable"
            )
        try:
            await self._entry.runtime_data.client.async_ptz(
                self._device_id, self._direction
            )
        except AuthError:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except UnsupportedError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unsupported_ptz"
            ) from None
        except CameraUnavailableError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_unavailable"
            ) from None
        except (CloudError, TimeoutError, OSError):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ptz_failed"
            ) from None

class V380SpeakerTestButton(CoordinatorEntity[V380CloudCoordinator], ButtonEntity):
    """Only sends a short, low-volume test beep; no microphone capture."""

    _attr_has_entity_name = True
    _attr_translation_key = "speaker_test"
    _attr_icon = "mdi:volume-high"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        base = f"{entry.runtime_data.account_id}_{device.device_id}"
        self._attr_unique_id = f"{base}_speaker_test"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)}, manufacturer="V380", name=device.name
        )

    @property
    def available(self) -> bool:
        client = self._entry.runtime_data.client
        device = client.devices.get(self._device_id)
        return bool(
            client.cached_devices_available
            and device is not None
            and device.online is not False
            and supports_ptz(device)
        )

    async def async_press(self) -> None:
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="talk_unavailable"
            )
        try:
            await self._entry.runtime_data.client.async_test_speaker(self._device_id)
        except AuthError:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except UnsupportedError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unsupported_talk"
            ) from None
        except CameraUnavailableError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_unavailable"
            ) from None
        except (CloudError, TimeoutError, OSError):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="talk_failed"
            ) from None
