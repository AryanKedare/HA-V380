"""Offline tests for account-scoped V380 alarm-history protocol and privacy."""

import asyncio
import hashlib
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock

PKG = "_v380_alarm_tests"
module = types.ModuleType(PKG)
module.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = module
alarm = importlib.import_module(PKG + ".alarm_v2")


class AlarmRequestTests(unittest.TestCase):
    def test_signed_request_matches_independent_canonical_string(self):
        token = "test-token"
        data = alarm.alarm_list_request("42", token, 123, 1700000000000, 1700000300000)
        expected = ("alarm_type=0&asc=0&count=20&dev_id=42"
                    "&end_time=1700000300000&start_time=1700000000000"
                    "&token=test-token&uid=123hsdata2021")
        self.assertEqual(data["sign"], hashlib.md5(
            expected.encode("utf-8"), usedforsecurity=False
        ).hexdigest())
        self.assertEqual(data["filter_tag"], [])
        self.assertEqual(data["filter_summary"], "")
        self.assertEqual(data["dev_id"], 42)
        self.assertEqual(data["uid"], 123)

    def test_bounded_numeric_owned_device_identity(self):
        self.assertTrue(alarm.supports_alarm_probe("42"))
        for bad in ("", "evil-id", "-1", "٤٢", "0", "9999999999999"):
            self.assertFalse(alarm.supports_alarm_probe(bad))
        for kwargs in (
            {"count": 21}, {"count": 0},
        ):
            with self.assertRaises(ValueError):
                alarm.alarm_list_request("42", "token", 1, 0, 200, **kwargs)
        with self.assertRaises(ValueError):
            alarm.alarm_list_request("42", "token", 1, 0, 3600001)

    def test_valid_response_redacts_all_event_values(self):
        secret = "PRIVATE_FACE_IMAGE_AND_TOKEN"
        response = {
            "result": 1, "desc": 100,
            "value": [
                {"type": 1, "timestamp": 1700000000000, "image": secret, "message": secret},
                {"type": 2, "timestamp": 1700000001000, "user": secret},
            ],
        }
        summary = alarm.summarize_alarm_response(response)
        self.assertEqual(summary["status"], "events")
        self.assertEqual(summary["event_count"], 2)
        self.assertEqual(summary["event_fields"], ["image", "message", "timestamp", "type", "user"])
        self.assertNotIn(secret, str(summary))
        self.assertEqual(alarm.summarize_alarm_response({"result": 1, "desc": 100, "value": []})["status"], "empty")

    def test_failed_or_unexpected_responses_never_mean_no_motion(self):
        with self.assertRaises(alarm.UnsupportedError):
            alarm.summarize_alarm_response({"result": 0, "desc": 100, "value": []})
        with self.assertRaises(alarm.CloudError):
            alarm.summarize_alarm_response({"result": 1, "desc": 100, "value": ["unknown"]})
        with self.assertRaises(alarm.CloudError):
            alarm.summarize_alarm_response({"result": 1, "desc": 100, "value": [{}] * 21})


class AlarmAccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_account_device_can_be_queried(self):
        account = types.SimpleNamespace(
            devices={"42": object()}, user_id=123, access_token="token",
            _ensure_login=AsyncMock(), _request_json=AsyncMock(return_value={
                "result": 1, "desc": 100, "value": [],
            }),
        )
        with self.assertRaises(alarm.CloudError):
            await alarm.async_probe_alarm_feed(account, "43", end_ms=1700000300000)
        account._request_json.assert_not_awaited()
        summary = await alarm.async_probe_alarm_feed(account, "42", end_ms=1700000300000)
        self.assertEqual(summary, {"status": "empty", "event_count": 0, "event_fields": []})
        account._ensure_login.assert_awaited_once()
        args = account._request_json.call_args.args
        self.assertEqual(args[0], "https://alarmlist.av380.net/api/v2/data/alarm/list")
        self.assertEqual(args[1]["dev_id"], 42)
        self.assertEqual(args[1]["start_time"], 1700000300000 - 3600000)


if __name__ == "__main__":
    unittest.main()
