"""Exercise restart entities with real HA services and synthetic cloud actions."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("homeassistant")
from homeassistant.components import button as button_component
from homeassistant.components.button import ButtonDeviceClass
from homeassistant.components.button.const import DATA_COMPONENT
from homeassistant.const import EntityCategory, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from test_ha import _add_entry, _entry, _hass, _observe_reauth

from custom_components.v380_cloud import PLATFORMS, V380CloudCoordinator, V380RuntimeData
from custom_components.v380_cloud import button as button_platform
from custom_components.v380_cloud.api import (
    AuthError,
    CameraUnavailableError,
    CloudDevice,
    CloudError,
    UnsupportedError,
)
from custom_components.v380_cloud.const import DOMAIN
from custom_components.v380_cloud.control import RestartUncertainError

ROOT = Path(__file__).resolve().parents[1]


def _device(uid="12345678", *, online=None, kind=0):
    return CloudDevice(uid, "Fixture camera", online, {"type": kind})


@asynccontextmanager
async def _buttons(tmp_path, devices=None):
    """Use HA's real button platform, registry, service, and lifecycle."""
    async with _hass(tmp_path) as hass:
        dr.async_setup(hass)
        await dr.async_load(hass, load_empty=True)
        await er.async_load(hass, load_empty=True)
        entry = _entry(hass)
        await _add_entry(hass, entry)
        devices = devices if devices is not None else [_device()]
        client = SimpleNamespace(
            devices={device.device_id: device for device in devices},
            cached_devices_available=True,
            async_devices=AsyncMock(return_value=devices),
            async_restart=AsyncMock(),
            async_ptz=AsyncMock(),
            async_probe_alarm_feed=AsyncMock(return_value={"status": "empty", "event_count": 0, "event_fields": []}),
        )
        coordinator = V380CloudCoordinator(hass, entry, client)
        coordinator.async_set_updated_data(dict(client.devices))
        entry.runtime_data = V380RuntimeData(client, coordinator, "fixture-account")
        await button_component.async_setup(hass, {})
        component = hass.data[DATA_COMPONENT]
        # Skip unrelated HTTP/media/stream dependency setup. The entry's button
        # platform and HA's entity and service machinery are otherwise real.
        with patch(
            "homeassistant.helpers.entity_component.async_prepare_setup_platform",
            new=AsyncMock(return_value=button_platform),
        ):
            assert await component.async_setup_entry(entry)
        await hass.async_block_till_done()
        try:
            yield hass, entry, client, coordinator, component
        finally:
            await component.async_unload_entry(entry)


def test_restart_button_is_registered_on_camera_device_and_calls_action_once(tmp_path):
    async def run():
        async with _buttons(tmp_path) as (hass, entry, client, _, component):
            assert "button" in PLATFORMS
            entities = list(component.entities)
            assert len(entities) == 6
            button = next(e for e in entities if e.device_class is ButtonDeviceClass.RESTART)
            assert button.device_class is ButtonDeviceClass.RESTART
            assert button.entity_category is EntityCategory.CONFIG
            assert button.unique_id == "fixture-account_12345678_restart"
            assert button.available
            registry_entry = er.async_get(hass).async_get(button.entity_id)
            assert registry_entry.config_entry_id == entry.entry_id
            device_entry = dr.async_get(hass).async_get(registry_entry.device_id)
            assert device_entry.identifiers == {(DOMAIN, "fixture-account_12345678")}
            client.async_restart.assert_not_awaited()
            await hass.services.async_call(
                "button", "press", {"entity_id": button.entity_id}, blocking=True
            )
            client.async_restart.assert_awaited_once_with("12345678")
            assert hass.states.get(button.entity_id).state != "unknown"
    asyncio.run(run())


def test_restart_discovery_adds_new_supported_cameras_once_and_unloads(tmp_path):
    async def run():
        async with _buttons(tmp_path, []) as (hass, entry, client, coordinator, component):
            assert not list(component.entities)
            first, second = _device(), _device("87654321")
            unsupported = _device("99887766", kind=2)
            client.devices.update({device.device_id: device for device in (first, unsupported)})
            coordinator.async_set_updated_data(dict(client.devices))
            await hass.async_block_till_done()
            assert len(list(component.entities)) == 7
            client.devices[second.device_id] = second
            coordinator.async_set_updated_data(dict(client.devices))
            await hass.async_block_till_done()
            assert len(list(component.entities)) == 13
            # Coordinator listeners can be called for changes unrelated to
            # devices. Existing cameras must not acquire duplicate buttons.
            coordinator.async_update_listeners()
            await hass.async_block_till_done()
            assert len(list(component.entities)) == 13
            client.async_restart.assert_not_awaited()
        assert not list(component.entities)
        # HA retains unavailable registry placeholders for unloaded entities.
        assert all(state.state == STATE_UNAVAILABLE for state in hass.states.async_all("button"))
    asyncio.run(run())


def test_restart_remains_available_through_video_and_metadata_poll_failures(tmp_path):
    async def run():
        async with _buttons(tmp_path) as (hass, _, client, coordinator, component):
            button = next(e for e in component.entities if e.device_class is ButtonDeviceClass.RESTART)
            coordinator.async_set_update_error(CloudError("synthetic metadata outage"))
            await hass.async_block_till_done()
            assert button.available
            await hass.services.async_call(
                "button", "press", {"entity_id": button.entity_id}, blocking=True
            )
            client.async_restart.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize("state", ["offline", "removed", "unsupported", "closed"])
def test_restart_cannot_act_after_camera_or_account_becomes_unavailable(tmp_path, state):
    async def run():
        async with _buttons(tmp_path) as (hass, _, client, coordinator, component):
            button = next(e for e in component.entities if e.device_class is ButtonDeviceClass.RESTART)
            if state == "offline":
                client.devices["12345678"] = _device(online=False)
            elif state == "removed":
                client.devices.clear()
            elif state == "unsupported":
                client.devices["12345678"] = _device(kind=2)
            else:
                client.cached_devices_available = False
            coordinator.async_set_updated_data(dict(client.devices))
            await hass.async_block_till_done()
            assert not button.available
            assert hass.states.get(button.entity_id).state == STATE_UNAVAILABLE
            with pytest.raises(HomeAssistantError) as error:
                await button.async_press()
            assert error.value.translation_key == "restart_unavailable"
            await hass.services.async_call(
                "button", "press", {"entity_id": button.entity_id}, blocking=True
            )
            client.async_restart.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize("error_type,key", [
    (AuthError, "invalid_auth"),
    (UnsupportedError, "unsupported_restart"),
    (CameraUnavailableError, "camera_unavailable"),
    (RestartUncertainError, "restart_uncertain"),
    (CloudError, "restart_failed"),
])
def test_restart_errors_are_sanitized_and_never_repeat_action(tmp_path, error_type, key):
    async def run():
        async with _buttons(tmp_path) as (hass, entry, client, _, component):
            button = next(e for e in component.entities if e.device_class is ButtonDeviceClass.RESTART)
            secret = "untrusted-password-and-vendor-token"
            client.async_restart.side_effect = error_type(secret)
            with _observe_reauth() as reauth:
                with pytest.raises(HomeAssistantError) as error:
                    await hass.services.async_call(
                        "button", "press", {"entity_id": button.entity_id}, blocking=True
                    )
            assert error.value.translation_key == key
            assert secret not in str(error.value)
            assert error.value.__suppress_context__
            assert error.value.__cause__ is None
            assert reauth == ([(entry, hass)] if error_type is AuthError else [])
            client.async_restart.assert_awaited_once_with("12345678")
    asyncio.run(run())


def test_restart_translations_match_and_resolve_action_errors():
    strings = json.loads((ROOT / "custom_components/v380_cloud/strings.json").read_text())
    english = json.loads((ROOT / "custom_components/v380_cloud/translations/en.json").read_text())
    assert strings == english
    assert strings["entity"]["button"]["restart"]["name"] == "Restart"
    for key in ("restart_unavailable", "unsupported_restart", "restart_uncertain", "restart_failed"):
        assert strings["exceptions"][key]["message"]


def test_ptz_buttons_call_one_bounded_cloud_move(tmp_path):
    async def run():
        async with _buttons(tmp_path) as (hass, _, client, _, component):
            ptz_buttons = [
                entity for entity in component.entities
                if entity.unique_id and "_ptz_" in entity.unique_id
            ]
            assert len(ptz_buttons) == 4
            assert {
                entity.unique_id.rsplit("_ptz_", 1)[-1] for entity in ptz_buttons
            } == {"up", "down", "left", "right"}
            for entity in ptz_buttons:
                direction = entity.unique_id.rsplit("_ptz_", 1)[-1]
                await hass.services.async_call(
                    "button", "press", {"entity_id": entity.entity_id},
                    blocking=True,
                )
                client.async_ptz.assert_any_await("12345678", direction)
            assert client.async_ptz.await_count == 4
    asyncio.run(run())

def test_cloud_alarm_probe_is_explicit_and_never_automatically_polls(tmp_path):
    async def run():
        async with _buttons(tmp_path) as (hass, _, client, _, component):
            entity = next(e for e in component.entities if e.unique_id.endswith("_probe_cloud_alarms"))
            assert entity.entity_category is EntityCategory.DIAGNOSTIC
            client.async_probe_alarm_feed.assert_not_awaited()
            await hass.services.async_call(
                "button", "press", {"entity_id": entity.entity_id}, blocking=True
            )
            client.async_probe_alarm_feed.assert_awaited_once_with("12345678")
    asyncio.run(run())
