/**
 * The module side of the Sonara module protocol (version 1) for Node 20+, with no web framework required.
 *
 * ```ts
 * import { Module } from "sonara-sdk/module";
 * import * as ui from "sonara-sdk";
 *
 * const module = new Module("community.example.hello");
 * module.on("track.discovered", (event) => console.log("new track", event.payload.track_id));
 * module.ui("/cards/status", () => ui.page("Hello", [ui.text("Running")]));
 * module.serve(8080); // or call module.handle() from any HTTP framework
 * ```
 *
 * Every request from Sonara is signed: `X-Sonara-Signature: sha256=HMAC(secret, "<ts>.<METHOD>.<path>.<body>")`.
 * `handle()` refuses unsigned, stale (older than five minutes) or tampered requests with 401. The secret and API key
 * arrive with `POST /sonara/v1/activate` (or come from SONARA_MODULE_SECRET, SONARA_API_KEY and SONARA_API_URL).
 */

import { createHmac, timingSafeEqual } from "node:crypto";
import { createServer, type Server } from "node:http";

import { SonaraClient } from "./client.js";

export const PREFIX = "/sonara/v1";
export const MAX_SKEW_S = 300;

export function sign(secret: string, timestamp: string, method: string, path: string, body: Uint8Array | string): string {
  const mac = createHmac("sha256", secret);
  mac.update(`${timestamp}.${method.toUpperCase()}.${path}.`);
  mac.update(typeof body === "string" ? Buffer.from(body) : body);
  return `sha256=${mac.digest("hex")}`;
}

/** True when the request carries a valid, recent Sonara signature. */
export function verify(
  secret: string,
  headers: Record<string, string | string[] | undefined>,
  method: string,
  path: string,
  body: Uint8Array | string,
  now: number = Date.now() / 1000,
): boolean {
  const lower = lowerHeaders(headers);
  const timestamp = lower["x-sonara-timestamp"] ?? "";
  const signature = lower["x-sonara-signature"] ?? "";
  if (!/^\d+$/.test(timestamp) || !signature) return false;
  if (Math.abs(now - Number(timestamp)) > MAX_SKEW_S) return false;
  const expected = Buffer.from(sign(secret, timestamp, method, path, body));
  const given = Buffer.from(signature);
  return expected.length === given.length && timingSafeEqual(expected, given);
}

function lowerHeaders(headers: Record<string, string | string[] | undefined>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(headers)) if (value !== undefined) out[key.toLowerCase()] = Array.isArray(value) ? value.join(",") : value;
  return out;
}

/** Throw from a handler to answer 404 (for provider lookups: "not found", not "unavailable"). */
export class NotFound extends Error {
  constructor(message = "not found") {
    super(message);
    this.name = "NotFound";
  }
}

export interface HookEvent {
  id: string;
  type: string;
  version: number;
  ts: string;
  user_id: string | null;
  payload: Record<string, unknown>;
}

export interface ModuleRequest {
  method: string;
  path: string;
  body: Record<string, unknown>;
  userId: string | null;
  headers: Record<string, string>;
}

export interface ModuleResponse {
  status: number;
  body: unknown;
}

type Awaitable<T> = T | Promise<T>;
export type Handler = (request: ModuleRequest) => Awaitable<unknown>;

export interface ModuleOptions {
  secret?: string | null;
  apiKey?: string | null;
  apiUrl?: string | null;
  version?: string;
  /** Served at `GET /manifest.json` (unsigned), so administrators can register the module by its address. */
  manifest?: Record<string, unknown> | object;
}

export class Module {
  readonly id: string;
  secret: string | null;
  apiKey: string | null;
  apiUrl: string | null;
  version: string;
  manifest: object | undefined;
  config: Record<string, unknown> = {};
  readonly state: Record<string, unknown> = {};
  private readonly hooks = new Map<string, ((event: HookEvent) => Awaitable<unknown>)[]>();
  private readonly pages = new Map<string, Handler>();
  private readonly actions = new Map<string, Handler>();
  private readonly operations = new Map<string, Handler>();
  private identify: Handler | null = null;
  private healthCheck: (() => Awaitable<Record<string, unknown>>) | null = null;
  private readonly activated: ((body: Record<string, unknown>) => Awaitable<unknown>)[] = [];
  private readonly configured: ((config: Record<string, unknown>) => Awaitable<unknown>)[] = [];

  constructor(id: string, options: ModuleOptions = {}) {
    const env = typeof process !== "undefined" ? process.env : {};
    this.id = id;
    this.secret = options.secret === undefined ? (env["SONARA_MODULE_SECRET"] ?? null) : options.secret;
    this.apiKey = options.apiKey === undefined ? (env["SONARA_API_KEY"] ?? null) : options.apiKey;
    this.apiUrl = options.apiUrl === undefined ? (env["SONARA_API_URL"] ?? null) : options.apiUrl;
    this.version = options.version ?? "1.0.0";
    this.manifest = options.manifest;
  }

  // --- registration ----------------------------------------------------------------------------------------
  on(eventType: string, fn: (event: HookEvent) => Awaitable<unknown>): this {
    this.hooks.set(eventType, [...(this.hooks.get(eventType) ?? []), fn]);
    return this;
  }

  ui(source: string, fn: Handler): this {
    this.pages.set(source, fn);
    return this;
  }

  action(name: string, fn: Handler): this {
    this.actions.set(name, fn);
    return this;
  }

  /** `search_tracks`, `get_track`, `get_playlist`, `get_recommendations`… (see docs/MODULES.md). */
  provider(operation: string, fn: Handler): this {
    this.operations.set(operation, fn);
    return this;
  }

  recognize(fn: Handler): this {
    this.identify = fn;
    return this;
  }

  health(fn: () => Awaitable<Record<string, unknown>>): this {
    this.healthCheck = fn;
    return this;
  }

  /** Called with the activation body (`secret`, `api_key`, `config`, `granted`…). */
  onActivate(fn: (body: Record<string, unknown>) => Awaitable<unknown>): this {
    this.activated.push(fn);
    return this;
  }

  /** Called with the new configuration after an administrator saves the module's settings. */
  onConfigure(fn: (config: Record<string, unknown>) => Awaitable<unknown>): this {
    this.configured.push(fn);
    return this;
  }

  /** A client with this module's service key (after activation). */
  client(): SonaraClient {
    if (!this.apiKey || !this.apiUrl) throw new Error("not activated yet: no API key or API URL");
    return new SonaraClient(this.apiUrl, { apiKey: this.apiKey });
  }

  // --- the protocol ----------------------------------------------------------------------------------------
  /** Process one HTTP request from Sonara. */
  async handle(method: string, path: string, headers: Record<string, string | string[] | undefined>, body: Uint8Array | string): Promise<ModuleResponse> {
    method = method.toUpperCase();
    if (path === "/manifest.json" && method === "GET" && this.manifest) return { status: 200, body: this.manifest };
    if (!path.startsWith(PREFIX)) return { status: 404, body: { error: "not found" } };
    const route = path.slice(PREFIX.length);
    const firstActivation = route === "/activate" && this.secret === null;
    if (!firstActivation && (this.secret === null || !verify(this.secret, headers, method, path, body))) {
      return { status: 401, body: { error: "bad signature" } };
    }
    let data: unknown = {};
    const raw = typeof body === "string" ? body : Buffer.from(body).toString("utf8");
    if (raw) {
      try {
        data = JSON.parse(raw);
      } catch {
        return { status: 400, body: { error: "not JSON" } };
      }
    }
    const lower = lowerHeaders(headers);
    const request: ModuleRequest = {
      method,
      path: route,
      body: data && typeof data === "object" && !Array.isArray(data) ? (data as Record<string, unknown>) : {},
      userId: lower["x-sonara-user"] ?? null,
      headers: lower,
    };
    try {
      return await this.route(request);
    } catch (error) {
      if (error instanceof NotFound) return { status: 404, body: { error: error.message } };
      // A handler failed: Sonara records it (and retries hooks).
      console.error(JSON.stringify({ level: "error", message: "module handler failed", path: route, error: String(error) }));
      return { status: 500, body: { error: String(error instanceof Error ? error.message : error).slice(0, 300) } };
    }
  }

  private async route(request: ModuleRequest): Promise<ModuleResponse> {
    const { path: route, body, method } = request;
    if (route === "/activate" && method === "POST") {
      this.secret = (body["secret"] as string | undefined) ?? this.secret;
      this.apiKey = (body["api_key"] as string | undefined) ?? this.apiKey;
      this.apiUrl = (body["api_url"] as string | undefined) ?? this.apiUrl;
      this.config = { ...((body["config"] as Record<string, unknown> | undefined) ?? {}) };
      for (const fn of this.activated) await fn(body);
      return { status: 200, body: {} };
    }
    if (route === "/configure" && method === "POST") {
      this.config = { ...((body["config"] as Record<string, unknown> | undefined) ?? {}) };
      for (const fn of this.configured) await fn(this.config);
      return { status: 200, body: {} };
    }
    if (route === "/deactivate" || route === "/uninstall") return { status: 200, body: {} };
    if (route === "/health") {
      const report = this.healthCheck ? await this.healthCheck() : { status: "ok" };
      return { status: 200, body: { version: this.version, ...report } };
    }
    if (route === "/hooks" && method === "POST") {
      const event: HookEvent = {
        id: String(body["id"]),
        type: String(body["type"]),
        version: Number(body["version"] ?? 1),
        ts: String(body["ts"]),
        user_id: (body["user_id"] as string | null | undefined) ?? null,
        payload: (body["payload"] as Record<string, unknown> | undefined) ?? {},
      };
      for (const fn of [...(this.hooks.get(event.type) ?? []), ...(this.hooks.get("*") ?? [])]) await fn(event);
      return { status: 200, body: { ok: true } };
    }
    if (route.startsWith("/ui/") && method === "GET") {
      const handler = this.pages.get(route.slice(3));
      return handler ? { status: 200, body: await handler(request) } : { status: 404, body: { error: "no such page" } };
    }
    if (route.startsWith("/actions/") && method === "POST") {
      const handler = this.actions.get(route.slice("/actions/".length));
      if (!handler) return { status: 404, body: { error: "no such action" } };
      const result = await handler(request);
      return { status: 200, body: result && typeof result === "object" ? result : { message: String(result ?? "Done.") } };
    }
    if (route.startsWith("/provider/") && method === "POST") {
      const handler = this.operations.get(route.slice("/provider/".length));
      return handler ? { status: 200, body: await handler(request) } : { status: 404, body: { error: "not supported" } };
    }
    if (route === "/recognition/identify" && method === "POST") {
      return this.identify ? { status: 200, body: await this.identify(request) } : { status: 404, body: { error: "not supported" } };
    }
    return { status: 404, body: { error: "not found" } };
  }

  /** Run a small HTTP server (Node's `http` module). */
  serve(port = 8080, host = "0.0.0.0"): Server {
    const server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      let size = 0;
      req.on("data", (chunk: Buffer) => {
        size += chunk.length;
        if (size <= 2_000_000) chunks.push(chunk);
      });
      req.on("end", () => {
        const path = (req.url ?? "/").split("?")[0] ?? "/";
        this.handle(req.method ?? "GET", path, req.headers, Buffer.concat(chunks)).then(({ status, body }) => {
          const raw = JSON.stringify(body);
          res.writeHead(status, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(raw) });
          res.end(raw);
        });
      });
    });
    server.listen(port, host);
    return server;
  }
}
