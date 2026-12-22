# Apple Home and HomeKit Secure Video — V380 Cloud

Home Assistant **2026.12 or newer** introduced native HomeKit Secure Video
recording support. V380 Cloud already exposes a camera entity backed by the
authenticated cloud HLS stream. No change to its relay, source renewal or HLS
pipeline is required just to make Home Assistant offer a HomeKit camera.

> HomeKit Secure Video is an Apple/Home Assistant feature, not V380 cloud
> storage. Video stored in Apple's iCloud+ is separate from the vendor's
> existing recordings in the Home Assistant Media browser.

## Requirements

- Home Assistant **2026.12+** and a working V380 camera entity.
- A supported Apple TV or HomePod home hub, an eligible iCloud+ storage plan,
  and Apple Home configured for that home.
- A **genuine** motion entity in Home Assistant that goes on/off as motion occurs.
  This V380 integration does **not** presently obtain motion events from the
  V380 cloud and must not invent positive/negative motion states.
- Accessible Home Assistant network ports to the home hub. HKSV uses a
  **random TCP port per recording** and FFmpeg; host network mode is the
  recommended Docker installation mode for the HomeKit Bridge.

## Set up the camera in the UI

1. Confirm the V380 camera plays correctly in Home Assistant.
2. Go to **Settings → Devices & services → Add integration → HomeKit Bridge**.
3. Set up a **Camera** in **accessory** mode and choose **one** V380 camera
   entity. Each camera should have its own HomeKit accessory.
4. In the camera HomeKit accessory options, link the already-working motion
   entity (see below). Where possible use H.264 recording and native H.264
   stream copy. A source must have keyframes at most **four seconds** apart
   for native recording; otherwise transcoding may be needed.
5. Pair the new camera accessory using its HomeKit QR code in Apple's **Home** app.
6. In **Settings → Devices & services**, **Configure** the HomeKit entry for
   this camera and set **Camera mode → HomeKit Secure Video (H.264 recording)**.
7. In the Apple Home camera settings, turn on **Stream & Allow Recording**
   and select the desired recording behavior.

**Do not configure the same HomeKit instance in both the UI and YAML.**

## Camera microphone audio

V380 Cloud now includes a microphone audio path for supported legacy audio
frames (IMA-ADPCM and A-law converted to AAC). This still requires validation
on your actual camera firmware. **HomeKit Bridge defaults to audio disabled**:
set `support_audio: true` in your camera entity's HomeKit configuration,
or use its HomeKit Bridge audio option if available. Apple's live viewer
must also be unmuted. This is **one-way listening**, not talkback.

## Linking motion — required for recordings

In Home Assistant, identify a real motion sensor, e.g.
`binary_sensor.front_door_motion`, and make sure its state changes when
movement occurs. This can be a camera-provided motion entity, a dedicated PIR
sensor, or another independently validated detector.

When the motion sensor belongs to the **same Home Assistant device** as the
camera, HomeKit can link it automatically. Otherwise use the HomeKit camera's
**linked_motion_sensor** option. For a YAML-configured HomeKit accessory:

```yaml
homekit:
  - name: V380 Camera
    port: 21068
    mode: accessory
    filter:
      include_entities:
        - camera.v380_front_door
    entity_config:
      camera.v380_front_door:
        linked_motion_sensor: binary_sensor.front_door_motion
        video_codec: copy  # Only for H.264 with <= 4-second keyframes
```

Replace both entity IDs with real entities in your Home Assistant installation.
A motion sensor for another area may trigger incorrect cloud recordings.
Do not configure `video_codec: copy` for H.265/HEVC cameras; prefer
the camera's appropriate transcoding configuration.

**A camera entity does not mean motion detection is automatically available.**
No V380 vendor alarm or motion API has been validated in this repository yet.
HKSV will not start triggered recordings until motion events are supplied.

## PTZ / camera movement

V380 Pro has **native** pan/tilt support on compatible models. The optional
legacy V380 Cloud integration now exposes **Move up/down/left/right** button
entities, which each send a short PTZ pulse and then stop over a separate cloud
connection. The commands have been confirmed working on one user's camera, but are not
available for newer key-exchange cameras. Zoom/presets are not implemented.

The camera's native **motion sensor** also exists, but this integration has
not yet recovered the authenticated vendor motion-event feed. An alarm
configuration value is not proof of an active detection event, so the integration
must not synthesize motion. HomeKit Secure Video still needs a real motion
entity until this is implemented.

The Apple Home camera viewer does not offer a generic native PTZ interface.
If this particular camera separately supports local ONVIF PTZ, configure it
through Home Assistant's ONVIF integration, test the `onvif.ptz` action,
then create per-direction Home Assistant scripts and expose those scripts to
Apple Home as HomeKit switches. This is separate from V380 Cloud's cloud-only
operation and depends on **your camera's** local protocol support. It is not
a claim that this integration can move the camera today.

## Troubleshooting

- **Home app shows live video, no recording:** Check HA version, camera
  accessory mode, the linked sensor's actual on/off behavior, iCloud+ and
  home hub status, and recording mode in Apple Home.
- **Video startup slow:** Each HKSV recording makes a new stream connection
  and starts FFmpeg. V380 relay limits may affect concurrent connections;
  test with your camera. There is no prebuffer in HA HomeKit Bridge, so the
  first seconds of motion may be missing.
- **H.265 feed:** Native HKSV H.264 copy does not apply; transcode or choose a
  device-generated H.264 stream if available.
- **No PTZ movement:** Confirm your device is on the legacy cloud transport.
  PTZ actions are limited-duration requests and have not yet been validated
  with your specific firmware. ONVIF is optional and model-dependent.

Primary references:
- [Home Assistant HomeKit Bridge documentation](https://www.home-assistant.io/integrations/homekit/)
- [Home Assistant 2026.12 release](https://www.home-assistant.io/blog/2026/12/02/release-202612/)
- [Home Assistant ONVIF PTZ action](https://www.home-assistant.io/actions/onvif.ptz/)
