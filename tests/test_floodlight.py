"""Offline native V380 floodlight control tests. No camera contacted."""

import asyncio
import base64
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PKG = "_v380_light_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
light = importlib.import_module(PKG + ".light_control")
api = importlib.import_module(PKG + ".api")


class FloodlightProtocolTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_native_control_packets(self):
        for mode, value in (("on", 0x03E9), ("off", 0x03EA), ("auto", 0x03EB)):
            self.assertEqual(
                light.light_packet(mode),
                b"\xc4\x00\x00\x00" + value.to_bytes(2, "little")
                + b"\x00\x00\x00\x01" + bytes(6)
            )
            self.assertEqual(len(light.light_packet(mode)), 16)
        with self.assertRaises(ValueError):
            light.light_packet("reboot")

    async def test_one_packet_on_separate_authenticated_cloud_relay(self):
        class Writer:
            def __init__(self):
                self.packets = []
                self.closed = False
            def write(self, data):
                self.packets.append(bytes(data))
            async def drain(self):
                return None
            def close(self):
                self.closed = True
            async def wait_closed(self):
                return None

        writer = Writer()
        client = light.CloudLightClient({"device_id": 42, "type": 0}, "")
        async def open_relay(host, login):
            client._writer = writer
            return None, 0
        with patch.object(client, "async_relays", new=AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", new=AsyncMock(return_value={"version": 31})), \
             patch.object(client, "_start_relay", side_effect=open_relay), \
             patch.object(light.asyncio, "sleep", new=AsyncMock()):
            await client.async_set_mode("on")
        self.assertEqual(writer.packets, [light.light_packet("on")])
        self.assertTrue(writer.closed)
        await client.async_close()

    async def test_unknown_mode_is_rejected_before_connection(self):
        client = light.CloudLightClient({"device_id": 42, "type": 0})
        with patch.object(client, "async_relays", new=AsyncMock()) as relays:
            with self.assertRaises(ValueError):
                await client.async_set_mode("invalid")
            relays.assert_not_awaited()
        await client.async_close()


class FloodlightApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = api.V380CloudClient(None, "account", "password")
        self.client.account_id = "account"
        self.client.access_token = "test-token"
        self.client.devices = {"42": api.CloudDevice("42", "Fixture", metadata={
            "device_id": 999, "type": 0, "device_account": "42",
            "device_password": base64.b64encode(b"device-secret").decode(),
        })}

    async def asyncTearDown(self):
        await self.client.async_close()

    async def test_canonical_identity_updates_only_requested_mode(self):
        fake = types.SimpleNamespace(async_set_mode=AsyncMock(), async_close=AsyncMock())
        with patch.object(light, "CloudLightClient", return_value=fake) as create:
            self.assertNotIn("42", self.client.light_modes)
            await self.client.async_light_mode("42", "auto")
        self.assertEqual(create.call_args.args[0]["device_id"], "42")
        self.assertEqual(create.call_args.args[1], "device-secret")
        fake.async_set_mode.assert_awaited_once_with("auto")
        fake.async_close.assert_awaited_once()
        self.assertEqual(self.client.light_modes["42"], "auto")
        self.assertFalse(self.client._lighting_devices)
        self.assertFalse(self.client._control_sessions)

    async def test_failed_command_does_not_change_assumed_mode(self):
        fake = types.SimpleNamespace(
            async_set_mode=AsyncMock(side_effect=api.CloudError("uncertain")),
            async_close=AsyncMock(),
        )
        with patch.object(light, "CloudLightClient", return_value=fake):
            with self.assertRaises(api.CloudError):
                await self.client.async_light_mode("42", "on")
        self.assertNotIn("42", self.client.light_modes)
        fake.async_close.assert_awaited_once()

    async def test_other_control_during_light_action_is_blocked(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def hold(mode):
            entered.set()
            await release.wait()
        fake = types.SimpleNamespace(
            async_set_mode=AsyncMock(side_effect=hold),
            async_close=AsyncMock(),
        )
        with patch.object(light, "CloudLightClient", return_value=fake):
            task = asyncio.create_task(self.client.async_light_mode("42", "on"))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with self.assertRaises(api.CloudError):
                    await self.client.async_light_mode("42", "off")
                with self.assertRaises(api.CloudError):
                    await self.client.async_ptz("42", "up")
                with self.assertRaises(api.CloudError):
                    await self.client.async_restart("42")
                fake.async_set_mode.assert_awaited_once()
            finally:
                release.set()
                await task
