# Home Assistant adapter contract

The cloud adapter was validated against Home Assistant Core 2026.11.0 and is
maintained as V380 Cloud. Actual camera compatibility is firmware-dependent.
The existing user's cloud stream is working; the documented single-device
historical tests do not establish support for all V380 models.
The protocol client must supply genuine playable sources; unsupported variants
must raise `UnsupportedError` rather than return guessed or placeholder URLs.

`custom_components/v380_cloud/api.py` supplies these public names:

```python
class V380CloudClient:
    def __init__(self, session, username: str, password: str, *, allow_insecure_http: bool = False): ...
    async def async_login(self) -> str: ...  # immutable cloud account ID
    async def async_devices(self) -> list[CloudDevice]: ...
    async def async_live_source(self, device_id: str) -> str: ...
    async def async_restart(self, device_id: str) -> None: ...
    async def async_recording_dates(self, device_id: str) -> list[str]: ...
    async def async_recordings(self, device_id: str, day: str) -> list[CloudRecording]: ...
    async def async_recording_source(self, device_id: str, recording_id: str) -> str: ...
    async def async_close(self) -> None: ...
```

- `CloudDevice` has `device_id: str`, `name: str`, and `online: bool | None`.
  An unknown status is not represented as offline. Camera metadata is polled
  every two minutes without starting live video.
- `CloudRecording` has `recording_id: str`, `title: str`, and `mime_type: str`.
  Recording dates use canonical `YYYY-MM-DD` strings in the service's recording
  calendar. The adapter does not change their timezone or invent missing dates.
- `AuthError` identifies rejected or expired account authorization; `CloudError`
  identifies service/network failures; `UnsupportedError` identifies protocols
  not implemented. Error messages and exception causes must exclude credentials,
  authentication tokens, private keys, and token-bearing URLs.
- Login and device enumeration must validate response bodies. An empty account
  is permitted; fabricated camera entities are not.
- The optional `allow_insecure_http` preference defaults to false. The UI
  explicitly explains that legacy HTTP recording access sends cloud credentials
  or tokens unencrypted to the vendor. The client must enforce this preference
  for both API requests and resulting playback URLs; it cannot silently enable
  HTTP or bypass the setting through a redirect.
- The caller owns the shared aiohttp session. `async_close` must be idempotent,
  release only resources owned by this client, and stop any relay/refresh tasks.
  It is called after flow validation, on setup failure, on unload, and on stop.
- Source URLs must work with their consumers without the Android runtime.
  A camera source must be consumable by Home Assistant's stream integration.
  A recording source must be playable by the browser/media player, include only
  narrowly scoped playback authorization, and require no private session header.
  If those requirements need an authenticated proxy or media conversion, the
  protocol layer must provide it; raw encrypted objects are not playable URLs.
- The camera requests a source when Home Assistant creates a stream. Any live
  vendor-session keepalive or expiry handling needed while that source remains
  open belongs to the client/relay. A future replacement source must be pushed
  into HA's active stream with `Stream.update_source` if renewal changes its URL.
- The media browser stores opaque account/camera/date/recording IDs, then checks
  the selected recording and resolves a fresh URL when playback is requested.
  Passwords and playback URLs are never put into entity state or diagnostics.

The account runtime is `entry.runtime_data: V380RuntimeData`, also accessible as
`hass.data["v380_cloud"][entry_id]`. It contains `client`, `coordinator`, and
`account_id`. The account-specific metadata lives in `coordinator.data` keyed by
device ID. A removed device becomes unavailable; newly shared cameras are added
when the next metadata update arrives.

`async_restart` is an explicit device mutation. It supports the recovered legacy
protocol-31, zero-power-timer layout only, verifies the current reboot capability,
and reads current parameters before writing. It sends at most one mutating
request; missing or invalid acknowledgement raises `control.RestartUncertainError`
without replay. Concurrent restarts for the same device are rejected. Unload
cancels and joins control tasks. A device credential rejection is a `CloudError`,
separate from account `AuthError`. The button is configuration-category with
device class `restart` and shares its camera's device identifier. No remote
Wi-Fi action is currently exposed. See [control evidence](research/DEVICE_CONTROL.md).

API references: [camera entities](https://developers.home-assistant.io/docs/core/entity/camera),
[media sources](https://developers.home-assistant.io/docs/core/platform/media_source),
[config flows](https://contributors.home-assistant.io/core/integrations/config-flow/).

Native V380 Pro cameras can support motion detection and PTZ. The legacy
cloud client now sends short 0xAA PTZ directional pulses over a separate
mode-1022 forwarding connection; actual physical movement is not acknowledged.
The camera's vendor cloud motion-alarm feed is **not** integrated, so a linked
motion entity is still required for Apple HomeKit Secure Video recording.
