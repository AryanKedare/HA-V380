"""Offline restart protocol checks, including independent local TCP peers.

No vendor endpoint, account, camera, Android process, or native library is used.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import importlib
from pathlib import Path
import socket
import struct
import sys
import types
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

PACKAGE = "_v380_control_tests"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PACKAGE] = package
control = importlib.import_module(PACKAGE + ".control")
account = importlib.import_module(PACKAGE + ".account")
errors = importlib.import_module(PACKAGE + ".errors")

METADATA = {"device_id": 42, "device_account": "42", "device_port": 8800, "type": 0}
PASSWORD = "fixture-password"


def _aes(data, key, *, decrypt=False):
    context = Cipher(algorithms.AES(key), modes.ECB())
    worker = context.decryptor() if decrypt else context.encryptor()
    return worker.update(data) + worker.finalize()


def _padded(data, key):
    padder = PKCS7(128).padder()
    return _aes(padder.update(data) + padder.finalize(), key)


def _password_cipher(password, key):
    # Independent reference, with neither production keys nor crypto helpers.
    return _padded(_padded(password.encode(), b"macrovideo+*#!^@"), key)


def _parameter_reply(command=447, result=1001):
    # Distinct values expose accidental field shifts or over-broad copies.
    reply = bytearray((index * 7 + 3) & 255 for index in range(412))
    struct.pack_into("<Ii", reply, 0, command, result)
    reply[15] = 2  # Reboot capability, not a factory-reset request.
    reply[73] = 0  # Timer rows require a separate native structure.
    return bytes(reply)


def _expected_settings(reply):
    settings = bytearray(82)
    settings[0:6] = reply[8:14]
    settings[7] = 2
    settings[8:18] = reply[16:26]
    settings[21] = reply[29]
    settings[23] = reply[73]
    settings[25] = reply[75]
    settings[28] = reply[78]
    return bytes(settings)


def _expected_request(settings, random_key):
    packet = bytearray(256)
    struct.pack_into("<II", packet, 0, 880 if settings is None else 881, 1012)
    packet[8:20] = b"42.nvdvr.net"
    struct.pack_into("<I", packet, 58, 8800)
    packet[62:64] = b"42"
    packet[94:98] = bytes.fromhex("7f6f5f64")
    packet[98:114] = random_key
    encrypted = _password_cipher(PASSWORD, random_key)
    packet[114:126] = encrypted[:12]
    struct.pack_into("<II", packet, 126, 42, 347 if settings is None else 348)
    if settings is None:
        packet[134:134 + len(encrypted) - 12] = encrypted[12:]
    else:
        packet[134:216] = settings
        packet[216:216 + len(encrypted) - 12] = encrypted[12:]
    return bytes(packet)


class RestartCodecTests(unittest.TestCase):
    def test_get_and_set_match_independent_packed_crypto_reference(self):
        random_key = b"0123456789ABCDEF"
        settings = _expected_settings(_parameter_reply())
        for value in (None, settings):
            with self.subTest(operation="get" if value is None else "set"):
                packet = control.parameter_request(METADATA, PASSWORD, random_key, settings=value)
                self.assertEqual(len(packet), 256)
                self.assertEqual(packet, _expected_request(value, random_key))

    def test_restart_preserves_represented_settings_and_sets_reboot_only(self):
        reply = _parameter_reply()
        settings = control.restart_settings(reply)
        self.assertEqual(settings, _expected_settings(reply))
        self.assertEqual(settings[7], 2)
        self.assertNotEqual(settings[7], 1)  # Factory reset must never be selected.
        self.assertEqual(settings[22], 0)
        self.assertEqual(settings[23], 0)
        self.assertEqual(settings[26], 0)
        self.assertEqual(reply, _parameter_reply())

    def test_unsupported_reboot_and_existing_timers_fail_closed(self):
        for offset, value in ((15, 0), (15, 1), (73, 1), (73, 255)):
            reply = bytearray(_parameter_reply())
            reply[offset] = value
            with self.subTest(offset=offset, value=value), self.assertRaises(errors.UnsupportedError):
                control.restart_settings(bytes(reply))

    def test_incomplete_or_wrong_parameter_response_never_builds_a_mutation(self):
        replies = [b"", bytes(8), _parameter_reply()[:-1], _parameter_reply() + b"\x00",
                   _parameter_reply(command=448), _parameter_reply(result=1002)]
        for reply in replies:
            with self.subTest(length=len(reply)), self.assertRaises(errors.CloudError):
                control.restart_settings(reply)

    def test_set_builder_rejects_factory_reset_timers_and_power_mode_changes(self):
        original = _expected_settings(_parameter_reply())
        invalid = [original[:-1], original + b"\x00"]
        for offset, value in ((7, 0), (7, 1), (7, 3), (22, 1), (23, 1), (26, 1)):
            settings = bytearray(original)
            settings[offset] = value
            invalid.append(bytes(settings))
        for settings in invalid:
            with self.subTest(settings=settings.hex()), self.assertRaises(errors.CloudError):
                control.parameter_request(METADATA, PASSWORD, b"0123456789ABCDEF", settings=settings)

    def test_invalid_key_or_metadata_cannot_emit_a_packet(self):
        for key in (b"", bytes(15), bytes(17)):
            with self.subTest(key_length=len(key)), self.assertRaises(errors.CloudError):
                control.parameter_request(METADATA, PASSWORD, key)
        for changed in ({"device_id": 0}, {"device_id": True}, {"device_port": "invalid"},
                        {"device_port": 65536}, {"device_account": "bad\0username"}):
            with self.subTest(changed=changed), self.assertRaises(errors.CloudError):
                control.parameter_request(dict(METADATA, **changed), PASSWORD, b"0123456789ABCDEF")
        with self.assertRaises(errors.CloudError):
            control.CloudControlClient(dict(METADATA, device_port="invalid"), PASSWORD)

    def test_password_normalization_uses_java_utf16_length_and_fixed_md5_vectors(self):
        self.assertEqual(control.settings_password("a" * 28), "a" * 28)
        for password, expected in (
            ("a" * 29, "NDRmMzM0MjEwN2Q4ODRiZg=="),
            ("😀" * 15, "N2IyNmVkYzJhZjQ1NTJkZA=="),
        ):
            with self.subTest(password=password):
                self.assertEqual(control.settings_password(password), expected)
        for password in ("漢" * 10, "fixture\0password"):
            with self.subTest(password=password), self.assertRaises(errors.UnsupportedError):
                control.settings_password(password)

    def test_capability_filter_excludes_new_or_invalid_camera_identifiers(self):
        for kind in (0, 1):
            self.assertTrue(control.supports_restart(account.CloudDevice("42", "fixture", metadata={"type": kind})))
        for uid, kind in (("42", 2), ("42", 3), ("42", -1), ("42", True), ("42", False),
                          ("42", "invalid"), ("0", 0), ("-1", 0), (str(2**31), 0), (str(2**32), 0),
                          ("camera/one", 0)):
            with self.subTest(uid=uid, kind=kind):
                self.assertFalse(control.supports_restart(account.CloudDevice(uid, "fixture", metadata={"type": kind})))


@asynccontextmanager
async def _local_camera(test, *, get_reply=None, set_mode="success", version=31,
                        dispatcher_hosts=("127.0.0.1",)):
    """Independent localhost dispatcher and camera relay peers."""
    packets, exceptions, tasks, writers = [], [], set(), set()
    stop = asyncio.Event()
    get_reply = _parameter_reply() if get_reply is None else get_reply

    async def serve(reader, writer):
        writers.add(writer)
        try:
            while True:
                first = await reader.readexactly(4)
                if struct.unpack_from("<H", first)[0] == 100:
                    request = first + await reader.readexactly(140)
                    packets.append((100, request))
                    reply = bytearray(64)
                    struct.pack_into("<H", reply, 0, 200)
                    reply[6] = len(dispatcher_hosts)
                    for index, host in enumerate(dispatcher_hosts):
                        reply[8 + 4 * index:12 + 4 * index] = socket.inet_aton(host)
                    writer.write(reply)
                    await writer.drain()
                    return
                command = struct.unpack("<I", first)[0]
                request = first + await reader.readexactly(516 if command == 1167 else 252)
                packets.append((command, request))
                if command == 1167:
                    test.assertEqual(struct.unpack_from("<II", request), (1167, 1022))
                    test.assertEqual(struct.unpack_from("<II", request, 9), (1, 42))
                    reply = bytearray(256)
                    struct.pack_into("<III", reply, 0, 1168, 1001, 4)
                    reply[12] = version
                    struct.pack_into("<II", reply, 13, 7, 9)
                    writer.write(reply[:10])
                    await writer.drain()
                    writer.write(reply[10:])
                elif command == 880:
                    test.assertEqual(request, _expected_request(None, request[98:114]))
                    writer.write(get_reply[:17])
                    await writer.drain()
                    writer.write(get_reply[17:])
                elif command == 881:
                    test.assertEqual(request, _expected_request(_expected_settings(get_reply), request[98:114]))
                    test.assertEqual(request[141], 2)
                    if set_mode == "drop":
                        return
                    if set_mode == "timeout":
                        await stop.wait()
                        return
                    reply = _parameter_reply(command=448, result=1002 if set_mode == "reject" else 1001)
                    if set_mode == "wrong":
                        reply = _parameter_reply(command=447)
                    if set_mode == "partial":
                        writer.write(reply[:100])
                        await writer.drain()
                        return
                    writer.write(reply[:6])
                    await writer.drain()
                    writer.write(reply[6:])
                else:
                    test.fail(f"Unexpected command {command}")
                await writer.drain()
        except asyncio.IncompleteReadError as error:
            if error.partial:
                exceptions.append(error)
        except (ConnectionResetError, BrokenPipeError):
            pass
        except Exception as error:
            exceptions.append(error)
        finally:
            writer.close()
            with suppress(ConnectionResetError, BrokenPipeError):
                await writer.wait_closed()

    def connected(reader, writer):
        task = asyncio.create_task(serve(reader, writer))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = control.CloudControlClient(
        METADATA, PASSWORD, dispatch_server="127.0.0.1", dispatch_port=port,
        relay_port=port, timeout=0.1,
    )
    client.overall_timeout = 2
    try:
        yield client, packets
    finally:
        await client.async_close()
        stop.set()
        server.close()
        await server.wait_closed()
        for writer in writers:
            writer.close()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
        if exceptions:
            raise exceptions[0]
        test.assertTrue(all(writer.is_closing() for writer in writers))


class RestartNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_local_dispatch_login_read_and_one_acknowledged_restart(self):
        async with _local_camera(self) as (client, packets):
            await client.async_restart()
            self.assertTrue(client.restart_sent)
            with self.assertRaises(errors.CloudError):
                await client.async_restart()
        self.assertEqual([command for command, _ in packets], [100, 1167, 880, 881])

    async def test_restart_uses_authenticated_username_for_get_and_set(self):
        # The account catalog can advertise "admin" while the binary device
        # login accepts the numeric device ID. Both parameter packets must
        # carry that proven login identity, not the stale catalog username.
        async with _local_camera(self) as (client, packets):
            client.metadata["device_account"] = "admin"
            with patch.object(client, "_login", return_value={"version": 31, "username": "42"}):
                await client.async_restart()
        self.assertEqual([cmd for cmd, _ in packets], [100, 880, 881])
        self.assertEqual([packet[62:64] for cmd, packet in packets if cmd in (880, 881)], [b"42", b"42"])

    async def test_unverified_authenticated_username_never_writes(self):
        async with _local_camera(self) as (client, packets):
            with patch.object(client, "_login", return_value={"version": 31, "username": "intruder"}):
                with self.assertRaises(errors.CloudError):
                    await client.async_restart()
            self.assertFalse(client.restart_sent)
        self.assertEqual([cmd for cmd, _ in packets], [100])

    async def test_preflight_safe_failure_can_use_another_relay(self):
        async with _local_camera(self) as (client, packets):
            open_connection = client._open

            async def fail_one(host, port):
                if host == "failed-relay.invalid":
                    raise OSError("synthetic preflight connection failure")
                return await open_connection(host, port)

            with patch.object(client, "async_relays", return_value=["failed-relay.invalid", "127.0.0.1"]), \
                 patch.object(client, "_open", side_effect=fail_one) as opened:
                await client.async_restart()
            self.assertIn("failed-relay.invalid", [call.args[0] for call in opened.call_args_list])
            self.assertTrue(client.restart_sent)
        self.assertEqual([command for command, _ in packets], [1167, 880, 881])

    async def test_missing_or_invalid_ack_is_uncertain_and_never_replayed(self):
        for mode in ("drop", "timeout", "partial", "wrong"):
            with self.subTest(mode=mode):
                async with _local_camera(self, set_mode=mode, dispatcher_hosts=("127.0.0.1", "127.0.0.2")) as (client, packets):
                    with patch.object(client, "_open", wraps=client._open) as opened:
                        with self.assertRaises(control.RestartUncertainError) as caught:
                            await client.async_restart()
                    self.assertTrue(client.restart_sent)
                    self.assertNotIn("127.0.0.2", [call.args[0] for call in opened.call_args_list])
                    self.assertNotIn(PASSWORD, str(caught.exception))
                    self.assertNotIn("127.0.0.1", str(caught.exception))
                self.assertEqual(sum(command == 881 for command, _ in packets), 1)
                self.assertEqual([command for command, _ in packets], [100, 1167, 880, 881])

    async def test_explicit_rejection_never_retries_mutation(self):
        async with _local_camera(self, set_mode="reject", dispatcher_hosts=("127.0.0.1", "127.0.0.2")) as (client, packets):
            with self.assertRaises(errors.CloudError) as caught:
                await client.async_restart()
            self.assertNotIsInstance(caught.exception, control.RestartUncertainError)
            self.assertTrue(client.restart_sent)
        self.assertEqual(sum(command == 881 for command, _ in packets), 1)

    async def test_cancellation_after_set_closes_connection_without_replaying(self):
        async with _local_camera(self, set_mode="timeout") as (client, packets):
            task = asyncio.create_task(client.async_restart())

            async def wait_for_mutation():
                while not any(command == 881 for command, _ in packets):
                    await asyncio.sleep(0)

            await asyncio.wait_for(wait_for_mutation(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(client.restart_sent)
            with self.assertRaises(errors.CloudError):
                await client.async_restart()
        self.assertEqual(sum(command == 881 for command, _ in packets), 1)

    async def test_other_communication_version_cannot_send_parameters(self):
        async with _local_camera(self, version=30) as (client, packets):
            with self.assertRaises(errors.UnsupportedError):
                await client.async_restart()
            self.assertFalse(client.restart_sent)
        self.assertEqual([command for command, _ in packets], [100, 1167])

    async def test_no_capability_or_timer_rows_cannot_send_restart(self):
        for offset, value in ((15, 0), (73, 1)):
            reply = bytearray(_parameter_reply())
            reply[offset] = value
            with self.subTest(offset=offset):
                async with _local_camera(self, get_reply=bytes(reply)) as (client, packets):
                    with self.assertRaises(errors.UnsupportedError):
                        await client.async_restart()
                    self.assertFalse(client.restart_sent)
                self.assertEqual([command for command, _ in packets], [100, 1167, 880])

    async def test_incomplete_get_reply_cannot_send_restart(self):
        async with _local_camera(self, get_reply=_parameter_reply()[:100]) as (client, packets):
            with self.assertRaises(errors.CloudError):
                await client.async_restart()
            self.assertFalse(client.restart_sent)
        self.assertEqual([command for command, _ in packets], [100, 1167, 880])
