"""V380 floodlight on/off control, with a separate Auto mode select."""

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import V380ConfigEntry, V380CloudCoordinator
from .api import AuthError, CameraUnavailableError, CloudDevice, CloudError, UnsupportedError
from .const import DOMAIN
from .light_control import supports_light

PARALLEL_UPDATES = 0


def is_available(entry: V380ConfigEntry, device_id: str) -> bool:
    client = entry.runtime_data.client
    device = client.devices.get(device_id)
    return bool(client.cached_devices_available and device is not None
                and device.online is not False and supports_light(device))


async def set_mode(entity, mode: str) -> None:
    if not entity.available:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="light_unavailable")
    try:
        await entity._entry.runtime_data.client.async_light_mode(entity._device_id, mode)
    except AuthError:
        entity._entry.async_start_reauth(entity.hass)
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from None
    except UnsupportedError:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="unsupported_light") from None
    except CameraUnavailableError:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_unavailable") from None
    except (CloudError, TimeoutError, OSError):
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="light_failed") from None
    entity.coordinator.async_update_listeners()


def device_info(entry: V380ConfigEntry, device: CloudDevice) -> DeviceInfo:
    base = f"{entry.runtime_data.account_id}_{device.device_id}"
    return DeviceInfo(identifiers={(DOMAIN, base)}, manufacturer="V380", name=device.name)

async def async_setup_entry(
    hass: HomeAssistant, entry: V380ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def add_lights() -> None:
        new_devices = [device for device_id, device in coordinator.data.items()
                       if device_id not in known and supports_light(device)]
        known.update(device.device_id for device in new_devices)
        async_add_entities(V380Floodlight(entry, device) for device in new_devices)

    add_lights()
    entry.async_on_unload(coordinator.async_add_listener(add_lights))


class V380Floodlight(CoordinatorEntity[V380CloudCoordinator], LightEntity):
    """Manual spotlight state; unknown when Auto, because no readback exists."""

    _attr_has_entity_name = True
    _attr_translation_key = "floodlight"
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF
    _attr_assumed_state = True

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        self._attr_unique_id = f"{entry.runtime_data.account_id}_{device.device_id}_floodlight"
        self._attr_device_info = device_info(entry, device)

    @property
    def available(self) -> bool:
        return is_available(self._entry, self._device_id)

    @property
    def is_on(self) -> bool | None:
        mode = self._entry.runtime_data.client.light_modes.get(self._device_id)
        return True if mode == "on" else False if mode == "off" else None

    async def async_turn_on(self, **kwargs) -> None:
        await set_mode(self, "on")

    async def async_turn_off(self, **kwargs) -> None:
        await set_mode(self, "off")
