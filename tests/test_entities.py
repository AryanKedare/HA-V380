"""New camera entities with real Home Assistant services and a mocked cloud."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import wave

import pytest

pytest.importorskip("homeassistant")
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from test_ha import _add_entry, _entry, _hass, _observe_reauth

from custom_components.v380_cloud import PLATFORMS, V380CloudCoordinator, V380RuntimeData, talk_websocket
from custom_components.v380_cloud.alarm_settings import AlarmSettingsUncertainError
from custom_components.v380_cloud.alarms import ALARM_KINDS, CloudAlarm
from custom_components.v380_cloud.api import AuthError, CloudDevice, CloudError, UnsupportedError
from custom_components.v380_cloud import commands

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = ("binary_sensor", "event", "switch", "siren", "select", "button", "media_player")


@asynccontextmanager
async def _setup(tmp_path, *domains):
    async with _hass(tmp_path) as hass:
        dr.async_setup(hass)
        await dr.async_load(hass, load_empty=True)
        await er.async_load(hass, load_empty=True)
        hass.http = Mock()
        entry = _entry(hass)
        await _add_entry(hass, entry)
        device = CloudDevice("12345678", "Porch", None, {"type": 0})
        newer = CloudDevice("99", "New platform", None, {"type": 2})
        client = SimpleNamespace(
            devices={device.device_id: device, newer.device_id: newer}, cached_devices_available=True,
            light_modes={}, requested_settings={},
            async_devices=AsyncMock(return_value=[device, newer]),
            async_motion_alerts=AsyncMock(return_value=True), async_set_motion_alerts=AsyncMock(),
            async_new_alarms=AsyncMock(return_value=[]), async_command=AsyncMock(), async_talk=AsyncMock(),
        )
        coordinator = V380CloudCoordinator(hass, entry, client)
        coordinator.async_set_updated_data(dict(client.devices))
        entry.runtime_data = V380RuntimeData(client, coordinator, "acct")
        components = []
        for domain in domains:
            module = import_module(f"homeassistant.components.{domain}")
            await module.async_setup(hass, {})
            component = hass.data[import_module(f"homeassistant.components.{domain}.const").DATA_COMPONENT
                                  if domain in ("button", "media_player") else domain]
            platform = import_module(f"custom_components.v380_cloud.{domain}")
            with patch("homeassistant.helpers.entity_component.async_prepare_setup_platform",
                       new=AsyncMock(return_value=platform)):
                assert await component.async_setup_entry(entry)
            components.append(component)
        await hass.async_block_till_done(wait_background_tasks=True)

        async def call(domain, service, name, **data):
            entity_id = er.async_get(hass).async_get_entity_id(domain, "v380_cloud", f"acct_12345678_{name}")
            await hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)

        def state(domain, name):
            entity_id = er.async_get(hass).async_get_entity_id(domain, "v380_cloud", f"acct_12345678_{name}")
            return hass.states.get(entity_id)

        try:
            yield SimpleNamespace(hass=hass, entry=entry, client=client, call=call, state=state,
                                  alarms=entry.runtime_data.alarms)
        finally:
            for component in components:
                await component.async_unload_entry(entry)


def test_every_platform_is_loaded_and_only_legacy_cameras_get_entities(tmp_path):
    async def run():
        assert set(DOMAINS) <= {str(platform) for platform in PLATFORMS}
        async with _setup(tmp_path, *DOMAINS) as env:
            entries = er.async_get(env.hass).entities.values()
            assert all("_12345678_" in entry.unique_id for entry in entries)
            strings = json.loads((ROOT / "custom_components/v380_cloud/strings.json").read_text())
            for entry in entries:
                assert strings["entity"][entry.domain][entry.translation_key]["name"]
            events = strings["entity"]["event"]["alarm"]["state_attributes"]["event_type"]["state"]
            assert set(events) == set(ALARM_KINDS)
    asyncio.run(run())


def test_alarms_drive_motion_person_and_event(tmp_path):
    async def run():
        async with _setup(tmp_path, "binary_sensor", "event") as env:
            assert env.state("binary_sensor", "motion").state == "off"
            env.client.async_new_alarms.return_value = [CloudAlarm(5, ("motion",), 1_700_000_000_000)]
            await env.alarms.async_poll()
            env.client.async_new_alarms.assert_awaited_once_with("12345678")  # One shared request.
            assert env.state("binary_sensor", "motion").state == "on"
            assert env.state("binary_sensor", "person").state == "off"
            event = env.state("event", "alarm")
            assert event.attributes["event_type"] == "motion"
            assert event.attributes["camera_time"].startswith("2023-11-14")
            env.client.async_new_alarms.return_value = [CloudAlarm(6, ("motion", "person"), 0, "Someone")]
            await env.alarms.async_poll()
            assert env.state("binary_sensor", "person").state == "on"
            assert env.state("event", "alarm").attributes["summary"] == "Someone"
            with patch("custom_components.v380_cloud.binary_sensor.CLEAR_AFTER_SECONDS", 0.01):
                await env.alarms.async_poll()
            await asyncio.sleep(0.05)
            assert env.state("binary_sensor", "motion").state == "off"
    asyncio.run(run())


def test_detection_becomes_unavailable_after_repeated_failures_and_recovers(tmp_path):
    async def run():
        async with _setup(tmp_path, "binary_sensor") as env:
            env.client.async_new_alarms.side_effect = CloudError
            for _ in range(3):
                await env.alarms.async_poll()
            assert env.state("binary_sensor", "motion").state == "off"
            await env.alarms.async_poll()
            assert env.state("binary_sensor", "motion").state == "unavailable"
            env.client.async_new_alarms.side_effect = None
            await env.alarms.async_poll()
            assert env.state("binary_sensor", "motion").state == "off"
        assert env.alarms._cancel is None  # Polling stops with the last entity.
    asyncio.run(run())


def test_motion_alerts_switch_reads_writes_and_reports_uncertainty(tmp_path):
    async def run():
        async with _setup(tmp_path, "switch") as env:
            assert env.state("switch", "motion_alerts").state == "on"
            await env.call("switch", "turn_off", "motion_alerts")
            env.client.async_set_motion_alerts.assert_awaited_once_with("12345678", False)
            assert env.state("switch", "motion_alerts").state == "off"
            for error, key in ((AlarmSettingsUncertainError, "control_uncertain"),
                               (UnsupportedError, "unsupported_control"), (CloudError, "control_failed")):
                env.client.async_set_motion_alerts.side_effect = error("vendor secret")
                with pytest.raises(HomeAssistantError) as caught:
                    await env.call("switch", "turn_on", "motion_alerts")
                assert caught.value.translation_key == key
                assert "vendor secret" not in str(caught.value)
                assert env.state("switch", "motion_alerts").state == "unknown"
    asyncio.run(run())


def test_commands_from_switch_select_button_and_siren(tmp_path):
    async def run():
        async with _setup(tmp_path, "switch", "select", "button", "siren") as env:
            await env.call("switch", "turn_on", "motion_tracking")
            await env.call("select", "select_option", "night_vision", option="auto")
            await env.call("select", "select_option", "preset", option="3")
            await env.call("button", "press", "flip_image")
            await env.call("siren", "turn_on", "siren", duration=5)
            assert env.state("siren", "siren").state == "on"
            await env.call("siren", "turn_off", "siren")
            assert env.state("siren", "siren").state == "off"
            assert [call.args[1] for call in env.client.async_command.await_args_list] == [
                commands.tracking_packet(True), commands.night_vision_packet("auto"),
                commands.preset_packet(3), commands.flip_packet(),
                commands.siren_packet(True, 5), commands.siren_packet(False)]
            with patch.object(env.entry, "async_start_reauth") as reauth:
                env.client.async_command.side_effect = AuthError
                with pytest.raises(HomeAssistantError):
                    await env.call("siren", "turn_on", "siren")
                reauth.assert_called_once()
            assert env.state("siren", "siren").state == "off"
    asyncio.run(run())


def _fake_talk(received, hold=None):
    async def talk(device_id, source, *, started=None):
        started.set()
        async for chunk in source(8000):
            received.extend(chunk)
        if hold is not None:
            await hold.wait()
    return talk


def test_speaker_plays_media_and_can_be_stopped(tmp_path):
    async def run():
        path = tmp_path / "chime.wav"
        with wave.open(str(path), "wb") as file:
            file.setnchannels(1); file.setsampwidth(2); file.setframerate(16000)
            file.writeframes(b"\x10\x00" * 16000)
        async with _setup(tmp_path, "media_player") as env:
            received, hold = bytearray(), asyncio.Event()
            env.client.async_talk = _fake_talk(received, hold)
            from custom_components.v380_cloud import media_player
            decode = media_player.decode_media
            with patch.object(media_player, "decode_media",
                              lambda url, **kwargs: decode(str(path), **kwargs)):
                await env.call("media_player", "play_media", "speaker",
                               media_content_type="music", media_content_id="http://ha.invalid/chime.wav")
            await asyncio.sleep(0.05)
            assert env.state("media_player", "speaker").state == "playing"
            assert abs(len(received) - 16000) < 200  # One second at 8 kHz, 16 bit.
            await env.call("media_player", "media_stop", "speaker")
            assert env.state("media_player", "speaker").state == "idle"
    asyncio.run(run())


def test_speaker_rejects_local_files_and_reports_refusal(tmp_path):
    async def run():
        async with _setup(tmp_path, "media_player") as env:
            env.client.async_talk = AsyncMock(side_effect=CloudError)
            for media, key in (("file:///etc/hosts", "unsupported_audio"),
                               ("http://127.0.0.1:9/none.mp3", "unsupported_audio")):
                with pytest.raises(HomeAssistantError) as caught:
                    await env.call("media_player", "play_media", "speaker",
                                   media_content_type="music", media_content_id=media)
                assert caught.value.translation_key == key
            env.client.async_talk.assert_not_called()
            with patch("custom_components.v380_cloud.media_player.decode_media", return_value=b"\0\0"):
                with pytest.raises(HomeAssistantError) as caught:
                    await env.call("media_player", "play_media", "speaker",
                                   media_content_type="music", media_content_id="http://ha.invalid/a.mp3")
            assert caught.value.translation_key == "talk_failed"
            assert env.state("media_player", "speaker").state == "idle"
    asyncio.run(run())


class Connection:
    """The parts of an ActiveConnection that a binary command uses."""

    def __init__(self, allowed=True):
        self.user = SimpleNamespace(permissions=SimpleNamespace(check_entity=lambda *_: allowed))
        self.subscriptions, self.handler, self.sent = {}, None, []

    def async_register_binary_handler(self, handler):
        self.handler = handler
        return 7, lambda: setattr(self, "handler", None)

    def send_result(self, msg_id, result=None): self.sent.append("result")
    def send_error(self, msg_id, code, message): self.sent.append(code)
    def send_event(self, msg_id, event): self.sent.append(event)


def test_browser_microphone_reaches_the_speaker(tmp_path):
    async def run():
        handler = talk_websocket.websocket_talk.__wrapped__
        async with _setup(tmp_path, "media_player") as env:
            entity_id = env.state("media_player", "speaker").entity_id
            msg = {"id": 1, "type": "v380_cloud/talk", "entity_id": entity_id, "sample_rate": 48000}
            received = bytearray()
            env.client.async_talk = _fake_talk(received)
            connection = Connection()
            task = asyncio.create_task(handler(env.hass, connection, msg))
            await asyncio.sleep(0.05)
            assert connection.sent == ["result", {"type": "ready", "handler_id": 7}]
            for _ in range(10):
                connection.handler(env.hass, connection, b"\x10\x00" * 4800)
            connection.handler(env.hass, connection, b"")
            await asyncio.wait_for(task, 2)
            assert connection.sent[-1] == {"type": "ended"}
            assert abs(len(received) - 16000) < 200
            assert connection.handler is None and not connection.subscriptions

            # Closing the dashboard hangs up at once.
            hold = asyncio.Event()
            env.client.async_talk = _fake_talk(bytearray(), hold)
            connection = Connection()
            task = asyncio.create_task(handler(env.hass, connection, msg))
            await asyncio.sleep(0.05)
            connection.handler(env.hass, connection, b"")
            connection.subscriptions[1]()
            await asyncio.wait_for(task, 2)
            assert env.state("media_player", "speaker").state == "idle"

            env.client.async_talk = AsyncMock(side_effect=CloudError)
            connection = Connection()
            await handler(env.hass, connection, msg)
            assert connection.sent[-1]["type"] == "error" and connection.sent[-1]["message"]

            connection = Connection()
            await handler(env.hass, connection, {**msg, "entity_id": "media_player.other"})
            assert connection.sent == ["not_found"]
            with pytest.raises(Unauthorized):
                await handler(env.hass, Connection(allowed=False), msg)
    asyncio.run(run())


def test_talk_card_is_served_and_registered_once(tmp_path):
    async def run():
        async with _hass(tmp_path) as hass:
            hass.http = Mock(async_register_static_paths=AsyncMock())
            hass.config.components.add("frontend")
            with patch.object(talk_websocket.frontend, "add_extra_js_url") as add:
                await talk_websocket.async_register_talk(hass, "9")
                await talk_websocket.async_register_talk(hass, "9")
            add.assert_called_once_with(hass, "/v380_cloud/v380-talk-card.js?v=9")
            path = hass.http.async_register_static_paths.await_args.args[0][0]
            assert Path(path.path).read_text().startswith("// Hold-to-talk")
            assert "v380_cloud/talk" in hass.data["websocket_api"]
    asyncio.run(run())
