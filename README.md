# Camera Review

Camera Review creates an **Activity Monitor** camera in Home Assistant and provides a native Protect camera picker for live views and recorded events on Echo Show. Open the picker and tap **Live** to watch the four most recently active cameras. To browse a camera’s recordings, say “Alexa, ask Protect Station to show Parking events,” using your camera name.

## Activity Monitor

Expose the **Activity Monitor** camera to Alexa under **Settings → Voice assistants → Expose**. Opening it uses the regular smart-home camera viewer. Home Assistant updates the 2×2 picture inside that stream. You can also watch the same camera directly in Home Assistant.

- Ordinary motion, Protect camera events and detection sensors update recency. Repeated activity keeps a camera in its current tile. A fifth distinct camera replaces the least recently active one. A green border marks recent activity. Empty tiles wait for an event.
- The monitor listens to Home Assistant’s existing UniFi Protect entities for the cameras selected in Camera Review. An Echo session starts when someone opens the monitor. Camera events update the selection even when the display is closed.
- While streaming, FFmpeg decodes up to four substreams and encodes one 1280 × 720 H.264 picture at eight frames per second. The AAC track is silent. The local video source listens on loopback. Access to the combined camera grants a view of all selected cameras.

## How playback works

The skill opens on **Protect**. Tap **Live** for the four-camera grid. The skill opens one signed MP4 URL and keeps the same video player on screen while cameras change. Home Assistant copies the existing H.264 video and AAC audio into a continuously streamed fragmented MP4. Tap **Cameras** to return to the picker or **Retry** to reconnect.

The linked user needs read access to the Activity Monitor entity. A live request starts a remuxer for that viewer and shares the mosaic encoder with other viewers. Disconnecting stops that remuxer. Home Assistant accepts up to four simultaneous continuous MP4 viewers. This live endpoint is unseekable. Recorded events use separate, seekable MP4s.

Tap a camera in the picker to browse its recordings. **Watch live** on a camera's event list opens that individual camera in the native viewer on the configured Echo and ends the skill session. Reopen the picker to resume browsing.

To change a tile while the grid is playing, expose the integration's **[camera name] on monitor** buttons to Alexa. Say “Alexa, turn on Front Door on monitor,” using the button's exposed name. The button refreshes that camera's activity time. A camera already on screen keeps its position. The remaining tiles continue following motion.

- **Events** lists up to six distinct, completed Protect detections for the last day. A motion-only camera can browse its motion recordings using the per-camera configuration below. Selecting one requests a signed MP4 endpoint from the Camera Review integration. On the first request Home Assistant exports the event from the recorder over the local network and uses FFmpeg to create a fast-start H.264/AAC MP4 at up to 1280 × 720. HTTP byte ranges support the Echo player. Conversion time depends on the recording length and the Home Assistant host.
- **Storage and access** are local to Home Assistant. The integration checks the selected entity, the linked user’s read permission and the event camera before exporting. Simultaneous requests for the same event share a conversion. It runs one conversion at a time and keeps at most eight temporary jobs. Successful copies expire after ten minutes. The spike accepts events up to ten minutes long. The skill keeps tokens and media links out of its session attributes.

## Install the Home Assistant integration

Use an existing UniFi Protect integration that can browse event recordings and a Home Assistant installation with FFmpeg and the H.264 encoder. The live feed uses Home Assistant’s Stream integration. Select working Protect camera entities under **Settings → Devices & services**.

1. For a **public repository**, add this repository URL to HACS under **Custom repositories**, choose **Integration**, and download **Camera Review**. Stock HACS requires a public repository. [HACS private repository FAQ](https://www.hacs.xyz/docs/faq/private_repositories/)
2. For a **private release**, download the integration archive from the authenticated GitHub releases page and extract its `camera_review` directory into Home Assistant’s `config/custom_components/`. The result must include `config/custom_components/camera_review/manifest.json`.
3. Restart Home Assistant Core. Under **Settings → Devices & services → Add integration**, choose **Camera Review**. Select the same Protect camera entities you will put in the skill configuration. Each selected entity must map to the Protect device for that camera.

## Deploy the companion Alexa skill

1. Create a private Alexa-hosted custom skill named **Camera Review** with a Node.js runtime and US English. Under **Interfaces**, enable **Alexa Presentation Language** for landscape displays. Save the interfaces. Import `model/en-US.json` in the interaction model JSON editor, save and build. Adjust the camera slot names and synonyms if your camera labels differ.
2. Copy `lambda/config.example.json` to `lambda/config.json`. Enter the HTTPS origin your Show can reach, the camera entity IDs and each camera’s Protect media browser ID. To find the IDs, browse the `media-source://unifiprotect` root with Home Assistant’s `media_source/browse_media` WebSocket command, open the recorder and read the camera entries. Keep the local configuration and generated ZIP private.
3. Run `python scripts/package_skill.py`. It generates `camera-review.zip` and `model/en-US.private.json` with the configured camera names and optional per-camera `synonyms`. In the Alexa developer console, import the private model in the JSON editor and choose **Save** and **Build Skill**. Under **Code → Import Code**, import the ZIP and choose **Deploy**. Alexa-hosted installs the pinned dependency.
4. Configure OAuth **Authorization Code Grant** against the same Home Assistant origin, using `/auth/authorize` and `/auth/token`, credentials in the request body and the scope `intent`. Use the Alexa regional client ID appropriate for your account. For US accounts it is `https://pitangui.amazon.com/` including the trailing slash. The linked token carries that HA user’s permissions. [Home Assistant account linking](https://www.home-assistant.io/integrations/alexa.intent/#account-linking)
5. Enable **Development** testing. Enable the development skill in the Alexa mobile app with the account used on the Echo Show and link Home Assistant. Say **“Alexa, open Protect Station.”**

If Alexa+ stays in chat or reports that the skill is unsupported, use a voice shortcut that launches the picker by skill ID on the chosen Echo Show. Create a Home Assistant script that calls `media_player.play_media` on that Show's Alexa Media Player entity. Set `media_content_type` to `skill` and `media_content_id` to your private Alexa skill ID. Expose the script to Alexa with a distinct name and say “Alexa, activate” followed by that name.

Install the Alexa and Home Assistant components independently. If the integration is absent, the skill can still use a matching private My media file named `camera-review-<event-id>.mp4` or try the original Protect export. When diagnosing playback, compare the same event in the Protect media browser and check the codec and range support of the selected source.

## Configure live handoff

For the individual **Watch live** button, set `liveScript` to the Home Assistant script that opens a single camera and `displayName` to the Echo it targets. The skill passes the selected camera entity ID in `view`. Map each allowed ID to a camera command verified on that Echo. The four-camera grid plays within the skill and needs only the Camera Review integration. A single-camera handoff script for Alexa Media Player follows.

```yaml
alias: Protect open live view
mode: restart
variables:
  views:
    camera.example_front: Show Example Front Camera
sequence:
  - condition: template
    value_template: "{{ view is defined and view is string and view in views }}"
  - delay:
      seconds: 2
  - variables:
      sent_at: "{{ as_timestamp(now()) * 1000 }}"
  - action: media_player.play_media
    target:
      entity_id: media_player.example_show
    data:
      media_content_type: custom
      media_content_id: go home
  - wait_template: >-
      {{ state_attr('media_player.example_show', 'last_called_timestamp') | float(0) >= sent_at | float
         and (state_attr('media_player.example_show', 'last_called_summary') | default('', true) | lower) == 'go home' }}
    timeout: "00:00:12"
    continue_on_timeout: true
  - delay:
      seconds: 3
  - action: media_player.play_media
    target:
      entity_id: media_player.example_show
    data:
      media_content_type: custom
      media_content_id: "{{ views[view] }}"
```

Select live sources and any additional recordings-only cameras using **Reconfigure** on the integration. For a recordings-only camera set `"recordingsOnly": true` in the private skill configuration. For a camera with motion recordings instead of object detections, also set `"eventType": "motion"`.

## Protect Event Gallery widget

Enable **Data Store Packages** and **Data Store** in the development skill's interfaces. Under **Multimodal Responses → Widget → Create Widget**, upload `widget/recent-events.json`, use the contents of the companion manifest.json on the Manifest tab, save the package as ProtectEventGallery, build the model, and install the widget on the target Echo Show. Tap **Check connection** to display the pairing code inside the widget. You can also open the camera picker on the same Echo and tap **Pair widget**. In Home Assistant, open **Camera Review → Configure**, enter the skill client ID and secret from the Alexa console's **Permissions** page, and enter the six-character code from the display.

Home Assistant checks once a minute for the five newest completed motion, detection, and doorbell recordings from the past seven days across the linked user's selected cameras. Each row shows the camera, detection type, and local time. In Camera Review’s options, enable thumbnail sharing to add a still from each recording. Anyone holding an image link can retrieve that one JPEG for up to 15 minutes. Disabling sharing invalidates the links immediately.

Select the Home Assistant script that launches the picker by skill ID on the paired display. Tapping a row passes that exact recording to the picker for full-screen playback. A selection expires after 30 seconds or its first use. Opening the picker normally still shows your camera list. Home Assistant stores device pairing and Amazon credentials locally.

## Development

From a clean checkout, run `npm ci --prefix lambda` and `node --test test/spike.test.js` with a current Node.js version. Tests use synthetic media and example configuration. The deployable ZIP requires an explicit local configuration. The repo contains no credentials, household configuration or camera recordings.
