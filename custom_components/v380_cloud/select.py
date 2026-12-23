"""V380 floodlight mode selector: Auto/On/Off via its cloud relay."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import V380ConfigEntry, V380CloudCoordinator
from .api import AuthError, CameraUnavailableError, CloudDevice, CloudError, UnsupportedError
from .const import DOMAIN
from .commands import MAX_PRESETS, NIGHT_VISION_MODES, night_vision_packet, preset_packet
from .entity import V380ControlEntity, add_supported_entities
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
    def add_modes() -> None:
        new_devices = [device for device_id, device in coordinator.data.items()
                       if device_id not in known and supports_light(device)]
        known.update(device.device_id for device in new_devices)
        async_add_entities(V380FloodlightMode(entry, device) for device in new_devices)

    add_modes()
    entry.async_on_unload(coordinator.async_add_listener(add_modes))
    add_supported_entities(entry, async_add_entities, lambda device: (
        V380NightVision(entry, device), V380Preset(entry, device)))


class V380FloodlightMode(CoordinatorEntity[V380CloudCoordinator], SelectEntity):
    """Three native modes. The value is not read back from hardware."""

    _attr_has_entity_name = True
    _attr_translation_key = "floodlight_mode"
    _attr_options = ["Auto", "On", "Off"]
    _attr_icon = "mdi:spotlight-beam"

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry.runtime_data.coordinator, context=device.device_id)
        self._entry = entry
        self._device_id = device.device_id
        self._attr_unique_id = f"{entry.runtime_data.account_id}_{device.device_id}_floodlight_mode"
        self._attr_device_info = device_info(entry, device)

    @property
    def available(self) -> bool:
        return is_available(self._entry, self._device_id)

    @property
    def current_option(self) -> str | None:
        mode = self._entry.runtime_data.client.light_modes.get(self._device_id)
        return mode.title() if mode else None

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            raise ValueError("Invalid floodlight mode")
        await set_mode(self, option.lower())


class V380NightVision(V380ControlEntity, SelectEntity):
    """Last requested night vision mode; the camera gives no readback."""

    _attr_options = list(NIGHT_VISION_MODES)

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "night_vision")

    @property
    def current_option(self) -> str | None:
        return self._requested("night_vision")

    async def async_select_option(self, option: str) -> None:
        await self._async_command(night_vision_packet(option), "night_vision", option)
        self.async_write_ha_state()


class V380Preset(V380ControlEntity, SelectEntity):
    """Move to a position saved in V380 Pro. Saving stays in the app."""

    _attr_options = [str(number) for number in range(1, MAX_PRESETS + 1)]

    def __init__(self, entry: V380ConfigEntry, device: CloudDevice) -> None:
        super().__init__(entry, device, "preset")

    @property
    def current_option(self) -> str | None:
        """Unknown: the camera can be moved away from a preset at any time."""
        return None

    async def async_select_option(self, option: str) -> None:
        await self._async_command(preset_packet(int(option)))
