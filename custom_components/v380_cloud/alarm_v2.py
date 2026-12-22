"""Read-only V380 V2 cloud alarm feed discovery (account-scoped).

This is a user-triggered *probe*, not yet a motion binary sensor. Response
record schema and event-type mapping need real-camera validation before
motion events can safely trigger HomeKit Secure Video.
Source: public V380 Pro APK analysis in rakib-sikder/esp32-cctv-bridge,
cctv-vps/alarm_poll_v2.py (GET_MESSAGE_LIST_V20_V2).
"""

from __future__ import annotations

import time
from typing import Any

from .account import AccountClient, md5
from .errors import CloudError, UnsupportedError

ALARM_V2_URL = "https://alarmlist.av380.net/api/v2/data/alarm/list"
_ALARM_SIGN_SUFFIX = "hsdata2021"
_MAX_COUNT = 20
_MAX_LOOKBACK_MS = 60 * 60 * 1000


def supports_alarm_probe(device_id: str) -> bool:
    """Only numeric, account-owned camera IDs can be requested."""
    return isinstance(device_id, str) and device_id.isascii() and device_id.isdecimal() and (
        0 < len(device_id) <= 10 and 0 < int(device_id) < 2**32
    )


def alarm_list_request(
    device_id: str, token: str, uid: int, start_ms: int, end_ms: int,
    *, count: int = _MAX_COUNT,
) -> dict[str, Any]:
    """Build the app's signed V2 history request (no device mutation)."""
    if (not supports_alarm_probe(device_id) or not isinstance(token, str)
            or not token or len(token) > 1024 or not isinstance(uid, int)
            or isinstance(uid, bool) or uid <= 0
            or not isinstance(start_ms, int) or not isinstance(end_ms, int)
            or isinstance(start_ms, bool) or isinstance(end_ms, bool)
            or not 0 <= start_ms <= end_ms or end_ms - start_ms > _MAX_LOOKBACK_MS
            or not 1 <= count <= _MAX_COUNT):
        raise ValueError("Invalid V380 alarm request parameters")

    # Canonical field order is fixed by the publisher's Java implementation.
    canonical = (
        f"alarm_type=0&asc=0&count={count}&dev_id={device_id}"
        f"&end_time={end_ms}&start_time={start_ms}"
        f"&token={token}&uid={uid}{_ALARM_SIGN_SUFFIX}"
    )
    return {
        "dev_id": int(device_id),
        "start_time": start_ms,
        "end_time": end_ms,
        "token": token,
        "count": count,
        "uid": uid,
        "alarm_type": 0,
        "asc": 0,
        "filter_tag": [],
        "filter_summary": "",
        "sign": md5(canonical),
    }


def summarize_alarm_response(response: dict[str, Any]) -> dict[str, Any]:
    """Retain aggregate diagnostics only, never raw alarm/user/image records."""
    if not isinstance(response, dict):
        raise CloudError("V380 cloud alarm response is invalid")
    result, desc = response.get("result"), response.get("desc")
    if type(result) is not int or result <= 0 or desc not in (100, "100"):
        raise UnsupportedError("V380 cloud alarm history is unavailable or rejected")
    rows = response.get("value", [])
    if not isinstance(rows, list) or len(rows) > _MAX_COUNT or any(
        not isinstance(row, dict) for row in rows
    ):
        raise CloudError("V380 cloud alarm list has an unexpected shape")

    # Field names may reveal the response schema, but all values, pictures,
    # messages, camera IDs and tokens are permanently discarded.
    keys = sorted({
        key for row in rows for key in row
        if isinstance(key, str) and key.isascii() and key.isidentifier() and len(key) <= 64
    })
    return {
        "status": "events" if rows else "empty",
        "event_count": len(rows),
        "event_fields": keys[:40],
    }


async def async_probe_alarm_feed(
    account: AccountClient, device_id: str, *, end_ms: int | None = None,
) -> dict[str, Any]:
    """Query only a camera already present in this authenticated account."""
    if not supports_alarm_probe(device_id) or device_id not in account.devices:
        raise CloudError("Camera is not linked to this account")
    await account._ensure_login()
    if not account.access_token or not account.user_id:
        raise CloudError("Cloud alarm feed credentials unavailable")
    now = int(time.time() * 1000) if end_ms is None else end_ms
    payload = alarm_list_request(
        device_id, account.access_token, account.user_id,
        max(0, now - _MAX_LOOKBACK_MS), now,
    )
    result = await account._request_json(ALARM_V2_URL, payload)
    return summarize_alarm_response(result)
