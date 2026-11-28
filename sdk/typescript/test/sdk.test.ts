import assert from "node:assert/strict";
import { test } from "node:test";

import { EventParser, SonaraAPIError, SonaraClient, checkManifest, events, ui, type Manifest } from "../src/index.js";
import { createLogger } from "../src/log.js";
import { Module, sign, verify } from "../src/module.js";
import { MockSonara, SonaraHarness } from "../src/testing.js";

function makeModule(): Module {
  const module = new Module("community.example.hello", { secret: null, apiKey: null, apiUrl: null, manifest: { id: "community.example.hello" } });
  const seen: string[] = [];
  module.on("track.discovered", (event) => {
    seen.push(String(event.payload["track_id"]));
  });
  module.ui("/cards/status", () => ui.page("Hello", [ui.stats(["Tracks seen", String(seen.length)])]));
  module.action("count", (request) => ui.result(`${(request.body["target_ids"] as string[]).length} selected`));
  module.provider("search_tracks", async (request) => ({
    tracks: [{ id: "1", title: String(request.body["query"]).toUpperCase(), artists: ["Someone"] }],
  }));
  return module;
}

test("signatures", () => {
  const now = Date.now() / 1000;
  const ts = String(Math.floor(now));
  const signature = sign("s3cret", ts, "POST", "/sonara/v1/hooks", "{}");
  const headers = { "X-Sonara-Timestamp": ts, "X-Sonara-Signature": signature };
  assert.ok(verify("s3cret", headers, "POST", "/sonara/v1/hooks", "{}", now));
  assert.ok(!verify("other", headers, "POST", "/sonara/v1/hooks", "{}", now));
  assert.ok(!verify("s3cret", headers, "POST", "/sonara/v1/hooks", '{"x":1}', now));
  assert.ok(!verify("s3cret", headers, "POST", "/sonara/v1/hooks", "{}", now + 3600));
  // The same signature as the Python SDK and the server: sha256=HMAC(secret, "<ts>.<METHOD>.<path>.<body>").
  assert.equal(sign("k", "1", "post", "/p", "b"), "sha256=c72820576ec1464f7e3adfe2de0f8e1ad5111ce5f0ab80e2f0f75e9066604844");
});

test("module protocol through the harness", async () => {
  const module = makeModule();
  const harness = await SonaraHarness.create(module, { folder: "/nas" });
  assert.equal(module.secret, harness.secret);
  assert.deepEqual(module.config, { folder: "/nas" });
  assert.deepEqual(await harness.health(), { version: "1.0.0", status: "ok" });
  assert.deepEqual(await harness.hook("track.discovered", { track_id: "t1" }), { status: 200, body: { ok: true } });
  assert.equal((await harness.ui("/cards/status")).blocks[0].items[0].value, "1");
  assert.deepEqual(await harness.action("count", "track", ["a", "b"]), { message: "2 selected", blocks: [] });
  const search = await harness.call("POST", "/provider/search_tracks", { query: "road", limit: 5 });
  assert.equal(search.status, 200);
  assert.equal(search.body.tracks[0].title, "ROAD");
  assert.equal((await harness.call("POST", "/provider/get_album", { id: "x" })).status, 404);
  assert.equal((await harness.call("POST", "/hooks", { type: "x" }, { signed: false })).status, 401);
  assert.deepEqual(await module.handle("GET", "/manifest.json", {}, ""), { status: 200, body: { id: "community.example.hello" } });
});

test("a failing handler answers 500 instead of crashing", async () => {
  const module = new Module("community.example.broken", { secret: null, apiKey: null, apiUrl: null });
  module.on("track.discovered", () => {
    throw new Error("boom");
  });
  const harness = await SonaraHarness.create(module);
  const original = console.error;
  console.error = () => {};
  try {
    const answer = await harness.hook("track.discovered", { track_id: "t1" });
    assert.equal(answer.status, 500);
    assert.equal(answer.body.error, "boom");
  } finally {
    console.error = original;
  }
});

test("ui blocks and manifests", () => {
  assert.throws(() => ui.link("Docs", "javascript:alert(1)"));
  const block = ui.list(ui.item("Song", "Artist", { track_id: "t1", badge: "new" }));
  assert.deepEqual(block, { type: "list", items: [{ title: "Song", subtitle: "Artist", track_id: "t1", badge: "new" }] });
  const manifest: Manifest = {
    id: "community.example.hello", name: "Hello", version: "1.0.0", sonara_api_version: "1", runtime: "container",
    entrypoint: "http://hello:8080", permissions: ["library:read"], events: ["track.discovered"],
  };
  assert.deepEqual(checkManifest(manifest), ["events need the events:subscribe permission"]);
  manifest.permissions!.push("events:subscribe");
  assert.deepEqual(checkManifest(manifest), []);
});

test("client against the mock server", async () => {
  const sonara = await MockSonara.start();
  try {
    sonara.tracks.push({ id: "t1", title: "Open Road", artists: [{ name: "Highway Band" }] });
    const client = new SonaraClient(sonara.url, { apiKey: sonara.apiKey });
    assert.equal((await client.tracks())[0]?.title, "Open Road");
    assert.equal((await client.search("road")).tracks[0]?.id, "t1");
    const playlist = await client.createPlaylist("Mix", ["t1"]);
    assert.deepEqual(sonara.playlists.get(playlist.id)?.track_ids, ["t1"]);
    const items = [];
    for await (const track of client.paginate("tracks")) items.push(track);
    assert.equal(items.length, 1);
    await assert.rejects(client.track("nope"), (error: unknown) => error instanceof SonaraAPIError && error.status === 404 && error.code === "not_found");
    const denied = new SonaraClient(sonara.url, { apiKey: "wrong" });
    await assert.rejects(denied.tracks(), (error: unknown) => error instanceof SonaraAPIError && error.status === 401);
  } finally {
    await sonara.stop();
  }
});

test("client retries and field errors", async () => {
  const calls: string[] = [];
  const fakeFetch = (async (input: string | URL | Request) => {
    calls.push(new URL(String(input)).pathname);
    if (calls.length === 1) return new Response(null, { status: 429, headers: { "Retry-After": "0" } });
    return new Response(JSON.stringify({ error: { code: "validation_error", message: "bad", details: { fields: { name: ["required"] } } } }), { status: 422 });
  }) as typeof fetch;
  const client = new SonaraClient("https://music.example.org", { apiKey: "snr_x", fetch: fakeFetch });
  await assert.rejects(client.post("playlists", {}), (error: unknown) => error instanceof SonaraAPIError && error.fields["name"]?.[0] === "required");
  assert.deepEqual(calls, ["/api/v1/playlists", "/api/v1/playlists"]);
});

test("server-sent events", async () => {
  const parser = new EventParser();
  assert.deepEqual(parser.push("data: {\"a\":"), []);
  assert.deepEqual(parser.push("1}\n\n: comment\ndata: 2\r\n\r\n"), ['{"a":1}', "2"]);
  const stream = [
    'data: {"type":"hello"}\n\n',
    'data: {"id":"e1","type":"playback.started","version":1,"ts":"2026-01-01T00:00:00Z","seq":7,"session_id":null,"payload":{"track_id":"t1"}}\n\n',
  ];
  let url = "";
  const fakeFetch = (async (input: string | URL | Request) => {
    url = String(input);
    const body = new ReadableStream({
      start(controller) {
        for (const chunk of stream) controller.enqueue(new TextEncoder().encode(chunk));
        controller.close();
      },
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }) as typeof fetch;
  const received = [];
  for await (const event of events("https://music.example.org", "snr_x", { channels: ["playback"], reconnect: false, fetch: fakeFetch })) received.push(event);
  assert.equal(received.length, 1);
  assert.equal(received[0]?.payload["track_id"], "t1");
  assert.ok(url.endsWith("/api/v1/events?channels=playback"));
});

test("json logging", () => {
  const lines: string[] = [];
  const log = createLogger("hello", "info", (line) => lines.push(line));
  log.debug("hidden");
  log.info("synced", { files: 12 });
  assert.equal(lines.length, 1);
  const entry = JSON.parse(lines[0]!);
  assert.equal(entry.level, "info");
  assert.equal(entry.files, 12);
  assert.equal(entry.logger, "hello");
});
