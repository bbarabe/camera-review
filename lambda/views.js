// Native Alexa Presentation Language documents for the Echo Show.
const apl = "Alexa.Presentation.APL";
const text = (value, size, extra = {}) => ({
  type: "Text", text: value, fontSize: size, color: "#f4f7fb", ...extra
});
const send = (...args) => ({ type: "SendEvent", arguments: args });
const control = command => ({ type: "ControlMedia", componentId: "recording", command });

function button(label, action, selected = false, height = "10vh") {
  return {
    type: "TouchWrapper", width: 0, grow: 1, height, spacing: 6,
    onPress: action, accessibilityLabel: label,
    item: {
      type: "Frame", backgroundColor: selected ? "#245873" : "#23303b",
      width: "100%", height: "100%", borderRadius: 9,
      item: text(label, "4.4vh", { width: "100%", height: "100%", maxLines: 1,
        textAlign: "center", textAlignVertical: "center" })
    }
  };
}

function render(token, body, data = {}) {
  return {
    type: apl + ".RenderDocument", token,
    document: {
      type: "APL", version: "1.7", background: "#101820",
      mainTemplate: { parameters: ["payload"], item: { ...body, width: "100%", height: "100%" } }
    },
    datasources: { review: { type: "object", properties: data } }
  };
}

function cameraPicker(cameras, selected, live) {
  const rows = [];
  for (let start = 0; start < cameras.length; start += 3) {
    rows.push({ type: "Container", direction: "row", width: "100%", spacing: 8,
      items: cameras.slice(start, start + 3).map((c, i) =>
        button(c.name, send(live ? "live" : "camera", start + i), start + i === selected, "17vh")) });
  }
  return render("cameras-" + (live ? "live" : "events"), {
    type: "Container", padding: "3vh", items: [
      text("Choose a camera", "6vh"),
      { type: "Container", direction: "row", width: "100%", paddingBottom: 12, items: [
        button("Live", send("pick-live", selected), live),
        button("Events", send("pick-events", selected), !live) ] },
      { type: "ScrollView", width: "100%", height: 0, grow: 1,
        item: { type: "Container", width: "100%", items: rows } }
    ]
  });
}

function cameraButtons(cameras, selected, live) {
  if (cameras.length > 4) {
    return [button("Cameras", send(live ? "pick-live" : "pick-events", selected))];
  }
  return cameras.map((c, i) => button(c.name, send(live ? "live" : "camera", i), i === selected));
}

function eventList(cameras, selected, events) {
  const camera = cameras[selected];
  const rows = events.map((event, index) => {
    const parts = event.title.split(/\s+Object Detection\s*[-–]?\s*/i);
    return {
      number: index + 1, id: event.id, image: event.image,
      description: parts[1] || "Recording", time: parts[0]
    };
  });
  const eventRow = {
    type: "TouchWrapper", width: "100%", height: "19vh", spacing: 7,
    accessibilityLabel: "${data.number}. ${data.description}, ${data.time}",
    onPress: send("play", selected, "${data.id}"),
    item: { type: "Frame", width: "100%", height: "100%", backgroundColor: "#1b2832", borderRadius: 9, item: {
      type: "Container", direction: "row", alignItems: "center", width: "100%", height: "100%",
      items: [
        text("${data.number}", "4vh", { width: "5vw", textAlign: "center" }),
        { type: "Image", when: "${data.image != ''}", source: "${data.image}", width: "20vw", height: "100%", scale: "best-fill" },
        { type: "Container", grow: 1, shrink: 1, paddingLeft: 15, items: [
          text("${data.description}", "5.2vh", { maxLines: 1 }),
          text("${data.time}", "3.8vh", { color: "#b8c9d3", maxLines: 1 })
        ] }
      ]
    } }
  };
  return render("events-" + selected, {
    type: "Container", padding: "2.5vh", items: [
      { type: "Container", direction: "row", width: "100%", alignItems: "center", items: [
        text(camera.name + " events", "6vh", { width: "70%", maxLines: 1 }),
        button("Watch live", send("live", selected)) ] },
      { type: "Container", direction: "row", width: "100%", paddingTop: 8, paddingBottom: 8,
        items: cameraButtons(cameras, selected, false) },
      rows.length ? { type: "Sequence", width: "100%", height: 0, grow: 1, data: "${payload.review.properties.events}", items: [eventRow] }
        : text("No completed detections in the last 24 hours.", "4.5vh")
    ]
  }, { events: rows });
}

function player(camera, selected, title, url, liveCameras) {
  const live = Boolean(liveCameras);
  return render((live ? "live-" : "player-") + selected, {
    type: "Container", padding: "1.5vh", items: [
      text("${payload.review.properties.title}", "4vh", { maxLines: 1 }),
      { type: "Video", when: "${!environment.disallowVideo}", id: "recording", height: "70vh", width: "100%", autoplay: true,
        source: "${payload.review.properties.clip}", audioTrack: "foreground", scale: "best-fit",
        onPlay: { type: "SetValue", componentId: "status", property: "text", value: "" },
        onEnd: live ? { type: "SetValue", componentId: "status", property: "text",
          value: "Live feed ended. Tap a camera to reconnect." } : send("camera", selected),
        onTrackFail: { type: "SetValue", componentId: "status", property: "text",
          value: "Playback failed (code ${event.errorCode}). Choose Events to try another clip." } },
      text(live ? "${environment.disallowVideo ? 'Video is unavailable on this display.' : 'Connecting to live camera…'}"
        : "${environment.disallowVideo ? 'Video is unavailable on this display.' : 'Loading recording…'}", "3.7vh",
        { id: "status", height: "7vh", width: "100%", maxLines: 1 }),
      { type: "Container", direction: "row", width: "100%", items: live
        ? [...cameraButtons(liveCameras, selected, true),
          button("Events", send("camera", selected))]
        : [button("Events", send("camera", selected)), button("Live", send("live", selected)),
          button("Pause", control("pause")), button("Play", control("play"))] }
    ]
  }, { title: camera.name + "  ·  " + title, clip: url });
}

module.exports = { apl, control, cameraPicker, eventList, player };
