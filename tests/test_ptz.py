"""Offline PTZ command and cloud-relay lifecycle tests; no camera is contacted."""

import asyncio
import base64
import importlib
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PKG = "_v380_ptz_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
ptz = importlib.import_module(PKG + ".ptz")
api = importlib.import_module(PKG + ".api")


class PTZProtocolTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_legacy_wire_layout_and_directions(self):
        for direction, pan, tilt in (
            ("up", 1000, 1003), ("down", 1000, 1004),
            ("left", 1002, 1000), ("right", 1001, 1000),
            ("stop", 1000, 1000),
        ):
            packet = ptz.ptz_packet(direction)
            self.assertEqual(len(packet), 16)
            self.assertEqual(struct.unpack("<IHHHHHH", packet),
                             (0xAA, 1000, 1000, pan, tilt, 0, 1))
        with self.assertRaises(ValueError):
            ptz.ptz_packet("factory_reset")

    def test_candidate_gate_does_not_claim_capability(self):
        device = api.CloudDevice("42", "Fixture", metadata={"type": 0})
        self.assertTrue(ptz.supports_ptz(device))
        self.assertFalse(ptz.supports_ptz(api.CloudDevice(
            "42", "New platform", metadata={"type": 2}
        )))
        self.assertFalse(ptz.supports_ptz(api.CloudDevice(
            "invalid_id", "Wrong ID", metadata={"type": 0}
        )))

    async def test_control_uses_separate_authenticated_relay_and_always_stops(self):
        class Writer:
            def __init__(self):
                self.packets = []
                self.closed = False
            def write(self, payload):
                self.packets.append(bytes(payload))
            async def drain(self):
                return None
            def close(self):
                self.closed = True
            async def wait_closed(self):
                return None

        writer = Writer()
        client = ptz.CloudPTZClient({"device_id": 42, "type": 0}, "")
        async def open_relay(host, login):
            client._writer = writer
            return None, 0
        with patch.object(client, "async_relays", new=AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", new=AsyncMock(return_value={"version": 31})), \
             patch.object(client, "_start_relay", side_effect=open_relay), \
             patch.object(ptz.asyncio, "sleep", new=AsyncMock()):
            await client.async_move("up")
        self.assertEqual(writer.packets, [ptz.ptz_packet("up")] * 5 + [ptz.ptz_packet("stop")])
        self.assertTrue(writer.closed)
        await client.async_close()

    async def test_invalid_input_never_opens_relay(self):
        client = ptz.CloudPTZClient({"device_id": 42, "type": 0})
        with patch.object(client, "async_relays", new=AsyncMock()) as relays:
            with self.assertRaises(ValueError):
                await client.async_move("unknown")
            relays.assert_not_awaited()
        await client.async_close()


class PTZApiTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_canonical_identity_and_cleanup(self):
        mock_control = type("FakeControl", (), {
            "async_move": AsyncMock(), "async_close": AsyncMock()
        })()
        with patch.object(ptz, "CloudPTZClient", return_value=mock_control) as create:
            await self.client.async_ptz("42", "left")
        self.assertEqual(create.call_args.args[0]["device_id"], "42")
        self.assertEqual(create.call_args.args[1], "device-secret")
        mock_control.async_move.assert_awaited_once_with("left")
        mock_control.async_close.assert_awaited_once()
        self.assertFalse(self.client._moving_devices)
        self.assertFalse(self.client._control_sessions)

    async def test_overlapping_ptz_actions_are_blocked(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def wait(direction):
            entered.set()
            await release.wait()
        mock_control = type("FakeControl", (), {
            "async_move": AsyncMock(side_effect=wait), "async_close": AsyncMock()
        })()
        with patch.object(ptz, "CloudPTZClient", return_value=mock_control):
            task = asyncio.create_task(self.client.async_ptz("42", "right"))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with self.assertRaises(api.CloudError):
                    await self.client.async_ptz("42", "left")
                mock_control.async_move.assert_awaited_once()
            finally:
                release.set()
                await task
