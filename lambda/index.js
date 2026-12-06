const { cameras, liveScript, displayName } = require("./settings");
const { createHash } = require("node:crypto");
const { withHomeAssistant, recentEvents, playbackUrl, belongsToRecorder, liveMonitorUrl, widgetClip } = require("./protect");
const { apl, control, cameraPicker, eventList, player, liveMonitor, widgetConnection } = require("./views");

function say(message, end = true) {
  return { version: "1.0", response: { shouldEndSession: end, outputSpeech: { type: "PlainText", text: message } } };
}
function visual(directive, attrs) {
  return { version: "1.0", sessionAttributes: attrs, response: { directives: [directive] } };
}
function validCamera(index) {
  return Number.isInteger(index) && index >= 0 && index < cameras.length;
}

async function widgetSelection(call, deviceId, selection = {}) {
  const result = await call("call_service", { domain: "camera_review", service: "widget_playback",
    return_response: true, service_data: { device_id: deviceId, ...selection } });
  return result?.response || {};
}

function buildHandler(connect = withHomeAssistant) {
  return async function handler(envelope) {
    const req = envelope.request;
    const system = envelope.context?.System;
    const attrs = envelope.session?.attributes || {};
    const intent = req.intent?.name;
    const token = system?.user?.accessToken || envelope.session?.user?.accessToken;
    const action = req.type === apl + ".UserEvent" ? req.arguments?.[0] : null;
    if (action === "widget-connect" || action === "widget-connect-inline") {
      let result;
      let message;
      let status = "link_required";
      if (!token) {
        message = "Link Camera Review to Home Assistant in the Alexa app, then tap again.";
      } else {
        try {
          const reply = await connect(token, call => call("call_service", { domain: "camera_review", service: "connect_widget",
            return_response: true, service_data: { device_id: system.device.deviceId, endpoint: system.apiEndpoint } }));
          result = reply.response;
          if (!result?.connected && !/^[0-9A-F]{6}$/.test(result?.code || "")) throw new Error("Pairing unavailable");
          status = result.connected ? "already_connected" : "code_ready";
          message = result.connected ? "Connected. Waiting for events…" : "Home Assistant pairing code: " + result.code;
        } catch {
          result = undefined;
          status = "service_failed";
          message = "Home Assistant could not issue a code. Tap to retry.";
        }
      }
      const inline = action === "widget-connect-inline" && typeof req.presentationUri === "string";
      console.info("Widget pairing", inline ? "inline" : "screen", status);
      if (inline) {
        return { version: "1.0", response: { shouldEndSession: true, directives: [{
          type: apl + ".ExecuteCommands", presentationUri: req.presentationUri,
          commands: [{ type: "SetValue", componentId: "pairingStatus", property: "text", value: message }]
        }] } };
      }
      return result ? visual(widgetConnection(result), {}) : say(message);
    }
    if (req.type.startsWith("Alexa.DataStore.") || req.type === "System.ExceptionEncountered") {
      // These notifications can carry device IDs, event metadata, or signed media URLs.
      // Log only the event category, package version, and error classification.
      const version = req.payload?.packageVersion;
      const error = req.error?.type || req.payload?.error?.type;
      console.info("Widget notification", req.type,
        /^\d+\.\d+\.\d+$/.test(version) ? version : "-",
        /^[A-Z_]{1,64}$/.test(error) ? error : "-",
        (req.error?.message || "").match(/\b(?:INLINE|STANDARD|shouldEndSession|sessionAttributes|outputSpeech|presentationUri|RenderDocument|ExecuteCommands|VideoApp|Launch|not supported|not allowed|invalid directive|out.of.session)\b/gi)?.join(" ") || "-");
      return { version: "1.0", response: {} };
    }
    if (req.type === "SessionEndedRequest" || ["AMAZON.CancelIntent", "AMAZON.StopIntent"].includes(intent)) {
      return { version: "1.0", response: { shouldEndSession: true } };
    }
    if (action === "widget-play") {
      const [, key, id] = req.arguments;
      const n = cameras.findIndex(c => createHash("sha256").update(c.entity).digest("hex").slice(0, 16) === key);
      const supportsVideo = Boolean(system?.device?.supportedInterfaces?.VideoApp);
      console.info("Widget playback", n >= 0 ? "known_camera" : "unknown_camera", token ? "linked" : "unlinked",
        req.presentationUri ? "widget_uri" : "no_uri", envelope.session ? "session" : "no_session");
      if (!token || n < 0) return say("This recording is unavailable. Open the camera picker to see newer events.");
      try {
        if (typeof id !== "string" || !/^[A-Za-z0-9-]{1,80}$/.test(id)) throw new Error("Invalid event");
        const deviceId = system?.device?.deviceId;
        if (req.presentationUri && deviceId) {
          const selection = await connect(token, call => widgetSelection(call, deviceId,
            { camera_entity: cameras[n].entity, event_id: id })).catch(() => ({}));
          if (selection.queued) {
            console.info("Widget playback queued for picker");
            return { version: "1.0", response: { shouldEndSession: true } };
          }
        }
        const url = await connect(token, call => widgetClip(call, cameras[n], id));
        const directive = supportsVideo ? { type: "VideoApp.Launch", videoItem: {source: url,
          metadata: {title: cameras[n].name + " recording"} } } : player(cameras[n], n, "Recording", url);
        console.info("Widget playback resolved", directive.type);
        return { version: "1.0", response: { directives: [directive] } };
      } catch {
        console.info("Widget playback unavailable");
        return say("This recording is unavailable. Open the camera picker to see newer events.");
      }
    }
    if (!system?.device?.supportedInterfaces?.[apl]) return say("Open the camera picker on your Echo Show.");
    if (!token) {
      const result = say("Link Camera Review to Home Assistant in the Alexa app, then open it again.");
      result.response.card = { type: "LinkAccount" };
      return result;
    }
    if (intent === "AMAZON.HelpIntent") {
      return say("Live opens the four-camera monitor. Choose a camera for recordings or tap Watch live for that camera.", false);
    }
    let selected = validCamera(attrs.camera) ? attrs.camera : 0;
    let playId;
    let position;
    let live = intent === "LiveMonitorIntent" ? "monitor" : intent === "LiveCameraIntent" ? "camera" : null;
    if (intent === "ChooseCameraIntent") {
      return visual(cameraPicker(cameras, selected), attrs);
    }
    if (req.type === apl + ".UserEvent") {
      const [action, index, id] = req.arguments || [];
      if (!validCamera(index)) return say("Reopen the camera picker to refresh your cameras.");
      selected = index;
      if (action === "pick-events") {
        return visual(cameraPicker(cameras, selected), { camera: selected });
      }
      if (action === "play") playId = id;
      else if (action === "monitor" || action === "pick-live") live = "monitor";
      else if (action === "monitor-next") {
        // An older document can finish its last playlist during a deployment.
        const token = req.token ?? envelope.context?.[apl]?.token;
        if (typeof id !== "string" || token !== "monitor-" + id.replace("/", "-")) {
          return { version: "1.0", response: {} };
        }
        live = "monitor";
      }
      else if (action === "live") live = "camera";
      else if (action !== "camera") return say("Select a camera or a recording.", false);
    } else if (req.type === "IntentRequest") {
      switch (intent) {
        case "LiveMonitorIntent": break;
        case "CameraEventsIntent":
        case "LiveCameraIntent": {
          const slot = req.intent.slots?.camera;
          if (live && !slot?.value) break;
          const name = slot?.resolutions?.resolutionsPerAuthority?.[0]?.values?.[0]?.value?.name || slot?.value;
          selected = cameras.findIndex(c => c.name.toLowerCase() === String(name).toLowerCase());
          if (selected < 0) return visual(cameraPicker(cameras, 0), { camera: 0 });
          break;
        }
        case "LatestEventIntent": position = 1; break;
        case "PlayEventIntent":
          position = Number(req.intent.slots?.number?.value);
          if (!Number.isInteger(position) || position < 1 || position > 6) return say("Choose an event number from one through six.", false);
          break;
        case "AMAZON.PauseIntent":
        case "AMAZON.ResumeIntent": {
          const token = envelope.context?.[apl]?.token;
          if (token !== "player-" + selected) return say("Choose a recording first.", false);
          return visual({ type: apl + ".ExecuteCommands", token,
            commands: [control(intent === "AMAZON.PauseIntent" ? "pause" : "play")] }, attrs);
        }
        case "ListEventsIntent": break;
        default: return say("Say choose a camera, or select a recording on the screen.", false);
      }
    } else if (req.type === "LaunchRequest") {
      if (system.device.deviceId) {
        try {
          const recording = await connect(token, async call => {
            const pending = await widgetSelection(call, system.device.deviceId);
            const index = cameras.findIndex(c => c.entity === pending.entity_id);
            if (index < 0 || !pending.event_id) return null;
            const url = await widgetClip(call, cameras[index], pending.event_id);
            return visual(player(cameras[index], index, "Recording", url), { camera: index });
          });
          if (recording) {
            console.info("Widget playback opened in picker");
            return recording;
          }
        } catch { /* An ordinary launch still opens the camera picker. */ }
      }
      return visual(cameraPicker(cameras, selected), { camera: selected });
    } else {
      return { version: "1.0", response: {} };
    }

    const camera = cameras[selected];
    if (live === "camera" && camera.recordingsOnly) {
      return say(camera.name + " supports recordings only. Say show events.", false);
    }
    const wantsVideo = position !== undefined || playId !== undefined;
    try {
      return await connect(token, async call => {
        if (live === "monitor") {
          const url = await liveMonitorUrl(call);
          return visual(liveMonitor(selected, url), { camera: selected });
        }
        if (live === "camera") {
          if (!liveScript || !/^script\.[a-z0-9_]+$/.test(liveScript)) throw new Error("Missing display script");
          await call("call_service", { domain: "script", service: "turn_on",
            target: { entity_id: liveScript },
            service_data: { variables: { view: camera.entity } } });
          return say("Opening " + camera.name + ".");
        }
        let events = attrs.camera === selected ? attrs.events : undefined;
        if (!wantsVideo || intent === "LatestEventIntent" || !Array.isArray(events)) {
          events = await recentEvents(call, camera, !wantsVideo);
        }
        const state = { camera: selected, events: events.map(({ id, title }) => ({ id, title })) };
        if (!wantsVideo) return visual(eventList(cameras, selected, events, displayName), state);

        // Select the exact event shown, even if a newer detection arrived after render.
        const event = position === undefined ? events.find(e => e.id === playId) : events[position - 1];
        if (!event || !belongsToRecorder(camera, event.id)) return say("That recording is unavailable. Say show events to refresh.", false);
        const url = await playbackUrl(call, camera, event.id);
        return visual(player(camera, selected, event.title, url), state);
      });
    } catch (error) {
      if (error.message === "Account link expired") {
        const result = say("Please relink Home Assistant in the Alexa app.");
        result.response.card = { type: "LinkAccount" };
        return result;
      }
      if (live) return say("The live feed is unavailable. Say show events or choose another camera.", false);
      return say(wantsVideo ? "Protect could not open that recording. Say show events to choose another."
        : "I couldn't load the recordings from Home Assistant. Reopen the camera picker to try again.", false);
    }
  };
}

exports.buildHandler = buildHandler;
exports.handler = buildHandler();
