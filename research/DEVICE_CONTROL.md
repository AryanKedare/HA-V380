# Camera restart and remote Wi-Fi investigation

## Evidence boundary

The restart implementation is reconstructed from static inspection of V380 Pro
**2.2.92**, package `com.macrovideo.v380pro`, version code **230**. The
[publisher's download page](https://www.macro-video.com/support/support-download)
links to the [RuStore listing](https://www.rustore.ru/catalog/app/com.macrovideo.v380pro).
The downloaded APK is 300,429,956 bytes, SHA-256
`78cbfda4bb94af974f4e8828e10ed69a079689e516339f62f6fe574de175435f`.
Its APK v2 signature and chunked content digest were verified. Its MacroVideo
certificate SHA-256 matches the store metadata:
`18834fd25e4332c0a6314d577348c85611bb04fcd34efdc05e60561c54a255a4`.

REA archive inventory Evidence:
`ev_2e182d522c6f616a17c8eb55d79319f4e94a8a225b9d442ab3f9d2a67c03d398`.
The Android provider was unavailable because its caller-supplied JADX MCP JAR
was absent. DEX observations below come from Androguard instruction inspection,
not successful REA decompilation. Offsets are method-relative DEX byte offsets.
Complete inventory, provenance and instruction dumps are retained outside the
distributable repository. No vendor application, native library, account or
camera was executed. No firmware or decompiled vendor code is redistributed.

## Restart: UI through cloud relay

In `classes10.dex`, `DeviceConfigSettingHomePageFragment.showRestartDeviceDialog`
creates the `$28` callback at `0x0046`. Its `onClickConfirm` copies the current
`DeviceXParam`, sets `nResetEnable` to **2** at `0x0046–0x0048`, then starts a
device operation at `0x0058`. `DeviceOperationThread.run` requires successful
device login and calls `DeviceParamSetting.setDeviceParam` at `0x0096`.

In `classes9.dex`, the five-argument `DeviceParamSetting.setDeviceParam`
explicitly distinguishes **1 → factory restore** (`DAID_BASIC_RESTORE`,
`0x0120`) and **2 → reboot** (`DAID_BASIC_REBOOT`, `0x013c`) on the new-platform
branch. The legacy serializer writes the same action byte. Its four-argument
overload passes `isSetPowerMode=false` at `0x0068–0x006a`.

Legacy remote requests connect through `Functions.connectToMRServer`. Its
dispatcher-selected endpoints use `getMRPort()`, which returns TCP **8800**.
No local camera IP address is required. Each request uses a separate connection.

| Byte offset | Encoding/value |
| --- | --- |
| 0 | uint32 LE: GET **880**, SET **881** |
| 4 | uint32 LE phone type **1012** |
| 8 | Camera domain, zero-padded 50-byte field |
| 58 | uint32 LE camera port |
| 62 | Device username, zero-padded 32-byte field |
| 94 | Authentication marker `7f6f5f64` |
| 98 | Random 16-character ASCII key |
| 114 | First 12 bytes of encrypted device password |
| 126 | uint32 LE device ID |
| 130 | uint32 LE embedded GET **347**, SET **348** |
| 134 | GET: password ciphertext remainder; SET: 82-byte parameter area |
| 216 | SET: password ciphertext remainder |

The SDK assembles a 412-byte buffer but transmits **256 bytes**. This implementation
rejects encodings that would truncate the encrypted password. Passwords pass
`GlobalDefines.changeDevPwd`: Java UTF-16 length over 28 becomes Base64 of the
middle 16 characters of lowercase UTF-8 MD5 hex (`substring(8,24)`). Other
passwords remain unchanged. Encryption is AES-ECB/PKCS padding under the observed
static key, followed by another padded AES-ECB pass under the random key.
The transformation also precedes device login: `LoginHelper.login` calls
`changeDevPwd` at `0x0880`; `getDeviceParamEX` calls it at `0x0018` and passes
the result to binary MR login at `0x015c`.

GET expects a complete **412-byte** reply, command **447**, result **1001**.
SET expects the same length, command **448**, result **1001**. A matching explicit
refusal is an error. A partial response, connection loss, timeout or wrong reply
after a SET write leaves the result **unknown**; it must not trigger another SET.

Relevant SDK anchors: `DeviceParamSetting.getDeviceParam`, remote request
`0x0830–0x098e`, response `0x0a66–0x0e3e`; remote setter
`a(DeviceInfo,DeviceXParam,boolean,boolean)`, request `0x00a6–0x0562`,
response `0x0672–0x06d6`.

## Capability and current-settings preservation

`GlobalDefines.isSupportRestart` checks **`(value & 0x02) == 0x02`**. The value
comes from the current GET reply byte **15**. A camera advertising only factory
restore support does not pass this check. The mutation always writes exactly
**2**, including when the capability value advertises both operations.

The app copies current settings before requesting reboot. Sending a fresh,
zero-filled parameter model would overwrite settings. The implementation uses
these recovered writable-field mappings:

| SET bytes | GET reply bytes | Field |
| --- | --- | --- |
| 134–139 | 8–13 | PIR, light value/time, photo/light sensitivity |
| 141 | Constant **2** | Reboot action |
| 142–151 | 16–25 | RTSP, smoke, codec, OSD, indicators, PTZ, video, power source |
| 155 | 29 | Speaker volume |
| 157 | 73 | Power timer count, required to be zero |
| 159 | 75 | Log-upload preference |
| 162 | 78 | HDR preference |

The SDK leaves SET byte 140 and bytes 152–154 zero; corresponding speech/focal
read fields are not written. Its false power-mode-change flag sets bytes 156 and
160 to zero. Legacy GET never sets `detection`; the constructor and copy path
retain zero, serialized at byte 164. These choices reproduce the observed app
serializer rather than treating every GET byte as a writable setting.

Nonzero power timer counts are rejected before writing: their dynamic layout
and the app reader's apparent timer-field inconsistencies need further work.
This implementation additionally requires binary device-login protocol **31**.
That is a conservative implementation limit, not a vendor-wide version threshold.
Newer MQTT/key-exchange cameras are excluded. Their recovered reboot action ID
is `0x10202`; knowing that ID does not implement their transport.

Home Assistant adds a configuration-category **Restart** button to candidate
legacy cameras. Each press authenticates, reads current parameters, verifies
capability/layout and sends at most one reboot request. Overlapping HA presses
are rejected. Account unload cancels and joins control tasks. A device-password
or permission refusal does not trigger unrelated cloud-account reauthentication.
Avoid changing camera settings in the app during the read/write operation.
Real-camera acceptance and successful physical reboot remain unverified.

## Cloud-only Wi-Fi changes

The supplied [codebyzen/V380-Python](https://github.com/codebyzen/V380-Python)
repository implements `set_wifi` with **320 → 420**, a direct camera TCP 8800
connection and a login ticket. Its author reports testing the same SSID and
password again on one `V380E12_PTZ`, firmware `V2.6.8.7`; that does not verify
moving a different camera between networks or performing the action through a
cloud relay. See its [implementation](https://github.com/codebyzen/V380-Python/blob/main/v380.py#L512)
and [protocol notes](https://github.com/codebyzen/V380-Python/blob/main/PROTOCOL.md#L105).

Static V380 Pro evidence shows separate remote paths:

- Legacy: `DeviceNetworkSetting.setNetworkConfig` chooses helper
  `b(int,int,int,String,String,String,String,String)` for non-LAN operation
  (`0x0202–0x023c`). It calls `Functions.connectToMRServer(null,0,8000,devid,...)`
  at `0x0042` and sends command **120**, phone type at 4, domain at 8, camera port
  at 58, username at 62, encrypted device-password wrapper at 94, network mode
  at 126, SSID at 130, Wi-Fi password at 194, device ID at 226 and the remaining
  ciphertext at 230. It writes 256 bytes (`0x02a2`), expects a 412-byte reply
  **220 / 1001** (`0x0396–0x03be`), and distinguishes this relay format from the
  old direct-LAN command 120 format in the Python repo's notes.
- New platform: `setNetworkConfig` builds mode **2**, Base64 `ssid` and `pwd`,
  then calls `DeviceConfigSetting.startActionNewPlatform` with `DAID_NET_CONFIG`
  (`0x0036–0x00ae`). It depends on the separate key-exchange/control transport.

Therefore cloud-only Wi-Fi changes are a plausible extension, but the supplied
Python repo and this integration do not currently implement that remote action.
No Wi-Fi credentials were read or changed. The new network must be visible to
the camera; incorrect settings can remove remote access and require local
recovery. Acceptance, credential encoding, firmware compatibility and recovery
must be validated before exposing a remote Wi-Fi action.
