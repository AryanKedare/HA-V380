"""Account/action ownership and cancellation without contacting any vendor."""

import asyncio
import base64
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PACKAGE = "_v380_control_api_tests"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PACKAGE] = package
api = importlib.import_module(PACKAGE + ".api")
control = importlib.import_module(PACKAGE + ".control")


class RestartApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = api.V380CloudClient(None, "fixture-account", "fixture-account-password")
        self.client.account_id, self.client.access_token = "fixture-account", "fixture-token"
        self.client.devices = {"42": api.CloudDevice("42", "Fixture", metadata={
            "device_id": 999,  # Current account's canonical identity must win.
            "type": 0, "device_account": "42",
            "device_password": base64.b64encode(b"fixture-device-password").decode(),
        })}

    async def asyncTearDown(self):
        await self.client.async_close()

    def fake_control(self, action=None):
        class FakeControl:
            async_restart = AsyncMock(side_effect=action)
            async_close = AsyncMock()
        return FakeControl()

    async def test_action_uses_owned_identity_and_closes_without_replaying(self):
        action = self.fake_control()
        with patch.object(control, "CloudControlClient", return_value=action) as create:
            await self.client.async_restart("42")
        self.assertEqual(create.call_args.args[0]["device_id"], "42")
        self.assertEqual(create.call_args.args[1], "fixture-device-password")
        action.async_restart.assert_awaited_once()
        action.async_close.assert_awaited_once()
        self.assertFalse(self.client._control_sessions)
        self.assertFalse(self.client._control_tasks)
        self.assertFalse(self.client._restarting_devices)

    async def test_device_auth_refusal_is_separate_from_cloud_account_reauthentication(self):
        action = self.fake_control(api.AuthError("untrusted-device-secret"))
        with patch.object(control, "CloudControlClient", return_value=action):
            with self.assertRaises(api.CloudError) as caught:
                await self.client.async_restart("42")
        self.assertNotIsInstance(caught.exception, api.AuthError)
        self.assertNotIn("untrusted-device-secret", str(caught.exception))
        self.assertTrue(self.client.cached_devices_available)
        action.async_restart.assert_awaited_once()
        action.async_close.assert_awaited_once()

    async def test_account_auth_refusal_can_request_reauthentication_before_control(self):
        with patch.object(self.client, "_ensure_login", side_effect=api.AuthError("fixture")), \
             patch.object(control, "CloudControlClient") as create:
            with self.assertRaises(api.AuthError):
                await self.client.async_restart("42")
        create.assert_not_called()
        self.assertFalse(self.client._restarting_devices)

    async def test_unavailable_or_unsupported_camera_cannot_create_control_session(self):
        for state in ("offline", "new-platform", "closed"):
            with self.subTest(state=state):
                self.client._closed = state == "closed"
                device = self.client.devices["42"]
                self.client.devices["42"] = api.CloudDevice("42", "Fixture", state != "offline",
                    dict(device.metadata, type=2 if state == "new-platform" else 0))
                with patch.object(control, "CloudControlClient") as create:
                    with self.assertRaises(api.CloudError):
                        await self.client.async_restart("42")
                    create.assert_not_called()

    async def test_concurrent_presses_do_not_prepare_overlapping_writes(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def hold():
            entered.set()
            await release.wait()
        action = self.fake_control(hold)
        with patch.object(control, "CloudControlClient", return_value=action):
            first = asyncio.create_task(self.client.async_restart("42"))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with self.assertRaises(api.CloudError):
                    await self.client.async_restart("42")
                action.async_restart.assert_awaited_once()
            finally:
                release.set()
                await first

    async def test_account_unload_cancels_and_joins_pending_control(self):
        entered = asyncio.Event()
        async def hold():
            entered.set()
            await asyncio.Event().wait()
        action = self.fake_control(hold)
        with patch.object(control, "CloudControlClient", return_value=action):
            task = asyncio.create_task(self.client.async_restart("42"))
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(self.client.async_close(), 1)
            self.assertTrue(task.cancelled())
            self.assertTrue(self.client._closed)
            self.assertFalse(self.client._control_tasks)
            self.assertFalse(self.client._control_sessions)
            action.async_restart.assert_awaited_once()
            action.async_close.assert_awaited_once()

    async def test_unknown_result_propagates_without_mutation_retry(self):
        action = self.fake_control(control.RestartUncertainError("fixture"))
        with patch.object(control, "CloudControlClient", return_value=action):
            with self.assertRaises(control.RestartUncertainError):
                await self.client.async_restart("42")
        action.async_restart.assert_awaited_once()
        action.async_close.assert_awaited_once()
