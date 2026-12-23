"""Read legacy camera alarm messages from the V380 alarm service.

Recovered from PushMessageUtils.getLatestAlarmMessage and the alarm adapters
in V380 Pro. The app falls back to plain-HTTP hosts; this integration does not.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass
import json
from typing import Any

import aiohttp

from .account import CloudDevice, device_password, md5
from .control import settings_password
from .errors import CloudError
from .ptz import supports_ptz as supports_alarms

ALARM_URL = "https://pushregcheck.nvcam.net:443/GetSSAlarmMsg/NVSSGetAlarmNewMessageList"
_TIMEOUT = aiohttp.ClientTimeout(total=12, connect=8)
_MAX_BYTES = 1024 * 1024
_PAGE = 10

_TYPES = {
    1: "smoke", 2: "motion", 3: "pir", 8: "person", 9: "doorbell",
    11: "high_temperature", 12: "low_temperature", 13: "crying",
    14: "doorbell", 15: "device_call", 18: "vehicle", 19: "pet",
    28: "animal", 102: "battery_empty", 103: "battery_restored", 1000: "device_call",
}
# Newer firmware on the same service reports a service/event pair instead.
_EVENTS = {
    1: "motion", 7: "sound", 8: "device_call", 9: "motion", 1000: "device_call",
    1001: "doorbell", 1002: "battery_empty",
}
_TAGS = {"person": "person", "pet": "pet", "vehicle": "vehicle", "package": "package",
         "fire": "smoke", "smoke": "smoke"}
ALARM_KINDS = sorted({*_TYPES.values(), *_EVENTS.values(), *_TAGS.values(), "other"})
MOTION_KINDS = frozenset({"motion", "pir", "person", "pet", "animal", "vehicle", "package"})


@dataclass(frozen=True, slots=True)
class CloudAlarm:
    """One alarm message; the time is the camera's, in milliseconds."""

    alarm_id: int
    kinds: tuple[str, ...]
    time_ms: int
    summary: str = ""


def alarm_request(device: CloudDevice, since_ms: int) -> dict[str, str]:
    """Encode the form fields for alarms newer than a millisecond timestamp."""
    metadata = device.metadata
    username = str(metadata.get("device_account") or "")
    password = settings_password(device_password(metadata))
    body = {
        "ftime": since_ms, "did": int(device.device_id), "count": _PAGE, "type": 0,
        "usr": base64.b64encode(username.encode()).decode() if username else "",
        "key": "", "pwd": md5(password) if password else "",
        "version": 0, "filter_tag": [], "filter_summary": "",
    }
    encoded = json.dumps(body, separators=(",", ":")).encode()
    return {"param": base64.b64encode(encoded).decode(), "type": "1"}


def _number(row: Mapping[str, Any], name: str) -> int:
    value = row.get(name)
    return value if type(value) is int else 0


def _kinds(row: Mapping[str, Any]) -> tuple[str, ...]:
    if _number(row, "platform") == 1:
        if _number(row, "service") & 2 or (_number(row, "event"), _number(row, "obj")) == (2, 2):
            kind = "person"
        else:
            kind = _EVENTS.get(_number(row, "event"), "other")
    else:
        kind = "animal" if _number(row, "type") == 21 else _TYPES.get(_number(row, "type"), "other")
    kinds = [kind]
    custom = row.get("custom")
    detected = custom.get("ai_detect") if isinstance(custom, dict) else None
    tags = detected.get("ai_tag") if isinstance(detected, dict) else None
    for tag in tags if isinstance(tags, list) else []:
        if isinstance(tag, str) and (name := _TAGS.get(tag.lower())) and name not in kinds:
            kinds.append(name)
    return tuple(kinds)


def parse_alarms(body: bytes, device_id: str) -> tuple[list[CloudAlarm], int | None]:
    """Return alarms for one camera, oldest first, and the service result code."""
    try:
        response = json.loads(base64.b64decode(b"".join(body.split()), validate=True))
        if not isinstance(response, dict):
            raise ValueError
    except (ValueError, binascii.Error, UnicodeError):
        raise CloudError("The V380 alarm service returned an invalid response") from None
    code = response.get("desc")
    code = code if type(code) is int else None
    rows = response.get("value")
    if _number(response, "result") <= 0 or code != 100 or not isinstance(rows, list):
        return [], code  # The app treats every other reply as "no new alarms".
    alarms = {}
    for row in rows:
        if not isinstance(row, dict) or str(row.get("did")) != device_id:
            continue
        alarm_id = _number(row, "id") or _number(row, "aid")
        if alarm_id <= 0:
            continue
        custom = row.get("custom")
        detected = custom.get("ai_detect") if isinstance(custom, dict) else None
        summary = detected.get("ai_summary") if isinstance(detected, dict) else None
        alarms[alarm_id] = CloudAlarm(
            alarm_id, _kinds(row), max(0, _number(row, "itime")),
            summary[:255] if isinstance(summary, str) else "",
        )
    return sorted(alarms.values(), key=lambda alarm: (alarm.time_ms, alarm.alarm_id)), code


async def async_fetch_alarms(
    session: aiohttp.ClientSession, device: CloudDevice, since_ms: int
) -> tuple[list[CloudAlarm], int | None]:
    """Make one bounded HTTPS request."""
    fields = alarm_request(device, since_ms)
    try:
        async with session.post(ALARM_URL, data=fields, timeout=_TIMEOUT,
                                allow_redirects=False) as response:
            if response.status != 200:
                raise CloudError("The V380 alarm service rejected the request")
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > _MAX_BYTES:
                    raise CloudError("The V380 alarm response is too large")
    except (aiohttp.ClientError, TimeoutError):
        raise CloudError("Cannot reach the V380 alarm service") from None
    return parse_alarms(bytes(body), device.device_id)
