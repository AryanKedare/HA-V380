# V380 Cloud for Home Assistant — 1.1.0

A Home Assistant integration with a working cloud camera path and a documented set of supported protocols. Originally built from static analysis of supplied
V380 Pro **2.2.90** APKs. It signs in to the V380 cloud account, creates camera
entities, and exposes saved cloud footage through Home Assistant's Media browser.
A local camera IP address or Android runtime is not required.

The existing cloud **Restart** button (introduced in 0.1.9) was reconstructed from
the publisher-signed V380 Pro **2.2.92** APK. It reads current settings before
rebooting and requires protocol 31, advertised reboot support and no configured
power timers. Actual camera reboot remains unverified. See
[device-control evidence and Wi-Fi findings](research/DEVICE_CONTROL.md).

**Direct cloud live decoding is confirmed on one AWT3710D camera.** A user-run
test decoded 201 H.264 frames at 640×360 over 10.599 seconds, using device
protocol 31. The camera runs `AppEV2W_VA3_V1.3.6.1_20231113` software and
`Hw_AWT3710D_XHR_V1.0_WF_20231113` firmware. Stable long-running Home Assistant/
browser playback, recordings and other firmware remain unverified.

Live video now uses binary cloud forwarding (mode 1022), which passed that test.
The earlier JSON/1002 path failed this camera's stream handshake. Newer cameras using
MQTT/key exchange (`type >= 2`) are explicitly unsupported for live video.
Their saved cloud recordings can still be supported independently.

The current full suite passes on Home Assistant Core 2026.11.0 and Python
3.14.10. Real camera, network and browser longevity still need verification.


## Apple Home and iCloud+ recording (Home Assistant 2026.12+)

Home Assistant **2026.12** adds native **HomeKit Secure Video** support. The existing
V380 camera entity can be exported as a separate HomeKit **camera accessory** and
configured for iCloud+ recordings without replacing this integration's working
cloud stream. **A motion sensor is required**: use the integration's
Motion sensor (delayed by up to about 15 seconds, see below) or another motion entity
through HomeKit's `linked_motion_sensor` option; enabling the camera alone will
not create motion-triggered recordings.

For exact Apple Home, HomeKit Secure Video and motion sensor setup steps, plus
important limits for pan/tilt controls, see **[Apple Home setup](docs/HOMEKIT.md)**.
Native V380 Pro motion detection and pan/tilt do exist on compatible cameras.
This integration now contains candidate **legacy cloud PTZ movement buttons**
on a separate short-lived authenticated connection; the exact motion and stop
packets are based on documented V380 protocols and have been confirmed working with one user's camera. Compatibility with
other camera models is not guaranteed. The Apple Home app
does not directly offer a camera PTZ joystick; include the directional buttons
as HomeKit switches where supported. The existing V380 live/recording pipeline
is unchanged.

## Install

To install this release from its extracted source bundle, run in that
source directory:

```sh
sh install.sh --source . --config-dir /config
```

Restart Home Assistant afterward and retain the existing integration entry.
The online installer still downloads the **merged 1.0.2 release** by default, which
does not contain the 1.1.0 features; use `--source` or `--ref` for those.
You can install a specific version using `--ref REF`.

Download [install.sh](install.sh) and run it in your Home Assistant terminal:

```sh
sh install.sh --config-dir /config
```

The installer downloads the pinned 1.0.2 release commit by default. It needs `curl`
or `wget` and `unzip`. Change `--config-dir` for a different configuration path;
the directory must already contain `configuration.yaml`. Existing component
files are backed up under `.v380-cloud-backups` in that config directory.
Installation is staged before replacement, and a failed replacement restores
the previous component. Restart Home Assistant afterward and keep the existing
integration entry.

For an offline install from an extracted repository, use
`sh install.sh --source . --config-dir /config`. To choose another GitHub branch,
tag or commit, use `--ref REF` instead of `--source`. The installer does not
request credentials or change `configuration.yaml` or saved integration entries.

To install manually:

1. Download and extract this repository using **Code → Download ZIP**, or clone it:

   ```sh
   git clone https://github.com/AryanKedare/HA-V380.git
   ```
2. Copy `custom_components/v380_cloud` into your Home Assistant configuration
   directory, so the manifest is at `/config/custom_components/v380_cloud/manifest.json`
   on a typical Home Assistant OS installation.
3. Restart Home Assistant.
4. Open **Settings → Devices & services → Add integration → V380 Cloud**.
5. Enter the same email/phone account and password used for regular V380 Pro
   sign-in. For a phone account, use the country-code/account format used by the
   app. Enter the account password directly in Home Assistant.

## New in 1.1.0: not yet confirmed on a real camera

The features in the next three sections were recovered from the V380 Pro app and
tested only against simulated servers. They are offered for every legacy camera,
because the camera's abilities are not known in advance; a camera without a
speaker, siren or motor ignores or refuses the request. Disable the entities you
do not need. Newer key-exchange cameras are excluded.

## Talk through the camera

Each camera gets a `media_player.*_speaker` entity. Use it like any other speaker:

```yaml
action: tts.speak
target:
  entity_id: tts.home_assistant_cloud
data:
  media_player_entity_id: media_player.your_camera_speaker
  message: Please leave the parcel at the door.
```

To speak live, add the hold-to-talk card. It is registered automatically; reload
the browser page after updating.

```yaml
type: custom:v380-talk-card
entity: media_player.your_camera_speaker
```

Browsers allow the microphone only when Home Assistant is opened over **HTTPS**
(or on `localhost`). Connecting takes a few seconds; words spoken meanwhile are
sent once the camera answers. One sound plays at a time, for up to three minutes.

## Motion detection

- `binary_sensor.*_motion` turns on for 30 seconds after a motion, person, pet
  or vehicle alarm; `binary_sensor.*_person` only when V380 says it was a person.
- `event.*_alarm` fires once per alarm message with its type, for automations.
- `switch.*_motion_alerts` is the camera's own alarm switch, as in V380 Pro. **It must
  be on**, because the camera reports nothing otherwise. Turning it off also stops
  the app's notifications. It is read at startup and every 30 minutes.

Alarm messages are requested every 15 seconds while one of these entities is
enabled, so detection is delayed and is not suitable for a security alarm. The
request carries the camera's account name and an MD5 hash of its password, as in
the app, always over HTTPS. If alarms appear in V380 Pro but not here, check
`last_alarm_result` in the integration's diagnostics; 100 means success.

## Siren, tracking, night vision and presets

- `siren.*` sounds the camera alarm, 30 seconds by default and 60 at most.
- `switch.*_motion_tracking` lets a pan/tilt camera follow movement.
- `select.*_night_vision` chooses On, Off or Auto.
- `select.*_go_to_preset` moves to one of eight positions. Save them in V380 Pro first.
- `button.*_flip_picture` turns the picture upside down, or back.

Cameras do not acknowledge these commands. Home Assistant shows the last value
you asked for, which is unknown after a restart.

## Camera floodlight (cloud control)

The app's native floodlight has **Auto**, **On**, and **Off** modes. Candidate
legacy cloud cameras now get a `light.*_floodlight` entity for manual On/Off
(also exposed to Apple Home through HomeKit Bridge) and a
`select.*_floodlight_mode` entity to restore motion-triggered **Auto**.
The commands use the same separate authenticated cloud relay used by the
working PTZ controls; live video/audio are unchanged.

The modes are **optimistic command state**. The vendor protocol does not
report physical light output or confirm a successful change. The light entity
is unknown while Auto mode is selected, because the spotlight can switch on
and off with camera detection. After restart the mode is unknown until
you send a new command. Do not equate floodlight state with native motion
events. On/Off/Auto controls were confirmed working by one camera owner;
other firmware may behave differently.

## Pan and tilt (legacy cameras; hardware verification required)

For candidate legacy cameras, Home Assistant exposes four camera-device buttons:
**Move up, Move down, Move left, Move right**. A press creates a separate cloud
relay session, sends a bounded ~0.75-second directional pulse, and sends stop.
Each device can have one motion request at a time, and restart and PTZ requests
are serialized. These commands do not change the existing live HLS stream.

The legacy command shape is supported by independent V380 source code, but the
camera's actual command acceptance and motor direction are not acknowledged by
the protocol. **Do not assume the buttons work until you test on your own model.**
Newer key-exchange/MQTT cameras are excluded. As an Apple Home workaround,
expose the HA directional buttons as HomeKit switches; no native camera PTZ
interface exists in Apple Home.

## Restart a camera

Open **Settings → Devices & services → V380 Cloud → camera device**, then press
**Restart** under Configuration. Candidate legacy cameras receive the button;
its current capability is verified when pressed. No local camera IP is needed.

The action signs in to the device, reads its current settings and sends one
reboot request. It preserves the writable settings represented by the app's
parameter format. Protocols other than 31, a camera without the reboot capability,
power-timer layouts and newer MQTT/key-exchange cameras return an unsupported
error before a settings write. Factory reset is not exposed.

If the connection closes without a valid acknowledgement, Home Assistant reports
an unknown result and does not retry. Check the camera before pressing again.
Restart is independent of live-video health, so a failed stream need not prevent
the control action. Real-camera compatibility still needs verification.

### Remote Wi-Fi changes

The [V380-Python Wi-Fi command](https://github.com/codebyzen/V380-Python/blob/main/v380.py#L512)
uses direct TCP access to the camera. It can be used from the camera's network
or through a suitable VPN. It does not provide a V380 cloud-only Wi-Fi action.
Static V380 Pro analysis found a separate legacy relay command and a newer
platform action, so this is a possible future extension. Neither is exposed by
this integration. See the [protocol investigation](research/DEVICE_CONTROL.md#cloud-only-wi-fi-changes).

This is a manual custom-component installation from
[AryanKedare/HA-V380](https://github.com/AryanKedare/HA-V380).

## Test cloud and Home Assistant playback

Use the standalone [v380_full_test.py](v380_full_test.py) to test cloud login,
camera discovery, actual live-video decoding and saved-recording decoding.
It can also check an installed Home Assistant integration with `--ha-url`.
See [V380_TESTING.md](V380_TESTING.md) for setup, sampling limits and results.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install aiohttp cryptography av certifi
.venv/bin/python v380_full_test.py --self-test
.venv/bin/python v380_full_test.py
```

If the camera has no cloud recordings, use
`.venv/bin/python v380_full_test.py --live-only`. Tester 1.5.0 uses the same
forwarding transport as the integration by default. For protocol comparison,
`--live-transport legacy` selects the older JSON/1002 path. Failures retain
bounded stage/result diagnostics; no response bodies or credentials are printed.

Credentials are prompted locally. The default report contains sanitized results;
footage is saved only when `--save-media` is supplied. The script reports newer,
unsupported live transports as incomplete.

## Watch live video

Open the camera entity created under the integration, or add a Picture Entity
card to a dashboard. Replace the example entity with your actual camera entity:

```yaml
type: picture-entity
entity: camera.your_camera
camera_view: live
show_name: true
show_state: false
```

Home Assistant fetches the remote cloud relay, decrypts supported compressed
video, and serves it through its normal streaming component. Live microphone audio is now handled for known V380 legacy formats:
v31+ encrypted IMA-ADPCM blocks and older continuous ADPCM/A-law. Audio is
converted to AAC for Home Assistant's HLS pipeline, without changing its
working H.264/H.265 video. Codec compatibility with your camera still needs
testing; an unsupported audio type does not interrupt video. Home Assistant's
camera views start **muted**: use the speaker button in the player. If it stays
silent, download the integration's diagnostics after watching for a few seconds:
`last_live_media` shows whether the camera sent sound (`audio_frames`) or an
unsupported kind (`audio_ignored`). H.264 is the best-supported browser format; H.265 depends on
the browser and device. Multi-lens panorama reconstruction is not implemented.

Playback uses Home Assistant's HLS pipeline. Version 0.1.5 declines automatic
WebRTC providers for this authenticated MPEG-TS proxy; matching an HTTP URL scheme
does not establish compatibility with its expiring signatures or shared stream.
Native WebRTC is not implemented. After updating, restart HA and refresh the
dashboard so the camera capabilities are reloaded. A custom card explicitly
forcing WebRTC must use HLS instead, or open the camera's built-in entity view.

Automatic authentication recovery is enabled without an extra setting. When
an account token expires, the integration signs in once with the credentials
already saved in Home Assistant and retries the request. Concurrent requests
share that login. If the saved password is rejected, Home Assistant still asks
you to reauthenticate.

Live sessions reconnect after temporary network failures and a 15-second video
stall, using a fresh device login. Recovery allows three consecutive retries
with 1/2/4-second delays and resumes video only from a keyframe. Thirty seconds
of healthy video restores the retry budget. A device-password rejection refreshes
cloud camera credentials once; it does not immediately prompt for your cloud
account password. Long outages, codec changes and unsupported firmware still
stop playback. Real Home Assistant recovery needs testing on your installation.

Version 0.1.4 also fixes local Home Assistant playback URL renewal. Signed URLs
last ten minutes; the active stream receives a new URL after eight minutes.
Repeated source requests reuse that URL without postponing its renewal timer,
and an idle cached stream is refreshed before reuse. This prevents those paths
from retrying an expired signature. A configured account temporarily unavailable
during reload returns HTTP 503 with `Retry-After`, rather than a permanent 404.
Unknown accounts and cameras still return 404. No authentication checks are bypassed.

Version 0.1.6 fixes camera loss during cloud device-list refreshes. Missing or
partial owned/shared sections update known cameras without treating omissions
as removals. An apparent removal is checked with one additional request. If a
previously populated catalog becomes empty, one saved-credential session refresh
is performed before confirmation, providing the recovery that a manual reload
can otherwise trigger. Confirmed removals are still honored. Concurrent refreshes
share a committed result, and playback routes use that same client snapshot.

Version 0.1.7 refreshes the reconnect URL without stopping active HTTP video.
Idle streams are retired before a new viewer adds HLS outputs, isolating old
worker cleanup. A temporary metadata-poll error no longer hides a known camera
while video is healthy; confirmed removal, auth rejection and video failure
remain unavailable. Startup is bounded to 25 seconds within Core's 30-second
reader budget, and a disconnected viewer promptly cancels its upstream session.
Diagnostics include sanitized `live_stream_failures` and `last_live_failure`.

Version 0.1.8 retains per-camera relay history across HTTP reconnects. A recent
working relay is tried before discovery; failed or cancelled startup attempts
move behind alternatives. Cached routes expire after 15 minutes, and failed
routes are deprioritized for 60 seconds. Fresh discovery remains available.

After a startup network timeout, the next request can refresh the saved account
session and camera catalog automatically, at most once per account every five
minutes. An account API outage can still use cached device credentials; a real
password rejection starts normal reauthentication. Diagnostics retain the actual
dispatcher/login/relay/media stage and bounded progress counters, plus
`live_session_recovery_attempts`. Relay addresses and credentials stay private.

## Audio in Home Assistant and Apple Home (1.0.1)

Live video carries sound from the camera only; to talk back, see [Talk through the camera](#talk-through-the-camera).
The live cloud decoder accepts supported V380 audio packets and the HA stream
includes AAC audio. Some models use other codecs and remain video-only. The
existing V380 recording browser serves vendor recordings unchanged.

In Apple Home, **HomeKit Bridge does not enable camera audio by default**.
Set `support_audio: true` on your camera's HomeKit entity configuration, or
use the corresponding HomeKit Bridge camera options when available. Ensure
Apple Home playback is unmuted. For example, in a YAML-managed camera:

```yaml
homekit:
  - name: V380 Camera
    mode: accessory
    filter:
      include_entities:
        - camera.your_v380_camera
    entity_config:
      camera.your_v380_camera:
        support_audio: true
```

This applies to a YAML-managed HomeKit instance only; don't duplicate an
existing UI-managed bridge. Audio is not guaranteed on every camera firmware.
This change does **not** implement microphone-to-camera speaking.

## Browse saved cloud footage

Open **Media → V380 Cloud recordings → account → camera → date → recording**.
The integration uses the account's existing cloud-storage access and retention.
A cloud recording must already exist and be accessible in V380 Pro.

Supported implementations:

- Legacy UCloud date/file catalogs and MP4 downloads.
- S3 date/file catalogs, temporary credentials, and MPEG-TS segments presented
  as an HLS recording. SigV4 requests are signed inside Home Assistant.

Vendor credentials and vendor download URLs stay on the backend. The browser
receives temporarily signed Home Assistant playback URLs. MP4 requests retain
byte-range support for seeking.

Some V380 recording servers use HTTP. The integration defaults to refusing
those requests. If the Media browser reports that legacy HTTP is required, open
**Settings → Devices & services → V380 Cloud → Reconfigure** and enable
**Allow unencrypted legacy cloud recording access** only if you accept sending
cloud tokens and video over those vendor HTTP connections. This preference does
not change the camera's settings.

## Compatibility and troubleshooting

| Result | Meaning / next step |
| --- | --- |
| Login rejected | Check the regular cloud account/password and phone account format. Social login is not implemented. |
| Camera appears but live transport is unsupported | The account may contain a newer key-exchange camera. Its live protocol needs further work; check recordings separately. |
| Live fails to start | Regional routing, firmware framing or device authentication may differ. Capture the error and camera software/firmware version for diagnosis. |
| Live repeatedly times out / reload restores video | Install 1.0.1 and restart Home Assistant. Relay history survives reconnects, and startup timeouts allow a bounded automatic session refresh. If it persists, share the sanitized last_live_failure diagnostic. |
| HA live URL returns 401 / 404 | A local playback authorization or route lookup failed. Version 0.1.4 fixes renewal and cached-stream reuse, and makes temporary reload failures retryable. A persistent 404 still needs account/camera availability checks. |
| Failed to start WebRTC stream | Install 1.0.1, restart HA and refresh the dashboard. V380 advertises HLS only. Use the built-in camera view if a custom card explicitly forces WebRTC. |
| Camera missing / playback proxy not ready | Version 0.1.6 recovers incomplete catalogs automatically. If a camera remains absent, confirm its account membership in V380 Pro and check integration diagnostics. An uninitialized local proxy still needs the entry to finish setup. |
| Camera works after reload, then disappears | Install 1.0.1. Partial catalog replies retain known cameras, and a suddenly empty catalog gets one automatic session refresh. Integration diagnostics include catalog completeness, response result and recovery counts. |
| Immediate exit / HLS format not configured | Install 0.1.8 and restart HA. Renewal keeps active video running, and old-worker cleanup is isolated from new viewers. Persistent upstream failure is reported with sanitized phase/stage/result diagnostics. |
| Recording requires legacy HTTP | Use the explicit Reconfigure preference described above. |
| No dates | Confirm this account can view saved cloud recordings in V380 Pro. |
| Recording opens but browser cannot decode it | Try a browser/device supporting its codec. Recordings are not transcoded. |

Integration diagnostics contain aggregate counts and sanitized stage/result enums. Do not share passwords,
access tokens, Home Assistant signed playback URLs, or raw credential responses.
For troubleshooting, the displayed error and camera firmware/software versions
are usually enough to identify the next protocol branch to investigate.

## Optional account compatibility probe

`tools/probe.py` can check the account from a terminal without Home Assistant.
It prompts for credentials, does not save them, and prints a sanitized JSON
report without camera IDs or names. It contacts the account's V380 cloud
services; it does not change device settings or save footage.

Use Python 3.11+ in a virtual environment with `aiohttp` and `cryptography`:

```sh
python3 -m venv .venv
.venv/bin/pip install aiohttp cryptography
.venv/bin/python tools/probe.py
```

To check one remote keyframe and the newest recording's container:

```sh
.venv/bin/python tools/probe.py --test-live --test-recordings
```

Select another camera with `--camera 2`. The separate
`--allow-insecure-http` flag permits the legacy HTTP recording requests described
above. No password is accepted as a command-line argument.

## Validation and remaining work

The test suite includes real loopback dispatcher/login/relay and account
fixtures, independent video decoding with FFmpeg/PyAV, an independent botocore
signature comparison, and real Home Assistant authentication/proxy middleware.
These checks make no requests to a real vendor account.

The full suite passes **215 tests and 66 subtests**, exit status 0, on Core
2026.11.0 / Python 3.14.10. It includes real HA authentication, a live local HTTP
video fixture, Core's worker, HLS generation and independent fragment decoding.
New control checks cover independent packet encryption, current-settings
preservation, capability/layout refusal, local dispatcher/login/read/write
traffic, uncertain acknowledgements without replay, cancellation, concurrent
presses and real HA button services. Physical reboot remains unverified.
Renewal, retry, idle reuse, disconnect cleanup, metadata outage and privacy are
covered. Sixteen regressions from 0.1.8 cover relay cache reuse, cancelled startup
failover, discovery outages, expiry, account recovery cooldown/concurrency and
genuine password rejection. The HTTP startup test verifies the actual failed
stage and records the recovery trigger. The exact missing-HLS error reproduces against 0.1.6 during renewal in
worker backoff; the patched worker retains its HLS output.

The historical Core 2026.10.2 adapter shutdown issue did not occur in this current
run; its original cause remains undetermined. See the validation notes for scope
and history. The standalone tester is 1.5.0, with matching protocol hashes
and a passing 15-frame video self-test.

The user-run report establishes direct cloud playback on the camera listed
above. Home Assistant/browser playback, reconnect behavior, long-running source
renewal, recordings and other camera models still need verification.
See [validation notes](docs/VALIDATION.md) and
[Home Assistant implementation notes](docs/HOME_ASSISTANT.md).

Development target: Home Assistant Core **2026.11.0**, Python **3.14.2+**;
checked with **3.14.10**.
Install `requirements-dev.txt` in an isolated environment to run `pytest tests`.
The standalone protocol tests do not require importing Home Assistant.

## Analysis evidence

- [Investigation ledger and account protocol](research/INVESTIGATION.md)
- [Legacy live relay protocol](research/LIVE_PROTOCOL.md)
- [Saved-recording protocol](research/RECORDINGS_PROTOCOL.md)
- [Account JSON schema audit](research/apk_account_schema.json)
- [Recording JSON schema audit](research/apk_recording_schema.json)

The supplied APKs, extracted native libraries, account credentials, and vendor
recordings are not included. The integration contains a Python reimplementation;
no Android native code is redistributed.
