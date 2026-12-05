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

test("native camera list, duplicate detection, touch selection and pause", async () => {
  const list = await handler(request("LaunchRequest"));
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
  const menu = (await handler(request("LaunchRequest"))).response.directives[0].document.mainTemplate.item;
  const screen = (await handler(request("IntentRequest", { intent: { name: "LatestEventIntent" } }))).response
    .directives[0].document.mainTemplate.item;
  for (const view of [menu, screen]) {
    assert.equal(view.width, "100%");
    assert.equal(view.height, "100%");
  }
  assert.equal(menu.items.find(component => component.type === "Sequence").width, "100%");
  assert.equal(screen.items.find(component => component.type === "Video").height, "70vh");
});

test("touch and voice launch the native live player with the selected camera", async () => {
  const calls = [];
  const live = buildHandler(async (_, work) => work(async (type, args) => {
    calls.push([type, args.media_content_id]);
    if (type === "media_source/browse_media") return { children: [] };
    return { url: "/api/hls/sample/master_playlist.m3u8", mime_type: "application/vnd.apple.mpegurl" };
  }));
  const result = await live(request(apl + ".UserEvent", { arguments: ["live", 2] }));
  const view = result.response.directives[0];
  assert.equal(view.type, "VideoApp.Launch");
  assert.equal(view.videoItem.source, origin + "/api/hls/sample/master_playlist.m3u8");
  assert.equal(view.videoItem.metadata.title, cameras[2].name);
  assert.equal(result.response.directives.length, 1);
  assert.ok(!Object.hasOwn(result.response, "shouldEndSession"));
  assert.equal(calls[0][1], "media-source://camera/" + cameras[2].entity);
  const list = await live(request(apl + ".UserEvent", { arguments: ["camera", 2] }, result.sessionAttributes));
  assert.equal(list.response.directives[0].token, "events-2");
  const voice = await live(request("IntentRequest", { intent: { name: "LiveCameraIntent", slots: { camera: { value: cameras[3].name } } } }));
  assert.equal(voice.response.directives[0].videoItem.metadata.title, cameras[3].name);
  const unsupported = request(apl + ".UserEvent", { arguments: ["live", 2] });
  delete unsupported.context.System.device.supportedInterfaces.VideoApp;
  const before = calls.length;
  assert.match((await live(unsupported)).response.outputSpeech.text, /native live player/);
  assert.equal(calls.length, before);
});

test("nine cameras fit in three rows and each tile opens the selected camera and mode", async () => {
  const nine = Array.from({ length: 9 }, (_, i) => ({ name: "Camera " + (i + 1) }));
  for (const live of [false, true]) {
    const body = cameraPicker(nine, 5, live).document.mainTemplate.item;
    const rows = body.items.at(-1).item.items;
    assert.deepEqual(rows.map(row => row.items.length), [3, 3, 3]);
    assert.deepEqual(rows.flatMap(row => row.items.map(tile => tile.onPress.arguments)),
      nine.map((_, i) => [live ? "live" : "camera", i]));
    const picker = await handler(request(apl + ".UserEvent", { arguments: [live ? "pick-live" : "pick-events", 2] }));
    assert.equal(picker.response.directives[0].token, live ? "cameras-live" : "cameras-events");
  }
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
