const WebSocket = require("ws");
const https = require("https");
const config = require("./settings");

// The token belongs to the linked HA user. Each invocation gets its own connection.
async function withHomeAssistant(token, work) {
  const endpoint = new URL(config.origin);
  if (endpoint.protocol !== "https:") throw new Error("HTTPS required");
  endpoint.protocol = "wss:";
  endpoint.pathname = "/api/websocket";
  const socket = new WebSocket(endpoint, { followRedirects: false, handshakeTimeout: 3500 });
  let nextId = 1;
  const pending = new Map();
  let ready, rejectReady;
  const authenticated = new Promise((resolve, reject) => { ready = resolve; rejectReady = reject; });
  function fail(error) {
    rejectReady(error);
    for (const call of pending.values()) call.reject(error);
    pending.clear();
  }
  socket.on("error", fail);
  socket.on("close", () => fail(new Error("Home Assistant disconnected")));
  socket.on("message", raw => {
    let msg;
    try { msg = JSON.parse(raw); }
    catch { fail(new Error("Invalid Home Assistant response")); return; }
    switch (msg.type) {
      case "auth_required":
        socket.send(JSON.stringify({ type: "auth", access_token: token }));
        break;
      case "auth_ok": ready(); break;
      case "auth_invalid": fail(new Error("Account link expired")); break;
      case "result": {
        const call = pending.get(msg.id);
        if (!call) break;
        pending.delete(msg.id);
        if (msg.success) call.resolve(msg.result);
        else call.reject(new Error("Home Assistant media request failed"));
        break;
      }
    }
  });
  function command(type, args) {
    return new Promise((resolve, reject) => {
      if (socket.readyState !== WebSocket.OPEN) { reject(new Error("Disconnected")); return; }
      const id = nextId++;
      pending.set(id, { resolve, reject });
      socket.send(JSON.stringify({ id, type, ...args }));
    });
  }
  const timeout = setTimeout(() => {
    fail(new Error("Home Assistant timed out"));
    socket.terminate();
  }, 6000);
  try {
    await authenticated;
    return await work(command);
  } finally {
    clearTimeout(timeout);
    socket.terminate();
  }
}

function eventPrefix(camera) {
  return camera.source.split(":browse:")[0] + ":event:";
}

function belongsToRecorder(camera, id) {
  const prefix = eventPrefix(camera);
  return typeof id === "string" && id.startsWith(prefix) && /^[A-Za-z0-9-]+$/.test(id.slice(prefix.length));
}

async function mediaUrl(call, id, thumbnail = false) {
  const media = await call("media_source/resolve_media", {
    media_content_id: thumbnail ? id.replace(":event:", ":eventthumb:") : id,
    expires: thumbnail ? 300 : 600
  });
  const expected = thumbnail ? "/api/unifiprotect/thumbnail/" : "/api/unifiprotect/video/";
  // HA sometimes returns its internal origin. Keep only the signed Protect path.
  const url = new URL(media.url, config.origin);
  if (!url.pathname.startsWith(expected) || !url.searchParams.get("authSig") ||
      media.mime_type !== (thumbnail ? "image/jpeg" : "video/mp4")) {
    throw new Error("Unexpected Protect media response");
  }
  return config.origin + url.pathname + url.search;
}

function acceptsRanges(url) {
  return new Promise(resolve => {
    const req = https.get(url, { headers: { Range: "bytes=0-0" } }, res => {
      resolve(res.statusCode === 206 && res.headers["content-type"] === "video/mp4");
      res.destroy();
    });
    const deadline = setTimeout(() => req.destroy(new Error("Media probe timed out")), 1500);
    req.on("error", () => resolve(false));
    req.on("close", () => clearTimeout(deadline));
  });
}

async function playbackUrl(call, camera, eventId, probe = acceptsRanges) {
  if (!belongsToRecorder(camera, eventId)) throw new Error("Invalid recording");
  const id = eventId.split(":").pop();
  try {
    const converted = await call("media_source/resolve_media", {
      media_content_id: "media-source://camera_review/" + camera.entity + "/" + id, expires: 600
    });
    const url = new URL(converted.url, config.origin);
    if (url.pathname === "/api/camera_review/" + camera.entity + "/" + id + ".mp4" &&
        url.searchParams.get("authSig") && converted.mime_type === "video/mp4") {
      return config.origin + url.pathname + url.search;
    }
  } catch { /* Older installations can still use prepared copies or the original. */ }
  const original = await mediaUrl(call, eventId);
  const filename = "camera-review-" + eventId.split(":").pop() + ".mp4";
  try {
    const local = await call("media_source/resolve_media", {
      media_content_id: "media-source://media_source/local/" + filename, expires: 600
    });
    const url = new URL(local.url, config.origin);
    if (url.pathname === "/media/local/" + filename && url.searchParams.get("authSig") && local.mime_type === "video/mp4") {
      const candidate = config.origin + url.pathname + url.search;
      if (await probe(candidate)) return candidate;
    }
  } catch { /* The private media copy is optional. */ }
  return original;
}

// A widget row can outlive its position in the per-camera events list.
// The integration checks the linked user and the recording's actual camera.
async function widgetClip(call, camera, id) {
  if (typeof id !== "string" || !/^[A-Za-z0-9-]{1,80}$/.test(id)) throw new Error("Invalid event");
  const media = await call("media_source/resolve_media", {
    media_content_id: "media-source://camera_review/" + camera.entity + "/" + id, expires: 600
  });
  const url = new URL(media.url, config.origin);
  if (url.pathname !== "/api/camera_review/" + camera.entity + "/" + id + ".mp4" ||
      !url.searchParams.get("authSig") || media.mime_type !== "video/mp4") throw new Error("Unexpected widget recording");
  return config.origin + url.pathname + url.search;
}

async function recentEvents(call, camera, withImages = true) {
  const folder = await call("media_source/browse_media", {
    media_content_id: camera.source + (camera.eventType === "motion" ? ":motion:recent:1" : ":smart:recent:1")
  });
  const seen = new Set();
  const events = [];
  for (const row of folder.children || []) {
    const id = row.media_content_id;
    if (!row.can_play || row.media_content_type !== "video/mp4" ||
        !belongsToRecorder(camera, id) || seen.has(id)) continue;
    seen.add(id);
    events.push({ id, title: row.title });
    if (events.length === 6) break;
  }
  if (!withImages) return events;
  return Promise.all(events.map(async event => {
    let image = "";
    try { image = await mediaUrl(call, event.id, true); }
    catch { /* A missing thumbnail still leaves a selectable recording. */ }
    return { ...event, image };
  }));
}

async function liveMonitorUrl(call) {
  const media = await call("media_source/resolve_media", {
    media_content_id: "media-source://camera_review/live/continuous", expires: 300
  });
  const url = new URL(media.url, config.origin);
  if (url.pathname !== "/api/camera_review_live/monitor.mp4" ||
      !url.searchParams.get("authSig") || media.mime_type !== "video/mp4") {
    throw new Error("Unexpected live source");
  }
  return config.origin + url.pathname + url.search;
}

module.exports = { withHomeAssistant, recentEvents, mediaUrl, playbackUrl, belongsToRecorder, liveMonitorUrl, widgetClip };
