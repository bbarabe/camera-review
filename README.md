# Camera Review

Camera Review creates an **Activity Monitor** camera in Home Assistant and provides a companion Alexa skill for recorded events. Say **“Alexa, show Activity Monitor”** to watch the four most recently active cameras. To browse a camera’s recordings, say “Alexa, ask Camera Review to show Parking events,” using your camera name.

## Activity Monitor

Expose the **Activity Monitor** camera to Alexa under **Settings → Voice assistants → Expose**. Opening it uses the regular smart-home camera viewer. Home Assistant updates the 2×2 picture inside that stream. You can also watch the same camera directly in Home Assistant.

- Ordinary motion, Protect camera events and detection sensors update recency. Repeated activity keeps a camera in its current tile. A fifth distinct camera replaces the least recently active one. A green border marks recent activity. Empty tiles wait for an event.
- The monitor listens to Home Assistant’s existing UniFi Protect entities for the cameras selected in Camera Review. An Echo session starts when someone opens the monitor. Camera events update the selection even when the display is closed.
- While streaming, FFmpeg decodes up to four substreams and encodes one 1280 × 720 H.264 picture at eight frames per second. The AAC track is silent. The local video source listens on loopback. Access to the combined camera grants a view of all selected cameras.

## How playback works

With five or more cameras, tap **Cameras** to open a three-column picker. Select **Live** or **Events**, then tap a camera. You can also say “choose a camera.”

- The skill’s single-camera **Watch live** control requires the optional VideoApp interface. Some Echo Show requests omit this interface. Activity Monitor uses Alexa’s smart-home camera integration independently. [VideoApp reference](https://developer.amazon.com/en-US/docs/alexa/custom-skills/videoapp-interface-reference.html)
- **Events** lists up to six distinct, completed Protect object detections for the last day. Selecting one requests a signed MP4 endpoint from the Camera Review integration. On the first request Home Assistant exports the event from the recorder over the local network and uses FFmpeg to create a fast-start H.264/AAC MP4 at up to 1280 × 720. HTTP byte ranges support the Echo player. Conversion time depends on the recording length and the Home Assistant host.
- **Storage and access** are local to Home Assistant. The integration checks the selected entity, the linked user’s read permission and the event camera before exporting. Simultaneous requests for the same event share a conversion. It runs one conversion at a time and keeps at most eight temporary jobs. Successful copies expire after ten minutes. The spike accepts events up to ten minutes long. The skill keeps tokens and media links out of its session attributes.

## Install the Home Assistant integration

Use an existing UniFi Protect integration that can browse event recordings and a Home Assistant installation with FFmpeg and the H.264 encoder. The live feed uses Home Assistant’s Stream integration. Select working Protect camera entities under **Settings → Devices & services**.

1. For a **public repository**, add this repository URL to HACS under **Custom repositories**, choose **Integration**, and download **Camera Review**. Stock HACS requires a public repository. [HACS private repository FAQ](https://www.hacs.xyz/docs/faq/private_repositories/)
2. For a **private release**, download the integration archive from the authenticated GitHub releases page and extract its `camera_review` directory into Home Assistant’s `config/custom_components/`. The result must include `config/custom_components/camera_review/manifest.json`.
3. Restart Home Assistant Core. Under **Settings → Devices & services → Add integration**, choose **Camera Review**. Select the same Protect camera entities you will put in the skill configuration. Each selected entity must map to the Protect device for that camera.

## Deploy the companion Alexa skill

1. Create a private Alexa-hosted custom skill named **Camera Review** with a Node.js runtime and US English. Under **Interfaces**, enable **Video App** and **Alexa Presentation Language** for landscape displays. Save the interfaces. Import `model/en-US.json` in the interaction model JSON editor, save and build. Adjust the camera slot names and synonyms if your camera labels differ.
2. Copy `lambda/config.example.json` to `lambda/config.json`. Enter the HTTPS origin your Show can reach, the camera entity IDs and each camera’s Protect media browser ID. To find the IDs, browse the `media-source://unifiprotect` root with Home Assistant’s `media_source/browse_media` WebSocket command, open the recorder and read the camera entries. Keep the local configuration and generated ZIP private.
3. Run `python scripts/package_skill.py`. It generates `camera-review.zip` and `model/en-US.private.json` with the configured camera names and optional per-camera `synonyms`. In the Alexa developer console, import the private model in the JSON editor and choose **Save** and **Build Skill**. Under **Code → Import Code**, import the ZIP and choose **Deploy**. Alexa-hosted installs the pinned dependency.
4. Configure OAuth **Authorization Code Grant** against the same Home Assistant origin, using `/auth/authorize` and `/auth/token`, credentials in the request body and the scope `intent`. Use the Alexa regional client ID appropriate for your account. For US accounts it is `https://pitangui.amazon.com/` including the trailing slash. The linked token carries that HA user’s permissions. [Home Assistant account linking](https://www.home-assistant.io/integrations/alexa.intent/#account-linking)
5. Enable **Development** testing. Enable the development skill in the Alexa mobile app with the account used on the Echo Show and link Home Assistant. Say **“Alexa, open Camera Review.”**

Install the Alexa and Home Assistant components independently. If the integration is absent, the skill can still use a matching private My media file named `camera-review-<event-id>.mp4` or try the original Protect export. When diagnosing playback, compare the same event in the Protect media browser and check the codec and range support of the selected source.

## Development

From a clean checkout, run `npm ci --prefix lambda` and `node --test test/spike.test.js` with a current Node.js version. Tests use synthetic media and example configuration. The deployable ZIP requires an explicit local configuration. The repo contains no credentials, household configuration or camera recordings.
