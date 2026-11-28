/**
 * Testing utilities: call a module as Sonara would, and a mock Sonara server for module code that uses the API.
 *
 * ```ts
 * const harness = await SonaraHarness.create(module);     // activates it with a secret and a fake key
 * await harness.hook("track.discovered", { track_id: "t1" });
 *
 * const sonara = await MockSonara.start();                 // a real HTTP server on localhost
 * sonara.tracks.push({ id: "t1", title: "Song", artists: [{ name: "A" }] });
 * const client = new SonaraClient(sonara.url, { apiKey: sonara.apiKey });
 * await sonara.stop();
 * ```
 */

import { randomBytes, randomUUID } from "node:crypto";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import type { Track } from "./client.js";
import { PREFIX, sign, type Module } from "./module.js";

export class SonaraHarness {
  readonly secret = randomBytes(24).toString("base64url");
  readonly apiKey = `snr_test_${randomBytes(16).toString("base64url")}`;

  private constructor(readonly module: Module) {}

  static async create(module: Module, config: Record<string, unknown> = {}): Promise<SonaraHarness> {
    const harness = new SonaraHarness(module);
    const { status } = await harness.call("POST", "/activate", {
      module_id: module.id, secret: harness.secret, api_key: harness.apiKey, api_url: "http://sonara.test/api/v1",
      config, granted: [], scopes: [],
    }, { signed: false });
    if (status !== 200) throw new Error("activation failed");
    return harness;
  }

  async call(method: string, route: string, body?: unknown, options: { signed?: boolean; userId?: string } = {}): Promise<{ status: number; body: any }> {
    const path = PREFIX + route;
    const raw = body === undefined ? "" : JSON.stringify(body);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const headers: Record<string, string> = { "X-Sonara-Module": this.module.id, "X-Sonara-Timestamp": timestamp };
    if (options.signed ?? true) headers["X-Sonara-Signature"] = sign(this.secret, timestamp, method, path, raw);
    if (options.userId) headers["X-Sonara-User"] = options.userId;
    return this.module.handle(method, path, headers, raw);
  }

  hook(type: string, payload: Record<string, unknown>, userId: string | null = null) {
    return this.call("POST", "/hooks", { id: randomUUID(), type, version: 1, ts: new Date().toISOString(), user_id: userId, payload });
  }

  async ui(source: string, userId?: string): Promise<any> {
    const { status, body } = await this.call("GET", `/ui${source}`, undefined, { userId });
    if (status !== 200) throw new Error(`ui ${source}: ${status} ${JSON.stringify(body)}`);
    return body;
  }

  async action(name: string, targetType: string | null = null, targetIds: string[] = [], value: string | null = null): Promise<any> {
    const { status, body } = await this.call("POST", `/actions/${name}`, {
      action: name, kind: "context_action", user_id: "u1", target_type: targetType, target_ids: targetIds, value,
    });
    if (status !== 200) throw new Error(`action ${name}: ${status} ${JSON.stringify(body)}`);
    return body;
  }

  async health(): Promise<any> {
    return (await this.call("GET", "/health")).body;
  }
}

interface Playlist {
  id: string;
  name: string;
  track_ids: string[];
}

/** A small in-memory Sonara API on localhost: tracks, search, playlists and now playing. */
export class MockSonara {
  tracks: Track[] = [];
  playlists = new Map<string, Playlist>();
  nowPlaying: Record<string, unknown> = { playing: false, status: "stopped", track: null, playback: null, device: null };
  requests: [string, string][] = [];

  private constructor(private readonly server: Server, readonly apiKey: string) {}

  get url(): string {
    return `http://127.0.0.1:${(this.server.address() as AddressInfo).port}`;
  }

  static async start(apiKey = "snr_mock_key"): Promise<MockSonara> {
    let mock: MockSonara | undefined;
    const server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        const [path = "/", search = ""] = (req.url ?? "/").split("?");
        mock!.requests.push([req.method ?? "GET", path]);
        let status = 401;
        let data: unknown = { error: { code: "unauthenticated", message: "Not signed in." } };
        if (req.headers.authorization === `Bearer ${mock!.apiKey}`) {
          const raw = Buffer.concat(chunks).toString("utf8");
          [status, data] = mock!.route(req.method ?? "GET", path.replace(/^\/api\/v1/, ""), new URLSearchParams(search), raw ? JSON.parse(raw) : {});
        }
        const body = JSON.stringify(data);
        res.writeHead(status, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) });
        res.end(body);
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    mock = new MockSonara(server, apiKey);
    return mock;
  }

  stop(): Promise<void> {
    return new Promise((resolve, reject) => this.server.close((error) => (error ? reject(error) : resolve())));
  }

  route(method: string, path: string, params: URLSearchParams, body: Record<string, unknown>): [number, unknown] {
    const notFound = (message: string): [number, unknown] => [404, { error: { code: "not_found", message } }];
    if (method === "GET" && path === "/tracks") {
      const ids = params.getAll("ids");
      return [200, { items: this.tracks.filter((t) => !ids.length || ids.includes(t.id)), next_cursor: null }];
    }
    if (method === "GET" && path.startsWith("/tracks/")) {
      const found = this.tracks.find((t) => t.id === path.split("/")[2]);
      return found ? [200, found] : notFound("Track not found.");
    }
    if (method === "GET" && path === "/search") {
      const q = (params.get("q") ?? "").toLowerCase();
      return [200, { query: q, tracks: this.tracks.filter((t) => t.title.toLowerCase().includes(q)), albums: [], artists: [] }];
    }
    if (method === "GET" && path === "/me/now-playing") return [200, this.nowPlaying];
    if (method === "POST" && path === "/playlists") {
      const playlist: Playlist = { id: randomUUID(), name: String(body["name"] ?? ""), track_ids: [...((body["track_ids"] as string[]) ?? [])] };
      this.playlists.set(playlist.id, playlist);
      return [201, playlist];
    }
    const match = /^\/playlists\/([^/]+)\/tracks$/.exec(path);
    if (method === "POST" && match) {
      const playlist = this.playlists.get(match[1] ?? "");
      if (!playlist) return notFound("Playlist not found.");
      const ids = (body["track_ids"] as string[]) ?? [];
      playlist.track_ids.push(...ids);
      return [200, { added: ids.length }];
    }
    return notFound(`${method} ${path} is not mocked`);
  }
}
