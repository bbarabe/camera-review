const { test } = require("node:test");
const assert = require("node:assert/strict");
const { buildHandler } = require("../lambda/index");
const { recentEvents, mediaUrl, playbackUrl } = require("../lambda/protect");
const { origin, cameras } = require("../lambda/settings");
const { apl, cameraPicker } = require("../lambda/views");

const prefix = cameras[0].source.split(":browse:")[0] + ":event:";
const id = prefix + "example-clip";
const example = { media_content_id: id, title: "12/05/26 09:00:00 18s Object Detection - Animal",
  can_play: true, media_content_type: "video/mp4" };
function fakeCall(type, args) {
  if (type === "media_source/browse_media") {
    assert.equal(args.media_content_id, cameras[0].source + ":smart:recent:1");
    return { children: [example, example] };
  }
  assert.equal(type, "media_source/resolve_media");
  const thumb = args.media_content_id.includes(":eventthumb:");
  return { url: "/api/unifiprotect/" + (thumb ? "thumbnail/" : "video/") + "fixture/clip?authSig=sample",
    mime_type: thumb ? "image/jpeg" : "video/mp4" };
}
const handler = buildHandler(async (token, work) => {
  assert.equal(token, "fixture-token");
  return work(fakeCall);
});
function request(type, params = {}, attrs = {}) {
  return { request: { type, ...params }, session: { attributes: attrs },
    context: { System: { user: { accessToken: "fixture-token" }, device: { supportedInterfaces: { [apl]: {}, VideoApp: {} } } } } };
}

test("an old widget row plays its exact event and stays scoped to its camera", async () => {
  const camera = cameras[0];
  const key = require("node:crypto").createHash("sha256").update(camera.entity).digest("hex").slice(0, 16);
  let calls = 0;
  const run = buildHandler(async (_, work) => work(async (type, args) => {
    calls++;
    assert.equal(type, "media_source/resolve_media");
    assert.equal(args.media_content_id, "media-source://camera_review/" + camera.entity + "/older-event");
    return { url: "/api/camera_review/" + camera.entity + "/older-event.mp4?authSig=fixture", mime_type: "video/mp4" };
  }));
  const tap = (cameraKey, id) => request(apl + ".UserEvent", { arguments: ["widget-play", cameraKey, id] });
  const result = await run(tap(key, "older-event"));
  assert.equal(result.response.directives[0].type, "VideoApp.Launch");
  assert.match(result.response.directives[0].videoItem.source, /older-event\.mp4/);
  assert.equal(result.response.shouldEndSession, undefined);
  assert.equal(result.sessionAttributes, undefined);
  assert.match((await run(tap(key, "../bad"))).response.outputSpeech.text, /unavailable/);
  assert.match((await run(tap("wrong", "older-event"))).response.outputSpeech.text, /unavailable/);
  assert.equal(calls, 1);
});

test("a widget tap hands the exact event to the next picker launch on that display", async () => {
  const camera = cameras[0];
  const key = require("node:crypto").createHash("sha256").update(camera.entity).digest("hex").slice(0, 16);
  let pending;
  const handler = buildHandler(async (_, work) => work(async (type, args) => {
    if (type === "media_source/resolve_media") {
      assert.equal(args.media_content_id, "media-source://camera_review/" + camera.entity + "/selected-event");
      return { url: "/api/camera_review/" + camera.entity + "/selected-event.mp4?authSig=fixture", mime_type: "video/mp4" };
    }
    assert.equal(args.service, "widget_playback");
    assert.equal(args.service_data.device_id, "amzn1.ask.device.fixture");
    if (args.service_data.event_id) {
      pending = { entity_id: args.service_data.camera_entity, event_id: args.service_data.event_id };
      return { response: { queued: true } };
    }
    const response = pending || {};
    pending = undefined;
    return { response };
  }));
  const tap = request(apl + ".UserEvent", { presentationUri: "widget://fixture",
    arguments: ["widget-play", key, "selected-event"] });
  tap.context.System.device.deviceId = "amzn1.ask.device.fixture";
  assert.deepEqual((await handler(tap)).response, { shouldEndSession: true });
  const launch = request("LaunchRequest");
  launch.context.System.device.deviceId = tap.context.System.device.deviceId;
  assert.match(JSON.stringify(await handler(launch)), /selected-event\.mp4/);
  assert.doesNotMatch(JSON.stringify(await handler(launch)), /selected-event\.mp4/);
});

test("a widget connection returns the code on the requesting display", async () => {
  const run = buildHandler(async (_, work) => work(async (type, args) => {
    assert.equal(type, "call_service");
    assert.equal(args.service, "connect_widget");
    assert.equal(args.service_data.device_id, "amzn1.ask.device.fixture");
    return { response: { code: "D1E68B", connected: false } };
  }));
  const envelope = request(apl + ".UserEvent", { arguments: ["widget-connect"] });
  envelope.context.System.device.deviceId = "amzn1.ask.device.fixture";
  envelope.context.System.apiEndpoint = "https://api.amazonalexa.com";
  assert.match(JSON.stringify((await run(envelope)).response.directives[0]), /D1E68B/);
});

test("the Connect button displays its pairing result inside the installed widget", async () => {
  const doc = require("../widget/recent-events.json").document;
  const button = doc.mainTemplate.item.items.find(item => item.accessibilityLabel === "Check connection");
  const [feedback, send] = button.onPress;
  assert.equal(button.item.item.id, feedback.componentId);
  assert.equal(send.flags.interactionMode, "INLINE");
  const tap = request(apl + ".UserEvent", { arguments: send.arguments, presentationUri: "widget://fixture" });
  delete tap.context.System.device.supportedInterfaces[apl];
  const run = buildHandler(async () => ({ response: { code: "1A2B3C" } }));
  const response = (await run(tap)).response;
  assert.equal(response.shouldEndSession, true);
  assert.equal(response.outputSpeech, undefined);
  const [directive] = response.directives;
  assert.equal(directive.type, apl + ".ExecuteCommands");
  assert.equal(directive.presentationUri, tap.request.presentationUri);
  assert.equal(directive.commands[0].componentId, feedback.componentId);
  assert.match(directive.commands[0].value, /1A2B3C/);
  delete tap.context.System.user.accessToken;
  assert.match((await run(tap)).response.directives[0].commands[0].value, /Link Camera Review/);
  tap.session.user = { accessToken: "fixture-token" };
  const down = buildHandler(async () => { throw new Error("offline"); });
  assert.match((await down(tap)).response.directives[0].commands[0].value, /retry/);
  assert.match(JSON.stringify(cameraPicker(cameras, 0)), /"widget-connect"/);
});

test("native camera list, duplicate detection, touch selection and pause", async () => {
  const list = await handler(request("IntentRequest", { intent: { name: "ListEventsIntent" } }));
  const menu = list.response.directives[0];
  assert.equal(menu.type, apl + ".RenderDocument");
  assert.equal(menu.datasources.review.properties.events.length, 1);
  assert.equal(menu.datasources.review.properties.events[0].description, "Animal");
  assert.ok(!JSON.stringify(list.sessionAttributes).includes("authSig"));
  const play = await handler(request(apl + ".UserEvent", { arguments: ["play", 0, id] }, list.sessionAttributes));
  assert.equal(play.response.directives[0].datasources.review.properties.clip,
    origin + "/api/unifiprotect/video/fixture/clip?authSig=sample");
  const pause = request("IntentRequest", { intent: { name: "AMAZON.PauseIntent" } }, play.sessionAttributes);
  pause.context[apl] = { token: "player-0" };
  assert.equal((await handler(pause)).response.directives[0].commands[0].command, "pause");
});

test("play by number and voice selection by resolved camera name", async () => {
  const req = request("IntentRequest", { intent: { name: "CameraEventsIntent",
    slots: { camera: { value: "gate view", resolutions: { resolutionsPerAuthority: [
      { values: [{ value: { name: "Gate" } }] }
    ] } } } } });
  const list = await handler(req);
  const play = await handler(request("IntentRequest", { intent: { name: "PlayEventIntent",
    slots: { number: { value: "1" } } } }, list.sessionAttributes));
  assert.equal(play.response.directives[0].token, "player-0");
});

test("missing images preserve recordings, missing clips give a spoken recovery", async () => {
  const rejectMedia = (type, args) => {
    if (type === "media_source/resolve_media") throw new Error("Expired recording");
    return fakeCall(type, args);
  };
  const events = await recentEvents(rejectMedia, cameras[0]);
  assert.equal(events[0].image, "");
  const missing = buildHandler(async (_, work) => work(rejectMedia));
  const play = await missing(request("IntentRequest", { intent: { name: "LatestEventIntent" } }));
  assert.match(play.response.outputSpeech.text, /could not open/);
});

test("empty camera, stale selection, and account linking", async () => {
  const empty = buildHandler(async (_, work) => work(() => ({ children: [] })));
  const list = await empty(request(apl + ".UserEvent", { arguments: ["camera", 2] }));
  assert.equal(list.sessionAttributes.camera, 2);
  assert.deepEqual(list.sessionAttributes.events, []);
  const play = await handler(request(apl + ".UserEvent", { arguments: ["play", 0, "missing"] }));
  assert.match(play.response.outputSpeech.text, /unavailable/);
  const unlinked = request("LaunchRequest");
  delete unlinked.context.System.user.accessToken;
  assert.equal((await handler(unlinked)).response.card.type, "LinkAccount");
});

test("playback requires signed Protect video and always uses the configured host", async () => {
  await assert.rejects(mediaUrl(async () => ({ url: "/api/config?authSig=fixture", mime_type: "video/mp4" }), id));
  await assert.rejects(mediaUrl(async () => ({ url: "/api/unifiprotect/video/clip", mime_type: "video/mp4" }), id));
  const clip = await mediaUrl(async () => ({ url: "http://internal.invalid/api/unifiprotect/video/clip?authSig=fixture",
    mime_type: "video/mp4" }), id);
  assert.equal(new URL(clip).origin, origin);
});

test("a verified private media copy plays only for its matching event", async () => {
  const path = "/media/local/camera-review-example-clip.mp4";
  const source = async (type, args) => args.media_content_id === "media-source://media_source/local/camera-review-example-clip.mp4"
    ? { url: path + "?authSig=fixture", mime_type: "video/mp4" } : fakeCall(type, args);
  assert.equal(await playbackUrl(source, cameras[0], id, async () => true), origin + path + "?authSig=fixture");
  assert.match(await playbackUrl(source, cameras[0], id, async () => false), /\/api\/unifiprotect\/video\//);
});

test("list and video have explicit display dimensions", async () => {
  const menu = (await handler(request("IntentRequest", { intent: { name: "ListEventsIntent" } }))).response.directives[0].document.mainTemplate.item;
  const screen = (await handler(request("IntentRequest", { intent: { name: "LatestEventIntent" } }))).response
    .directives[0].document.mainTemplate.item;
  for (const view of [menu, screen]) {
    assert.equal(view.width, "100%");
    assert.equal(view.height, "100%");
  }
  assert.equal(menu.items.find(component => component.type === "Sequence").width, "100%");
  assert.equal(screen.items.find(component => component.type === "Video").height, "70vh");
});

test("Watch live hands the selected single camera to the native viewer", async () => {
  const calls = [];
  const live = buildHandler(async (_, work) => work((type, args) => calls.push({ type, ...args })));
  {
    const touch = request(apl + ".UserEvent", { arguments: ["live", 2] });
    delete touch.context.System.device.supportedInterfaces.VideoApp;
    const response = (await live(touch)).response;
    assert.equal(response.shouldEndSession, true);
    assert.match(response.outputSpeech.text, /Opening/);
    assert.equal(calls.at(-1).type, "call_service");
    assert.equal(calls.at(-1).service, "turn_on");
    assert.equal(calls.at(-1).service_data.variables.view, cameras[2].entity);
  }
  await live(request("IntentRequest", { intent: { name: "LiveCameraIntent", slots: {camera: {value: cameras[1].name}} } }));
  assert.equal(calls.at(-1).service_data.variables.view, cameras[1].entity);
  const before = calls.length;
  await live(request(apl + ".UserEvent", { arguments: ["live", 999] }));
  assert.equal(calls.length, before);
});

test("Live renders one continuous signed MP4 with no timed restart", async () => {
  let calls = 0;
  const handle = buildHandler(async (_, work) => work((type, args) => {
    assert.equal(type, "media_source/resolve_media");
    assert.equal(args.media_content_id, "media-source://camera_review/live/continuous");
    calls++;
    return { mime_type: "video/mp4", url: "/api/camera_review_live/monitor.mp4?authSig=test" };
  }));
  const start = await handle(request(apl + ".UserEvent", { arguments: ["monitor", 2] }));
  const doc = start.response.directives[0];
  assert.equal(calls, 1);
  assert.equal(doc.token, "activity-monitor");
  assert.match(doc.datasources.review.properties.stream, /monitor\.mp4\?authSig=test$/);
  const video = doc.document.mainTemplate.item.items.find(item => item.type === "Video");
  assert.equal(typeof video.source, "string");
  assert.equal(video.onEnd.type, "SetValue");
  assert.ok(!JSON.stringify(start.sessionAttributes).includes("authSig"));
});

test("Protect opens on a camera picker with a single tap to the grid", async () => {
  const home = await handler(request("LaunchRequest"));
  assert.equal(home.response.directives[0].token, "cameras-events");
  const nine = Array.from({ length: 9 }, (_, i) => ({ name: "Camera " + (i + 1) }));
  const body = cameraPicker(nine, 5).document.mainTemplate.item;
  const tap = body.items[0].items.at(-1).onPress;
  assert.equal(tap[0].value, "Opening…");
  assert.deepEqual(tap[1].arguments, ["monitor", 5]);
  const rows = body.items.at(-1).item.items;
  assert.deepEqual(rows.map(row => row.items.length), [3, 3, 3]);
  assert.deepEqual(rows.flatMap(row => row.items.map(tile => tile.onPress.arguments)), nine.map((_, i) => ["camera", i]));
});

test("motion-only recordings use the camera's motion folder and omit individual live", async () => {
  const camera = { ...cameras[0], recordingsOnly: true, eventType: "motion" };
  const events = await recentEvents((type, args) => {
    assert.equal(args.media_content_id, camera.source + ":motion:recent:1");
    return { children: [example] };
  }, camera, false);
  assert.equal(events.length, 1);
  const { eventList } = require("../lambda/views");
  const view = JSON.stringify(eventList([camera], 0, events));
  assert.ok(!view.includes("Watch live"));
  assert.ok(view.includes("monitor"));
});

test("an installed converter resolves the selected event without probing or copying it from Lambda", async () => {
  const path = "/api/camera_review/" + cameras[0].entity + "/example-clip.mp4";
  const signed = await playbackUrl(async (type, args) => {
    assert.equal(type, "media_source/resolve_media");
    assert.equal(args.media_content_id, "media-source://camera_review/" + cameras[0].entity + "/example-clip");
    return { url: path + "?authSig=fixture", mime_type: "video/mp4" };
  }, cameras[0], id);
  assert.equal(signed, origin + path + "?authSig=fixture");
});
