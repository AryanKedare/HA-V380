# Talkback, alarms and live controls — 23 December 2026

## Evidence boundary

Static analysis only. No camera, relay account or alarm account was contacted.
Values marked *unproven* need a test on a camera.

| File | SHA-256 |
| --- | --- |
| `base.apk` | `41777ca38be5fe6c74a1a73dab25b6fcf83e623533ee85a6f7a24b5276e473ff` |
| `split_config.arm64_v8a.apk` | `ed38d0d7dd1f9a0067d3538fa5293f53b2ab90354dcbc8f711dcc0ed6da230d8` |

These differ from the APKs identified in the other notes in this folder. Integers
are little endian. Implemented for login platform `type` 0/1 only.

## Talkback

`sendSpeakAudioToServer`, `libhsMediaLibrary.so` VA `0x4c52c`. With live view
running, the app opens a second TCP connection to the same relay and port.

- Request, 256 bytes: u32 `377`, u32 mode, domain @8 (50), port @58, device ID @62,
  live login handle @66, session @70, stream @74.
- Reply: u32 `477`, u32 result; `1000` is success here, unlike the usual `1001`.
- Audio: u32 `1013`, u8 fragment count @4, u8 index @5, u8 codec `0x16` @6,
  u16 length @13, u8 sequence @15, payload @16 (at most 496 bytes).
- Payload: 505 mono samples as one 256-byte IMA ADPCM block, i16 predictor, step
  index, zero, then low nibble first. AES-ECB with the media key for version 31+.
- Heartbeat: 16 bytes starting u32 `188`, after three seconds without sending.
- Rate: 8 kHz, or 16 kHz when the media parameter packet says so.

*Unproven:* the app pairs mode `1002` with its own login. This integration uses
forwarded logins (`1022`), so it asks for `1022` first and then `1002`. No
audio is sent before a request is accepted.

## Live-socket controls

Action sender, VA `0x444c8`. Every packet is 16 bytes, with no reply.

| Command | Layout after the command | Use |
| --- | --- | --- |
| `0x2101` | u32 0, u32 `4097`/`4096` | Microphone on/off |
| `171` | u32 `103`, u32 preset from 0, u8 lens @12 | Go to preset |
| `185` | u32 `1001`/`1002`, u32 seconds | Siren on/off |
| `190` | u32 `1000` | Flip picture (toggle) |
| `197` | u32 `1001` on, `1002` off, `1003` auto, u8 1 @8, u32 starlight @9 | Night vision |
| `199` | u32 `1002`, u32 `1100`/`1101`, u8 lens @12 | Motion tracking |

Reply `1168` of the app's own login (mode 1002) carries ability flags: speaker @101, pan/tilt
@102, flip @103, presets @104 with their count @105, night vision @115, tracking
@116 and siren @122 (2 or 3). Whether forwarded replies share that layout is
*unproven*, so it is not used to hide entities. Zoom (`195`) and lens linkage
(`189`) are not implemented.

## Camera alarm switch

`DeviceAlarmSetting`, relay port 8800, using the header described in
[DEVICE_CONTROL.md](DEVICE_CONTROL.md).

- Read: command `121`, rest of the password ciphertext @130. Reply `221`/`1001`, 412 bytes: has
  alarm settings @32, main switch @36, motion switch @40 (`1000` on, `1001` off).
- One-key switch: command `881`, action `144` @130, `1000` arm or `1001` disarm
  @134, rest of the ciphertext @216. Reply `244`/`1001`.

The complete alarm record (command `122`) holds areas and schedules. It is not
written, because a mistake there would lose the owner's settings.

## Alarm messages

`PushMessageUtils.getLatestAlarmMessage`:
`https://pushregcheck.nvcam.net/GetSSAlarmMsg/NVSSGetAlarmNewMessageList`,
form fields `type=1` and `param` = Base64 JSON with `ftime`, `did`, `count`, `type`,
`usr` (Base64), `key`, `pwd` (MD5 of the settings password), `version`,
`filter_tag` and `filter_summary`. Times are Unix milliseconds. The reply is Base64 JSON;
`result > 0` and `desc == 100` mean alarms are present, and the app treats
everything else as none. The app's plain-HTTP fallback servers are not used.

Types: 1 smoke, 2 motion, 3 PIR, 8 person, 9/14 doorbell, 11/12 high/low
temperature, 13 crying, 15/1000 call, 18 vehicle, 19 pet, 21/28 animal, 102/103
battery off/on. With `platform == 1`, `service & 2` is a person, and `event`
gives 1 motion, 7 sound, 8 call, 9 perception, 1001 doorbell, 1002 low battery.
