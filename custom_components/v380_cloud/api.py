"""Cloud account, live relay and recording access used by Home Assistant."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
import time
from typing import Any, TYPE_CHECKING

import aiohttp

from .account import AccountClient, CloudDevice, CloudRecording, device_password
from .errors import AuthError, CloudError, UnsupportedError
from .live import MAX_FRAME, ForwardedCloudLiveClient, Frame, RelayState

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from .alarms import CloudAlarm
    from .talk import AudioSource


class CameraUnavailableError(CloudError):
    """The camera is absent from the current account device list."""


class PlaybackNotReadyError(CloudError):
    """The local Home Assistant media proxy has not been bound yet."""


class V380CloudClient(AccountClient):
    def __init__(
        self, session: aiohttp.ClientSession, username: str, password: str,
        *, allow_insecure_http: bool = False,
    ) -> None:
        super().__init__(session, username, password)
        self.allow_insecure_http = allow_insecure_http
        self._hass: HomeAssistant | None = None
        self._entry_id = ""
        self._live_sessions: set[ForwardedCloudLiveClient] = set()
        self._media_tasks: set[asyncio.Task[Any]] = set()
        self._recordings_client: Any = None
        self._account_auth_failed = False
        self.live_stream_failures = 0
        self.last_live_failure: dict[str, Any] = {}
        self._last_live_progress: dict[str, Any] = {}
        self._relay_states: dict[str, RelayState] = {}
        self._live_startup_failures: dict[str, int] = {}
        self._live_recovery_lock = asyncio.Lock()
        self._live_recovery_after = 0.0
        self.live_session_recovery_attempts = 0
        self._control_sessions: set[ForwardedCloudLiveClient] = set()
        self._control_tasks: set[asyncio.Task[Any]] = set()
        self._restarting_devices: set[str] = set()
        self._moving_devices: set[str] = set()
        self._lighting_devices: set[str] = set()
        self._commanding_devices: set[str] = set()
        self._talking_devices: set[str] = set()
        self.light_modes: dict[str, str] = {}
        # Last values requested by, not read back from, a camera.
        self.requested_settings: dict[tuple[str, str], str | bool] = {}
        self._alarm_seen: dict[str, OrderedDict[int, None]] = {}
        self._alarm_since: dict[str, int] = {}
        self.last_alarm_result: int | None = None
        self._closing_controls = False

    @property
    def cached_devices_available(self) -> bool:
        """Allow known devices through transient metadata/session refresh errors."""
        return bool(self.account_id) and not (
            self._closed or self._credentials_rejected or self._account_auth_failed
        )

    async def async_devices(self) -> list[CloudDevice]:
        try:
            devices = await super().async_devices()
        except AuthError:
            self._account_auth_failed = True
            raise
        self._account_auth_failed = False
        self._relay_states = {key: value for key, value in self._relay_states.items() if key in self.devices}
        return devices

    def record_live_failure(self, error: CloudError, *, phase: str,
                            progress: dict[str, Any] | None = None,
                            device_id: str | None = None) -> dict[str, Any]:
        """Store only revalidated enums/numbers, never exception text or URLs."""
        fields = {key: error.diagnostic.get(key) for key in (
            "stage", "code", "error_id", "protocol_version", "packet_type",
            "relay_command", "relay_status",
        )}
        fields["reason"] = error.diagnostic.get("detail")
        progress = progress or {}
        if not fields['stage'] and isinstance(progress.get('stage'), str):
            fields['stage'] = progress['stage']
        safe = dict(CloudError(**fields).diagnostic)
        safe["phase"] = phase if phase in ("startup", "stream") else "unknown"
        for name in ('relays_tried', 'media_headers', 'video_frames', 'keyframes',
                     'transport_reconnects', 'metadata_refreshes'):
            value = progress.get(name)
            if type(value) is int and 0 <= value <= 65535:
                safe[name] = value
        for name in ('cached_relay_used', 'metadata_refresh_failed'):
            if type(progress.get(name)) is bool:
                safe[name] = progress[name]
        if (phase == 'startup' and safe.get('detail') == 'network_timeout'
                and device_id in self.devices):
            self._live_startup_failures[device_id] = min(self._live_startup_failures.get(device_id, 0) + 1, 65535)
        self.live_stream_failures = min(self.live_stream_failures + 1, 65535)
        self.last_live_failure = safe
        return dict(safe)

    @property
    def live_media_statistics(self) -> dict[str, int]:
        """Bounded counters of the latest live session, for diagnostics."""
        return {
            name: value for name in ('video_frames', 'audio_frames', 'audio_ignored',
                                     'ignored_audio_type', 'ignored_audio_size')
            if type(value := self._last_live_progress.get(name)) is int and 0 <= value <= MAX_FRAME
        }

    def bind_home_assistant(self, hass: HomeAssistant, entry_id: str) -> None:
        """Keep HA-specific URL signing outside the protocol implementation."""
        self._hass, self._entry_id = hass, entry_id

    async def _device(self, device_id: str) -> CloudDevice:
        if device_id not in self.devices:
            await self.async_devices()
        try:
            return self.devices[device_id]
        except KeyError:
            raise CameraUnavailableError("The camera is no longer available to this account") from None

    def _source(self, kind: str, device_id: str, recording_id: str = "") -> str:
        if self._hass is None:
            raise PlaybackNotReadyError("The Home Assistant media proxy has not been initialized")
        from .proxy import signed_media_url
        return signed_media_url(self._hass, self._entry_id, kind, device_id, recording_id)

    async def async_live_source(self, device_id: str) -> str:
        device = await self._device(device_id)
        # Fail during camera source resolution, with a meaningful HA error.
        if int(device.metadata.get("type", 0)) >= 2:
            raise UnsupportedError("This camera uses the newer cloud key-exchange video protocol")
        device_password(device.metadata)
        return self._source("live", device_id)

    async def _recover_live_startup(self, device_id: str, progress: dict[str, Any]) -> None:
        """Perform the session reset provided by reload, at most every 5 minutes."""
        if not self._live_startup_failures.get(device_id):
            return
        loop = asyncio.get_running_loop()
        async with self._live_recovery_lock:
            if (self._closed or not self._live_startup_failures.get(device_id)
                    or loop.time() < self._live_recovery_after):
                return
            self._live_recovery_after = loop.time() + 300
            self.live_session_recovery_attempts = min(self.live_session_recovery_attempts + 1, 65535)
            progress.update(stage='account_refresh', metadata_refreshes=1)
            try:
                await self._recover_login(self._auth_generation)
                await self.async_devices()
            except AuthError:
                self._account_auth_failed = True
                raise
            except CloudError:
                # Cached device credentials can still stream during a separate
                # account API outage. Keep trying relays within the same budget.
                progress['metadata_refresh_failed'] = True
            else:
                self._live_startup_failures.clear()

    async def async_live_frames(self, device_id: str, *,
                                progress: dict[str, Any] | None = None) -> AsyncIterator[Frame]:
        progress = progress if progress is not None else {}
        progress['stage'] = 'device_credentials'
        self._last_live_progress = progress
        await self._recover_live_startup(device_id, progress)
        device = await self._device(device_id)
        for credential_attempt in range(2):
            state = self._relay_states.setdefault(device_id, RelayState())
            live = ForwardedCloudLiveClient(device.metadata, device_password(device.metadata),
                                            audio=True, relay_state=state, progress=progress)
            self._live_sessions.add(live)
            frames = live.async_frames()
            try:
                async for frame in frames:
                    if frame.keyframe and frame.codec in ('h264', 'hevc', 'h265'):
                        self._live_startup_failures.pop(device_id, None)
                    yield frame
                return
            except AuthError as err:
                if err.diagnostic.get("stage") != "device_login_response":
                    raise
                if credential_attempt:
                    # Camera credentials are separate from the cloud account.
                    # Refresh once, then report a device error without starting
                    # an unrelated account-password reauthentication flow.
                    raise CloudError("The camera rejected its refreshed device credentials",
                        stage="device_login_response", reason="login_rejected",
                        code=err.diagnostic.get("code"), error_id=err.diagnostic.get("error_id")) from err
            finally:
                await frames.aclose()
                await live.async_close()
                self._live_sessions.discard(live)
            await self.async_devices()
            device = await self._device(device_id)

    def _control_busy(self, device_id: str) -> bool:
        return any(device_id in devices for devices in (
            self._restarting_devices, self._moving_devices,
            self._lighting_devices, self._commanding_devices,
        ))

    async def async_restart(self, device_id: str) -> None:
        """Restart one supported camera through the cloud, without replaying it."""
        from .control import CloudControlClient, supports_restart

        if self._closed or self._closing_controls:
            raise CameraUnavailableError("The V380 account is closed")
        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        # Acquire before the first await: concurrent button presses must not
        # prepare two parameter writes against the same settings snapshot.
        self._restarting_devices.add(device_id)
        task = asyncio.current_task()
        if task is not None:
            self._control_tasks.add(task)
        control = None
        try:
            # Only account failures propagate AuthError and request HA reauth.
            # Device passwords and camera control permissions are separate.
            await self._ensure_login()
            device = await self._device(device_id)
            if self._closed or self._closing_controls or device.online is False:
                raise CameraUnavailableError("The camera is unavailable for restart")
            if not supports_restart(device):
                raise UnsupportedError("This camera's cloud restart protocol is unsupported")
            metadata = dict(device.metadata, device_id=device.device_id)
            state = self._relay_states.setdefault(device_id, RelayState())
            control = CloudControlClient(metadata, device_password(metadata), relay_state=state, audio=False)
            self._control_sessions.add(control)
            try:
                await control.async_restart()
            except AuthError:
                raise CloudError("The camera rejected its device credentials or control permissions") from None
        finally:
            if control is not None:
                await control.async_close()
                self._control_sessions.discard(control)
            self._restarting_devices.discard(device_id)
            if task is not None:
                self._control_tasks.discard(task)

    async def async_ptz(self, device_id: str, direction: str) -> None:
        """Pulse the legacy cloud PTZ control without interrupting live video."""
        from .ptz import CloudPTZClient, ptz_packet, supports_ptz

        ptz_packet(direction)  # Fail closed before account/relay access.
        if direction == "stop":
            raise UnsupportedError("Stop is sent automatically after every pulse")
        if self._closed or self._closing_controls:
            raise CameraUnavailableError("The V380 account is closed")
        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        self._moving_devices.add(device_id)
        task = asyncio.current_task()
        if task is not None:
            self._control_tasks.add(task)
        control = None
        try:
            await self._ensure_login()
            device = await self._device(device_id)
            if self._closed or self._closing_controls or device.online is False:
                raise CameraUnavailableError("The camera is unavailable for PTZ")
            if not supports_ptz(device):
                raise UnsupportedError("This camera needs a different PTZ protocol")
            metadata = dict(device.metadata, device_id=device.device_id)
            state = self._relay_states.setdefault(device_id, RelayState())
            control = CloudPTZClient(
                metadata, device_password(metadata), relay_state=state, audio=False
            )
            self._control_sessions.add(control)
            try:
                await control.async_move(direction)
            except AuthError:
                # A camera device-login refusal is NOT a Home Assistant
                # cloud-account authorization failure.
                raise CloudError("Camera control credentials were rejected") from None
        finally:
            if control is not None:
                await control.async_close()
                self._control_sessions.discard(control)
            self._moving_devices.discard(device_id)
            if task is not None:
                self._control_tasks.discard(task)

    async def async_light_mode(self, device_id: str, mode: str) -> None:
        """Request the native V380 floodlight mode over its cloud forwarding path."""
        from .light_control import CloudLightClient, light_packet, supports_light

        light_packet(mode)
        if self._closed or self._closing_controls:
            raise CameraUnavailableError("The V380 account is closed")
        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        self._lighting_devices.add(device_id)
        task = asyncio.current_task()
        if task is not None:
            self._control_tasks.add(task)
        control = None
        try:
            await self._ensure_login()
            device = await self._device(device_id)
            if self._closed or self._closing_controls or device.online is False:
                raise CameraUnavailableError("The camera is unavailable for light control")
            if not supports_light(device):
                raise UnsupportedError("The camera needs another floodlight protocol")
            metadata = dict(device.metadata, device_id=device.device_id)
            state = self._relay_states.setdefault(device_id, RelayState())
            control = CloudLightClient(
                metadata, device_password(metadata), relay_state=state, audio=False
            )
            self._control_sessions.add(control)
            try:
                await control.async_set_mode(mode)
            except AuthError:
                raise CloudError("Camera control credentials were rejected") from None
            # This is the last *requested* mode, not a readback from hardware.
            self.light_modes[device_id] = mode
        finally:
            if control is not None:
                await control.async_close()
                self._control_sessions.discard(control)
            self._lighting_devices.discard(device_id)
            if task is not None:
                self._control_tasks.discard(task)

    async def _run_control[T](
        self, device_id: str, active: set[str], supported: Callable[[CloudDevice], bool],
        create: Callable[..., ForwardedCloudLiveClient], run: Callable[[Any], Awaitable[T]],
    ) -> T:
        """Own one dedicated camera session for the duration of an action."""
        if self._closed or self._closing_controls:
            raise CameraUnavailableError("The V380 account is closed")
        active.add(device_id)
        task = asyncio.current_task()
        if task is not None:
            self._control_tasks.add(task)
        control = None
        try:
            await self._ensure_login()
            device = await self._device(device_id)
            if self._closed or self._closing_controls or device.online is False:
                raise CameraUnavailableError("The camera is unavailable for control")
            if not supported(device):
                raise UnsupportedError("This camera uses a different control protocol")
            metadata = dict(device.metadata, device_id=device.device_id)
            state = self._relay_states.setdefault(device_id, RelayState())
            control = create(metadata, device_password(metadata), relay_state=state, audio=False)
            self._control_sessions.add(control)
            try:
                return await run(control)
            except AuthError:
                # Camera credentials are separate from the cloud account.
                raise CloudError("Camera control credentials were rejected") from None
        finally:
            if control is not None:
                await control.async_close()
                self._control_sessions.discard(control)
            active.discard(device_id)
            if task is not None:
                self._control_tasks.discard(task)

    async def async_command(
        self, device_id: str, packet: bytes, *, setting: str | None = None,
        value: str | bool = True,
    ) -> None:
        """Send one recovered live-socket command and remember what was asked."""
        from .commands import CloudCommandClient, supports_commands

        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        await self._run_control(device_id, self._commanding_devices, supports_commands,
                                CloudCommandClient, lambda control: control.async_send(packet))
        if setting is not None:
            self.requested_settings[(device_id, setting)] = value

    async def async_talk(
        self, device_id: str, source: AudioSource, *, started: asyncio.Event | None = None
    ) -> None:
        """Play audio on the camera speaker; other controls stay available."""
        from .commands import supports_commands
        from .talk import CloudTalkClient

        if device_id in self._talking_devices:
            raise CloudError("The camera speaker is already in use")
        await self._run_control(device_id, self._talking_devices, supports_commands, CloudTalkClient,
                                lambda control: control.async_talk(source, started=started))

    async def async_motion_alerts(self, device_id: str) -> bool:
        """Read the camera's own main alarm switch."""
        from .alarm_settings import CloudAlarmSettingsClient, supports_alarm_settings

        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        return await self._run_control(
            device_id, self._commanding_devices, supports_alarm_settings,
            CloudAlarmSettingsClient, lambda control: control.async_get())

    async def async_set_motion_alerts(self, device_id: str, enabled: bool) -> None:
        """Arm or disarm the camera's own alarm, at most once."""
        from .alarm_settings import CloudAlarmSettingsClient, supports_alarm_settings

        if self._control_busy(device_id):
            raise CloudError("Another control request is in progress for this camera")
        await self._run_control(
            device_id, self._commanding_devices, supports_alarm_settings,
            CloudAlarmSettingsClient, lambda control: control.async_set(enabled))

    async def async_new_alarms(self, device_id: str) -> list[CloudAlarm]:
        """Return alarms not seen before; the first call only sets a baseline."""
        from .alarms import async_fetch_alarms

        if self._closed:
            raise CloudError("Cloud session is closed")
        device = await self._device(device_id)
        since = self._alarm_since.get(device_id) or int(time.time() * 1000) - 3_600_000
        alarms, self.last_alarm_result = await async_fetch_alarms(self.session, device, since)
        first = device_id not in self._alarm_seen
        seen = self._alarm_seen.setdefault(device_id, OrderedDict())
        fresh = [alarm for alarm in alarms if alarm.alarm_id not in seen]
        for alarm in fresh:
            seen[alarm.alarm_id] = None
        while len(seen) > 200:
            seen.popitem(last=False)
        if alarms:
            # Camera clocks can be wrong. Never let one move past our own time,
            # which would hide every later alarm.
            newest = min(max(alarm.time_ms for alarm in alarms), int(time.time() * 1000))
            self._alarm_since[device_id] = max(newest, self._alarm_since.get(device_id, 0))
        return [] if first else fresh

    def _recordings(self) -> Any:
        if self._recordings_client is None:
            from .recordings import CloudRecordings
            self._recordings_client = CloudRecordings(
                self, allow_insecure_http=self.allow_insecure_http,
            )
        return self._recordings_client

    async def async_recording_dates(self, device_id: str) -> list[str]:
        await self._device(device_id)
        return await self._recordings().async_dates(device_id)

    async def async_recordings(self, device_id: str, date: str) -> list[CloudRecording]:
        await self._device(device_id)
        return await self._recordings().async_recordings(device_id, date)

    async def async_recording_source(self, device_id: str, recording_id: str) -> str:
        await self._device(device_id)
        # Root proxy resolves and refreshes vendor credentials on each request.
        # Validate ownership before signing, so identifiers cannot cross cameras.
        self._recordings().validate_recording(device_id, recording_id)
        return self._source("recording", device_id, recording_id)

    async def async_recording_download(self, device_id: str, recording_id: str) -> Any:
        await self._device(device_id)
        self._recordings().validate_recording(device_id, recording_id)
        return await self._recordings().async_source(device_id, recording_id)

    def register_media_task(self) -> None:
        if task := asyncio.current_task():
            self._media_tasks.add(task)

    def unregister_media_task(self) -> None:
        if task := asyncio.current_task():
            self._media_tasks.discard(task)

    async def async_close(self) -> None:
        self._closing_controls = True
        controls = [task for task in self._control_tasks if task is not asyncio.current_task()]
        for task in controls:
            task.cancel()
        if controls:
            await asyncio.gather(*controls, return_exceptions=True)
        await asyncio.gather(*(control.async_close() for control in tuple(self._control_sessions)),
                             return_exceptions=True)
        self._control_sessions.clear()
        self._control_tasks.clear()
        self._restarting_devices.clear()
        self._moving_devices.clear()
        self._lighting_devices.clear()
        self._commanding_devices.clear()
        self._talking_devices.clear()
        self.light_modes.clear()
        self.requested_settings.clear()
        self._alarm_seen.clear()
        self._alarm_since.clear()
        tasks = [task for task in self._media_tasks if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(live.async_close() for live in self._live_sessions), return_exceptions=True)
        self._live_sessions.clear()
        self._media_tasks.clear()
        self._relay_states.clear()
        self._live_startup_failures.clear()
        if self._recordings_client is not None:
            self._recordings_client.clear()
        await super().async_close()
