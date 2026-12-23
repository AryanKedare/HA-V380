"""Alarm messages, alarm switch and one-shot commands; nothing leaves this host."""

import base64
import hashlib
import importlib
import json
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PKG = "_v380_alarm_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
alarms = importlib.import_module(PKG + ".alarms")
settings = importlib.import_module(PKG + ".alarm_settings")
api = importlib.import_module(PKG + ".api")
commands = importlib.import_module(PKG + ".commands")
control = importlib.import_module(PKG + ".control")
live = importlib.import_module(PKG + ".live")

METADATA = {"device_id": 42, "type": 0, "device_account": "admin",
            "device_password": base64.b64encode(b"secret").decode()}
KEY = b"0123456789abcdef"


def reply(*rows, result=1, desc=100):
    return base64.b64encode(json.dumps({"code": 0, "result": result, "desc": desc,
                                        "value": list(rows)}).encode())


def row(alarm_id, kind=2, time_ms=1000, **extra):
    return {"id": alarm_id, "did": 42, "type": kind, "itime": time_ms, **extra}


def alarm_reply(main=1000, has_alarm=1000, result=1001):
    data = bytearray(412)
    struct.pack_into("<II", data, 0, 221, result)
    struct.pack_into("<II", data, 32, has_alarm, main)
    return bytes(data)


class AlarmMessageTests(unittest.TestCase):
    def test_request_matches_the_app_without_a_cleartext_password(self):
        fields = alarms.alarm_request(api.CloudDevice("42", "Fixture", metadata=METADATA), 123)
        self.assertEqual(fields["type"], "1")
        body = json.loads(base64.b64decode(fields["param"]))
        self.assertEqual(body, {
            "ftime": 123, "did": 42, "count": 10, "type": 0, "usr": base64.b64encode(b"admin").decode(),
            "key": "", "pwd": hashlib.md5(b"secret").hexdigest(), "version": 0,
            "filter_tag": [], "filter_summary": ""})

    def test_alarm_kinds_order_and_foreign_rows(self):
        found, code = alarms.parse_alarms(reply(
            row(3, 8, 3000), row(1, 2, 1000), row(2, 999, 2000),
            {**row(4), "did": 43}, "junk", row(0),
            row(5, 2, 5000, custom={"ai_detect": {"ai_tag": ["Person", "x"], "ai_summary": "At the door"}}),
            row(6, 0, 6000, platform=1, service=2), row(7, 0, 7000, platform=1, event=1001),
        ), "42")
        self.assertEqual(code, 100)
        self.assertEqual([(a.alarm_id, a.kinds) for a in found], [
            (1, ("motion",)), (2, ("other",)), (3, ("person",)), (5, ("motion", "person")),
            (6, ("person",)), (7, ("doorbell",))])
        self.assertEqual(found[3].summary, "At the door")
        for alarm in found:
            self.assertLessEqual(set(alarm.kinds), set(alarms.ALARM_KINDS))

    def test_no_alarms_and_invalid_replies(self):
        self.assertEqual(alarms.parse_alarms(reply(result=0, desc=7), "42"), ([], 7))
        for body in (b"", b"<html>", base64.b64encode(b"[]")):
            with self.assertRaises(api.CloudError):
                alarms.parse_alarms(body, "42")


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = api.V380CloudClient(None, "account", "password")
        self.client.account_id, self.client.access_token = "account", "token"
        self.client.devices = {"42": api.CloudDevice("42", "Fixture", metadata=METADATA)}

    async def asyncTearDown(self):
        await self.client.async_close()

    async def test_first_poll_is_a_baseline_then_each_alarm_is_reported_once(self):
        def alarm(number, time_ms):
            return alarms.CloudAlarm(number, ("motion",), time_ms)
        future = 9_999_999_999_999
        fetch = AsyncMock(side_effect=[
            ([alarm(1, 1000)], 100), ([alarm(1, 1000), alarm(2, future)], 100), ([alarm(2, future)], 100)])
        with patch.object(alarms, "async_fetch_alarms", fetch):
            self.assertEqual(await self.client.async_new_alarms("42"), [])
            self.assertEqual([a.alarm_id for a in await self.client.async_new_alarms("42")], [2])
            self.assertEqual(await self.client.async_new_alarms("42"), [])
        self.assertEqual(fetch.await_args_list[1].args[2], 1000)
        # A camera clock in the future must not hide later alarms.
        self.assertLess(fetch.await_args_list[2].args[2], future)

    async def test_command_is_remembered_only_after_success_and_blocks_others(self):
        packet = commands.tracking_packet(True)
        with patch.object(commands.CloudCommandClient, "async_send", AsyncMock(side_effect=api.CloudError)):
            with self.assertRaises(api.CloudError):
                await self.client.async_command("42", packet, setting="motion_tracking", value=True)
        self.assertEqual(self.client.requested_settings, {})
        with patch.object(commands.CloudCommandClient, "async_send", AsyncMock()) as send:
            await self.client.async_command("42", packet, setting="motion_tracking", value=True)
            send.assert_awaited_once_with(packet)
        self.assertEqual(self.client.requested_settings, {("42", "motion_tracking"): True})
        self.client._moving_devices.add("42")
        for action in (self.client.async_command("42", packet), self.client.async_motion_alerts("42"),
                       self.client.async_set_motion_alerts("42", True)):
            with self.assertRaises(api.CloudError):
                await action
        self.client._moving_devices.clear()
        self.client._commanding_devices.add("42")
        for action in (self.client.async_ptz("42", "up"), self.client.async_light_mode("42", "on"),
                       self.client.async_restart("42")):
            with self.assertRaises(api.CloudError):
                await action
        self.client._commanding_devices.clear()
        self.assertFalse(self.client._control_sessions)

    async def test_camera_credential_errors_do_not_reauthenticate_the_account(self):
        with patch.object(commands.CloudCommandClient, "async_send", AsyncMock(side_effect=api.AuthError)):
            with self.assertRaises(api.CloudError) as caught:
                await self.client.async_command("42", commands.flip_packet())
        self.assertNotIsInstance(caught.exception, api.AuthError)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_packets(self):
        unpack = struct.unpack_from
        for packet, expected in (
            (commands.siren_packet(True, 30), (185, 1001, 30)),
            (commands.siren_packet(False), (185, 1002, 30)),
            (commands.tracking_packet(True), (199, 1002, 1100)),
            (commands.tracking_packet(False), (199, 1002, 1101)),
            (commands.preset_packet(1), (171, 103, 0)),
            (commands.preset_packet(8), (171, 103, 7)),
            (commands.flip_packet(), (190, 1000, 0)),
        ):
            self.assertEqual(len(packet), 16)
            self.assertEqual(unpack("<III", packet), expected)
        for mode, value in (("on", 1001), ("off", 1002), ("auto", 1003)):
            packet = commands.night_vision_packet(mode)
            self.assertEqual((len(packet), unpack("<IIBI", packet)), (16, (197, value, 1, 0)))
        for call in (lambda: commands.siren_packet(True, 61), lambda: commands.siren_packet(True, True),
                     lambda: commands.preset_packet(0), lambda: commands.preset_packet(9),
                     lambda: commands.night_vision_packet("disco")):
            with self.assertRaises(ValueError):
                call()

    async def _send(self, writer):
        client = commands.CloudCommandClient({"device_id": 42, "type": 0}, "")

        async def open_relay(host, login):
            opened.append(host)
            client._writer = writer
            return None, 0

        opened = []
        with patch.object(client, "async_relays", AsyncMock(return_value=["one.invalid", "two.invalid"])), \
             patch.object(client, "_login", AsyncMock(return_value={"version": 31})), \
             patch.object(client, "_start_relay", side_effect=open_relay), \
             patch.object(sys.modules[PKG + ".relay_session"], "SETTLE_DELAY", 0):
            try:
                await client.async_send(commands.flip_packet())
            finally:
                await client.async_close()
        return opened

    async def test_command_is_sent_once_and_never_replayed(self):
        class Writer:
            def __init__(self, error=None):
                self.packets, self.error, self.closed = [], error, False
            def write(self, data): self.packets.append(data)
            async def drain(self):
                if self.error: raise self.error
            def close(self): self.closed = True
            async def wait_closed(self): pass

        writer = Writer()
        self.assertEqual(await self._send(writer), ["one.invalid"])
        self.assertEqual((writer.packets, writer.closed), ([commands.flip_packet()], True))
        broken = Writer(ConnectionResetError())
        with self.assertRaises(api.CloudError):
            await self._send(broken)
        self.assertEqual(len(broken.packets), 1)


class AlarmSwitchTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_requests(self):
        cipher = live.double_encrypt(b"secret", KEY)
        state = settings.alarm_state_request(METADATA, "secret", KEY)
        self.assertEqual((len(state), struct.unpack_from("<I", state)[0]), (256, 121))
        self.assertEqual(struct.unpack_from("<I", state, 126)[0], 42)
        self.assertEqual(state[98:126] + state[130:130 + len(cipher) - 12], KEY + cipher)
        for enabled, value in ((True, 1000), (False, 1001)):
            arm = settings.alarm_arm_request(METADATA, "secret", KEY, enabled=enabled)
            self.assertEqual((len(arm), struct.unpack_from("<I", arm)[0]), (256, 881))
            self.assertEqual(struct.unpack_from("<III", arm, 126), (42, 144, value))
            self.assertEqual(arm[114:126] + arm[216:216 + len(cipher) - 12], cipher)
            self.assertFalse(any(arm[138:216]))

    def test_state_parsing(self):
        self.assertTrue(settings.alarm_state(alarm_reply(1000)))
        self.assertFalse(settings.alarm_state(alarm_reply(1001)))
        with self.assertRaises(api.UnsupportedError):
            settings.alarm_state(alarm_reply(has_alarm=1001))
        for bad in (b"", alarm_reply(result=0), alarm_reply(5)):
            with self.assertRaises(api.CloudError):
                settings.alarm_state(bad)

    async def _switch(self, enabled, exchange):
        client = settings.CloudAlarmSettingsClient(METADATA, "secret")
        with patch.object(client, "async_relays", AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", AsyncMock(return_value={"version": 31})), \
             patch.object(client, "_parameters", exchange):
            await client.async_set(enabled)

    async def test_switch_writes_once_and_only_when_needed(self):
        exchange = AsyncMock(side_effect=[alarm_reply(1001), bytes(412)])
        await self._switch(True, exchange)
        self.assertEqual([call.args[2] for call in exchange.await_args_list], [221, 244])
        self.assertTrue(exchange.await_args_list[1].kwargs["mutation"])
        exchange = AsyncMock(side_effect=[alarm_reply(1000)])
        await self._switch(True, exchange)
        self.assertEqual(exchange.await_count, 1)

    async def test_lost_reply_is_reported_as_uncertain(self):
        client = settings.CloudAlarmSettingsClient(METADATA, "secret")

        async def exchange(host, request, expected, *, mutation=False):
            if not mutation:
                return alarm_reply(1001)
            client.restart_sent = True
            raise control.RestartUncertainError("lost")

        with patch.object(client, "async_relays", AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", AsyncMock(return_value={"version": 31})), \
             patch.object(client, "_parameters", exchange):
            with self.assertRaises(settings.AlarmSettingsUncertainError):
                await client.async_set(True)


if __name__ == "__main__":
    unittest.main()
