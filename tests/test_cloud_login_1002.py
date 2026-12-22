"""V380 binary cloud login 1002 regression checks; no network or camera needed."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PKG = "_v380_login_1002_tests"
package = types.ModuleType(PKG)
package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "custom_components" / "v380_cloud")
]
sys.modules[PKG] = package
live = importlib.import_module(PKG + ".live")
errors = importlib.import_module(PKG + ".errors")


class FakeWriter:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        self.writes.append(bytes(data))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def login_reply(code: int, *, version: int = 31,
                handle: int = 12345, session: int = 67890) -> tuple[bytes, bytes]:
    header = struct.pack("<ii", 1168, code)
    body = bytearray(15)
    body[4] = version  # version at offset 12 in 1168 reply
    struct.pack_into("<II", body, 5, handle, session)
    return header, bytes(body)


class Login1002Tests(unittest.IsolatedAsyncioTestCase):
    async def try_reply(self, code: int, *, version: int = 31, handle: int = 12345,
                        session: int = 67890, short: bool = False):
        client = live.ForwardedCloudLiveClient({"device_id": 42}, "camera-secret")
        writer = FakeWriter()
        head, body = login_reply(code, version=version, handle=handle, session=session)
        if short:
            read = AsyncMock(side_effect=[
                head, asyncio.IncompleteReadError(partial=b"", expected=15),
            ])
        else:
            read = AsyncMock(side_effect=[head, body])
        with patch.object(client, "_open", new=AsyncMock(return_value=(object(), writer))), \
             patch.object(client, "_read", new=read):
            try:
                return await client._binary_login("relay.example", "42", padded=False)
            finally:
                self.assertTrue(writer.closed)
                self.assertEqual(len(writer.writes), 1)
                # The first command is binary 1167/1022 login; never send 301
                # or a media command before receiving a verified session.
                self.assertEqual(struct.unpack_from("<II", writer.writes[0]), (1167, 1022))
                await client.async_close()

    async def test_1001_existing_working_path(self):
        session = await self.try_reply(1001)
        self.assertEqual(session, {"handle": 12345, "session": 67890, "version": 31})

    async def test_1002_with_valid_ticket_session_is_accepted(self):
        session = await self.try_reply(1002)
        self.assertEqual(session, {"handle": 12345, "session": 67890, "version": 31})

    async def test_1002_without_media_session_is_rejected(self):
        for handle, session, version in (
            (12345, 0, 31), (0, 67890, 31), (12345, 67890, 1)
        ):
            with self.subTest(handle=handle, session=session, version=version):
                with self.assertRaises(errors.CloudError) as caught:
                    await self.try_reply(1002, version=version,
                                         handle=handle, session=session)
                self.assertEqual(caught.exception.diagnostic["code"], 1002)
                self.assertEqual(caught.exception.diagnostic["stage"], "device_login_response")
                self.assertNotIsInstance(caught.exception, errors.AuthError)

    async def test_1002_without_extended_reply_is_rejected(self):
        with self.assertRaises(errors.CloudError) as caught:
            await self.try_reply(1002, short=True)
        self.assertEqual(caught.exception.diagnostic["code"], 1002)
        self.assertEqual(caught.exception.diagnostic["detail"], "login_rejected")

    async def test_wrong_device_password_remains_auth_failure(self):
        with self.assertRaises(errors.AuthError) as caught:
            await self.try_reply(1012)
        self.assertEqual(caught.exception.diagnostic["code"], 1012)

    async def test_unrelated_non_success_result_remains_rejected(self):
        with self.assertRaises(errors.CloudError) as caught:
            await self.try_reply(1003)
        self.assertEqual(caught.exception.diagnostic["code"], 1003)


if __name__ == "__main__":
    unittest.main()
