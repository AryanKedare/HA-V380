"""Shared behaviour of V380 camera control entities."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import V380CloudCoordinator, V380ConfigEntry
from .alarm_settings import AlarmSettingsUncertainError
from .api import AuthError, CameraUnavailableError, CloudDevice, CloudError, UnsupportedError
from .commands import supports_commands
from .const import DOMAIN


def control_error(key: str) -> HomeAssistantError:
    """Build a translated error without vendor details."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)


@callback
def add_supported_entities(
    entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[CloudDevice], Iterable[Entity]],
) -> None:
    """Add entities for existing and newly discovered legacy cameras."""
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def add() -> None:
        devices = [device for device_id, device in coordinator.data.items()
                   if device_id not in known and supports_commands(device)]
        known.update(device.device_id for device in devices)
        if entities := [entity for device in devices for entity in create(device)]:
            async_add_entities(entities)

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class V380ControlEntity(CoordinatorEntity[V380CloudCoordinator]):
    """A camera feature reached through its own short-lived cloud session."""

    _attr_has_entity_name = True

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice, key: str) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        base = f"{entry.runtime_data.account_id}_{device.device_id}"
        self._attr_translation_key = key
        self._attr_unique_id = f"{base}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)}, manufacturer="V380", name=device.name)

    @property
    def available(self) -> bool:
        client = self._entry.runtime_data.client
        device = client.devices.get(self._device_id)
        return bool(client.cached_devices_available and device is not None
                    and device.online is not False and supports_commands(device))

    async def _async_control(self, action: Awaitable[Any], failed: str = "control_failed") -> Any:
        """Await one client action, translating its errors for the user."""
        try:
            return await action
        except AuthError:
            self._entry.async_start_reauth(self.hass)
            raise control_error("invalid_auth") from None
        except CameraUnavailableError:
            raise control_error("camera_unavailable") from None
        except UnsupportedError:
            raise control_error("unsupported_control") from None
        except AlarmSettingsUncertainError:
            raise control_error("control_uncertain") from None
        except (CloudError, TimeoutError, OSError):
            raise control_error(failed) from None

    async def _async_command(self, packet: bytes, setting: str | None = None,
                             value: str | bool = True) -> None:
        await self._async_control(self._entry.runtime_data.client.async_command(
            self._device_id, packet, setting=setting, value=value))

    def _requested(self, setting: str) -> str | bool | None:
        return self._entry.runtime_data.client.requested_settings.get((self._device_id, setting))
