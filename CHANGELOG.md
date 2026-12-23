# Changes

## 1.1.0 — 23 December 2026: talkback, motion detection, sound fix

Implemented from static analysis of V380 Pro and tested against synthetic
relays. **None of the new camera commands has been confirmed on a real camera.**

- **Live sound:** declare a constant 16-kHz AAC track from the first video
  packet and fill it with silence until the microphone delivers. Home Assistant
  chooses its audio track once, so a late microphone used to mean no sound for
  the whole session. The camera is now also asked to switch its microphone on
  (command 0x2101), 16-kHz microphones play at the right speed, and microphone
  frames are recognised by the inner type the app uses.
- **Talkback:** a speaker media player for text-to-speech and sound files, and a
  hold-to-talk dashboard card (`custom:v380-talk-card`) for live speech.
- **Motion detection:** Motion and Person binary sensors and an Alarm event
  entity, from V380 alarm messages polled every 15 seconds over HTTPS.
- **Motion alerts** switch: the camera's own alarm switch, read back from it.
- **Siren**, **Motion tracking**, **Night vision**, **Go to preset** and
  **Flip picture** controls.
- Diagnostics add `last_live_media` and `last_alarm_result`.
- Repair four tests that failed before this release.

## 1.0.2 — 22 December 2026: native cloud floodlight control

- Add legacy cloud mode command (0xc4) for floodlight On/Off/Auto.
- Expose Home Assistant Light entity (manual On/Off) and Select entity
  (On/Off/Auto) on the camera's existing device; HomeKit can expose the light.
- Keep physical light output unknown in Auto mode and do not infer motion events.
  The last requested mode is an assumed state and is not hardware readback.
- Use isolated authenticated cloud relay, do not replay uncertain mode writes,
  and serialize floodlight operations with camera PTZ and restart.
- Do not modify the working camera live video, audio, PTZ, or recordings.
- On/Off/Auto commands were confirmed working by a camera owner. This is
  hardware feedback, not full compatibility testing across V380 devices.
- The default installer now points to the merged 1.0.2 source snapshot.
- Two-way talkback and native V380 cloud alarm-event retrieval remain separate
  unimplemented features.


## 1.0.1 — 22 December 2026

- Allow supported V380 legacy microphone audio in the cloud forwarder.
- Decode self-contained encrypted 8-kHz IMA-ADPCM blocks (protocol 31+),
  legacy continuous IMA-ADPCM and G.711 A-law.
- Convert audio to AAC with Home Assistant's PyAV dependency and multiplex it
  alongside the **unchanged** video track in MPEG-TS/HLS.
- Do not let unsupported audio break the already-working camera stream.
- Document HomeKit Bridge's separate `support_audio: true` requirement.
- Does not implement two-way talk. A user confirms the installed camera's
  existing video, PTZ controls and live audio work with these changes.
  This is device-specific user verification, not a full HA automated-suite pass.
- Update the installer default reference to the merged 1.0.1 snapshot.


## 1.0.0 — 22 December 2026

- Present the working V380 Cloud integration without a blanket Experimental label.
  Preserve the existing cloud video pipeline, authentication and recovery logic.
- Include the supplied V380 brand icon using Home Assistant's local custom
  integration branding directory (`brand/icon.png`, Core 2026.3+).
- Document native HomeKit Secure Video recording on Home Assistant 2026.12+,
  camera accessory mode, iCloud+ requirements and motion-sensor linking.
- Clearly distinguish supported streaming from missing cloud motion-event and
  PTZ protocols. No synthetic motion events or unverified control packets are
  sent; Apple Home has no native camera pan/tilt controller.

- Add legacy cloud PTZ directional buttons using independent, bounded 0xAA
  commands with automatic stop over a separate mode-1022 control session.
  Concurrent PTZ/restart requests for the same camera are blocked.
- Acknowledge native app motion events and PTZ support as existing camera
  capabilities; vendor motion-event retrieval remains unimplemented.

No existing live-streaming logic changes. Actual PTZ motor movement and HKSV
recordings have not been verified with the user's camera. Do not represent a
submitted PTZ command as physical confirmation.

## 0.1.9 — 12 December 2026

- Add a configuration-category Restart button for legacy cloud cameras. The
  action reads current parameters, verifies reboot support and preserves the
  represented writable settings before sending reboot value 2. Factory reset
  value 1 is excluded. No mutating request is automatically retried.
- Bound initial support to protocol 31 and zero power timers. Newer control
  transports remain unsupported. Concurrent writes are rejected and account
  unload cancels and joins control operations. Unknown acknowledgement is
  reported separately from an explicit camera refusal.
- Recover the command from a publisher-signed V380 Pro 2.2.92 APK and document
  the evidence, separate factory-reset operation, packet/auth layout and
  cloud-only Wi-Fi extension boundaries in `research/DEVICE_CONTROL.md`.

The full suite passes 215 tests and 66 subtests on Core 2026.11.0 / Python
3.14.10. The Restart path is verified against static instructions and local
simulated services; actual camera reboot remains unverified. Install this snapshot using
`install.sh --source .`; the default online installer remains pinned to 0.1.8.

## 0.1.7 — 5 November 2026

- Renew the public reconnect source without forcing active video to exit. A
  0.1.6 replay on Core 2026.11.0 reproduces the missing-HLS ValueError when
  renewal interrupts worker backoff and queued cleanup removes the output.
- Retire idle/lost-output objects before new HLS viewers attach. Join preloaded
  workers on retirement/unload without changing shared camera preferences.
- Keep cached cameras available through transient metadata errors while honoring
  auth rejection, removal, explicit offline state and failed video.
- Bound startup to 25 seconds within Core's 30-second reader budget; cancel
  abandoned viewers before another upstream session can overlap. Normal viewer
  closes are not recorded as relay failures. Report sanitized failure details.
- Target Core 2026.11.0 and Python 3.14.2+; the current 3.14.10 run completes
  cleanly with 163 tests and 14 subtests passing. Seven real-HA pipeline tests
  exercise local HTTP, Core's worker, HLS and independent fragment decoding.

Camera/network/browser longevity remains to be verified. The portable cloud
transport and standalone tester 1.4.0 are unchanged. The historical 2026.10.2
shutdown issue did not occur in this current run; its original cause is unknown.

## 0.1.6 — 5 November 2026

- Preserve known cameras when a device-list response is partial, a catalog
  section is missing/null, or a shared row cannot be decoded. Authoritative
  owned/shared sections are handled independently; omissions are not empty lists.
- Confirm an apparent removal with one additional catalog request. If all known
  cameras disappear, refresh the saved cloud session once before confirmation.
  A confirmed removal is honored; failures cannot erase the last committed list.
- Serialize catalog commits and let concurrent refresh callers share the result.
  Use the client's current snapshot for media-route ownership checks, avoiding
  a 404 from an older coordinator snapshot. Incomplete unknown lookups are 503.
- Add aggregate catalog completeness, result and recovery counters to integration
  diagnostics. Tester 1.4.0 embeds the new account code and reports these fields.
- Pin the installer to 0.1.6. Offline checks: 20 catalog, 24 source/route,
  20 auth/relay recovery, six forwarding, four shared parsing, 12 standalone
  report and eight installer checks pass. The 15-frame self-test also passes.

The user reports a missing-camera error and playback restored by reloading the
integration. Partial-reply cache erasure is reproduced in fixtures; the actual
failing vendor response was not captured. Real HA longevity remains unverified.

## 0.1.5 — 4 November 2026

- Keep V380 cameras on Home Assistant's HLS stream pipeline by declining
  automatically selected WebRTC providers. The local authenticated MPEG-TS URL
  requires its source lifecycle to be managed by the HA stream path; native
  WebRTC is not implemented. Streaming and stream-derived stills remain enabled.
- Distinguish an absent camera, an uninitialized local playback proxy, and
  unreadable camera credentials from generic cloud response failures. Preserve
  genuine account reauthentication and bounded renewal retries.
- Log only bounded diagnostic fields for source failures, never exception text,
  credentials, URLs or server responses. Pin the installer to 0.1.5.
- Offline validation: 20 source/route lifecycle checks, 20 auth/relay recovery
  checks and eight installer checks pass. A separate contract check runs the
  exact Core 2026.10.4 provider/capability methods with a synthetic backend.

The user reports Core 2026.10.4 playback stops with a WebRTC source-preparation
error after 0.1.4 worked initially. This change uses HLS and improves diagnosis;
it does not establish that a separate cloud or metadata failure is resolved.
Installed HA/browser playback still needs verification. The portable protocol
and standalone tester 1.3.0 are unchanged.

## 0.1.4 — 4 November 2026

- Fix signed Home Assistant live URL renewal: repeated source requests now
  reuse the active URL without postponing its eight-minute renewal deadline.
  Issuing and applying a replacement source happen together under one lock.
- Refresh an existing HA stream before reuse when its renewal deadline passed
  while idle. Cancel renewal and reject late results during entity unload.
- Return retryable HTTP 503 for a known integration temporarily unloaded or
  unavailable camera metadata after a failed poll. Preserve HTTP 404 for unknown
  accounts and cameras, and keep all media routes authenticated.
- Pin the installer to the 0.1.4 component. Add 14 offline source/route lifecycle
  regressions; all pass. Eight isolated installer tests also pass.

The user reports playback starts in HA on 0.1.3, then fails with local 404/401
responses. URL lifecycle defects are covered offline; stable real HA playback
after this fix still needs verification. The standalone protocol tester remains
1.3.0 because the portable cloud transport is unchanged.

## 0.1.3 — 3 November 2026

- Recover expired account tokens automatically using saved credentials, with
  one retry and a shared login for concurrent requests. Fall back to saved
  credentials if token renewal is rejected; retain real password reauthentication.
- Reconnect interrupted live sessions with a fresh device login, three bounded
  retries, backoff and keyframe resumption. Detect video stalls even when audio
  continues. Close old sessions before retrying and stop recovery on unload.
- Refresh camera credentials once after device-login rejection. Persistent
  device rejection no longer starts an unrelated cloud-password prompt.
- Standalone tester 1.3.0 uses the same recovery and reports live reconnect count.
- Add `install.sh` with a pinned 0.1.3 default, configurable Home Assistant
  path/ref, offline source support, staged replacement, backups and rollback.
- Add isolated installer tests for fresh installs, upgrades, failure recovery,
  config preservation, download failures, and curl/wget download paths.
- Offline checks: 41 forwarding/API/video/recovery tests passed, one loopback
  test skipped; eight installer tests and the standalone self-test passed.

Automatic recovery has synthetic coverage; real Home Assistant playback and
long-running reconnection still need validation. The historical adapter-test
shutdown crash remains unresolved.

## 0.1.2 — 3 November 2026

- Use binary device login and mode-1022 cloud forwarding for Home Assistant
  live sessions. The previous JSON/mode-1002 session failed the user's camera.
- Keep device-login protocol versions separate from the opaque forwarding
  reply body; retain bounded diagnostics and close sessions on failure/unload.
- Support bounded variable-length relay replies and both selective video-AES
  modes. Device username/password variants are tried only for specific errors.
- Standalone tester 1.2.0 uses forwarding by default; `--live-transport legacy`
  retains the old path for comparison. Remove the unconfirmed code-100 bypass.
- User-run validation on one AWT3710D camera: protocol 31, 201 decoded H.264
  frames, 640×360, 10.599 seconds. This establishes direct-cloud sampling only.
- Current forwarding/API/video checks: 21 passed, one loopback test skipped by
  sandbox restrictions; standalone self-test decoded 15 synthetic frames.

Home Assistant/browser playback and cloud recordings remain unverified. The
previously documented adapter shutdown-test crash was not resolved or rerun.

## 0.1.1 — 19 October 2026

- Preserve the failed live-protocol stage and bounded server result/error codes
  when every cloud relay fails. The previous wrapper discarded these details.
- Distinguish dispatcher DNS/connect/read, device-login, relay-handshake and
  media failures without exposing raw server responses or private identifiers.
- Standalone tester 1.1.0 adds `--live-only` for cameras without cloud recordings;
  it skips recording requests in both direct-cloud and Home Assistant checks.
- Add regression tests for diagnostics privacy, relay failure propagation and
  live-only scope. Protocol/proxy/diagnostic suite: 53 passed plus 3 subtests.

Real-camera live playback remains unresolved. This release improves diagnosis;
it does not claim to correct the unknown transport failure in the user's report.
The separately documented Home Assistant adapter shutdown-test crash remains.
