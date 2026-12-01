// In-memory stand-ins for the Cloudflare pieces the gateway uses: an R2 bucket binding, a Durable Object namespace
// with transactional storage and alarms, the Worker's execution context, and Sonara's callback endpoints. No
// network, no Cloudflare account.

import { GatewayLimiter } from "../src/limiter.js";
import { SonaraClient } from "../src/sonara.js";
import { signCallback, verifyToken } from "../src/token.js";

export const SECRET = "test-gateway-secret-0123456789abcdef";
export const PREVIOUS = "previous-gateway-secret-0123456789ab";
export const LOCATION = "0193a4f0-0000-7000-8000-00000000abcd";

/** An R2 bucket binding: get (with range), head; counts operations. */
export class FakeBucket {
  constructor() {
    this.objects = new Map();
    this.ops = { get: 0, head: 0 };
    this.failing = false;
  }

  put(key, bytes, { contentType = "audio/flac", etag = "abc123" } = {}) {
    this.objects.set(key, { bytes: new Uint8Array(bytes), contentType, etag, uploaded: new Date("2026-11-30T10:00:00Z") });
  }

  meta(key, stored) {
    return {
      key,
      size: stored.bytes.length,
      etag: stored.etag,
      httpEtag: `"${stored.etag}"`,
      uploaded: stored.uploaded,
      httpMetadata: { contentType: stored.contentType },
    };
  }

  async head(key) {
    this.ops.head += 1;
    if (this.failing) throw new Error("R2 unavailable");
    const stored = this.objects.get(key);
    return stored ? this.meta(key, stored) : null;
  }

  async get(key, options = {}) {
    this.ops.get += 1;
    if (this.failing) throw new Error("R2 unavailable");
    const stored = this.objects.get(key);
    if (!stored) return null;
    const offset = options.range?.offset ?? 0;
    const length = options.range?.length ?? stored.bytes.length - offset;
    const slice = stored.bytes.slice(offset, offset + length);
    const chunkSize = 64 * 1024;
    let position = 0;
    const body = new ReadableStream({
      pull(controller) {
        if (position >= slice.length) {
          controller.close();
          return;
        }
        controller.enqueue(slice.slice(position, position + chunkSize));
        position += chunkSize;
      },
    });
    return { ...this.meta(key, stored), range: { offset, length: slice.length }, body };
  }
}

/** Durable Object storage: values are copied in and out (like the real one), plus a single alarm. */
export class FakeStorage {
  constructor() {
    this.data = new Map();
    this.alarm = null;
  }

  async get(key) {
    return this.data.has(key) ? structuredClone(this.data.get(key)) : undefined;
  }

  async put(keyOrEntries, value) {
    if (typeof keyOrEntries === "string") this.data.set(keyOrEntries, structuredClone(value));
    else for (const [k, v] of Object.entries(keyOrEntries)) this.data.set(k, structuredClone(v));
  }

  async delete(keys) {
    for (const k of Array.isArray(keys) ? keys : [keys]) this.data.delete(k);
  }

  async list({ prefix = "" } = {}) {
    const out = new Map();
    for (const [k, v] of [...this.data.entries()].sort(([a], [b]) => a.localeCompare(b))) {
      if (k.startsWith(prefix)) out.set(k, structuredClone(v));
    }
    return out;
  }

  async getAlarm() {
    return this.alarm;
  }

  async setAlarm(at) {
    this.alarm = typeof at === "number" ? at : at.getTime();
  }

  async deleteAlarm() {
    this.alarm = null;
  }
}

/** A Durable Object namespace: one instance per name, created on first use, kept (with its storage). */
export class FakeNamespace {
  constructor(env, { makeSonara } = {}) {
    this.env = env;
    this.makeSonara = makeSonara;
    this.instances = new Map();
    this.storages = new Map();
  }

  idFromName(name) {
    return { name, toString: () => `id:${name}` };
  }

  instance(name) {
    let object = this.instances.get(name);
    if (!object) {
      const storage = this.storages.get(name) ?? new FakeStorage();
      this.storages.set(name, storage);
      const state = { id: this.idFromName(name), storage, blockConcurrencyWhile: async (fn) => fn() };
      object = new GatewayLimiter(state, this.env, { makeSonara: this.makeSonara });
      this.instances.set(name, object);
    }
    return object;
  }

  /** Drop the in-memory instance (an eviction); its storage stays. */
  evict(name) {
    this.instances.delete(name);
  }

  get(id) {
    const object = () => this.instance(id.name);
    return { fetch: (url, init) => object().fetch(new Request(url, init)) };
  }
}

/** The Worker's ExecutionContext: collects waitUntil promises so tests can await them. */
export class FakeContext {
  constructor() {
    this.pending = [];
  }

  waitUntil(promise) {
    this.pending.push(Promise.resolve(promise).catch(() => {}));
  }

  async settled() {
    while (this.pending.length) await Promise.all(this.pending.splice(0));
  }
}

/**
 * Sonara's callback endpoints: checks every signature like Sonara does, answers usage reports and top-ups, and
 * records what it received. `grant(nbytes, body)` decides top-ups.
 */
export class FakeSonara {
  constructor({ secrets = [SECRET], grant = () => 0, status = () => 200 } = {}) {
    this.secrets = secrets;
    this.grant = grant;
    this.status = status;
    this.received = [];
    this.seen = new Map();
  }

  fetch = async (url, init) => {
    const match = /\/api\/v1\/storage\/gateway\/([^/]+)\/(usage|reserve)$/.exec(url);
    if (!match) return new Response("{}", { status: 404 });
    const [, location, kind] = match;
    const timestamp = init.headers["X-Sonara-Gateway-Timestamp"];
    const header = init.headers["X-Sonara-Gateway-Signature"];
    const given = header.split(",").map((p) => p.trim().replace(/^v1=/, ""));
    let valid = false;
    for (const secret of this.secrets) {
      const expected = await signCallback(secret, kind, location, timestamp, init.body);
      if (given.includes(expected)) valid = true;
    }
    if (!valid) return new Response('{"error":"unauthenticated"}', { status: 401 });
    const body = JSON.parse(init.body);
    const status = this.status(kind, body);
    if (status !== 200) return new Response("{}", { status });
    this.received.push({ kind, location, body });
    if (this.seen.has(body.id)) return Response.json(this.seen.get(body.id));
    let answer;
    if (kind === "reserve") {
      const verified = await verifyToken(body.token, this.secrets, { now: Math.floor(Date.now() / 1000), skew: 30 });
      const granted = verified.ok ? this.grant(body.nbytes, body) : 0;
      answer = { granted, budget: null };
    } else {
      answer = { accepted: body.entries.length };
    }
    this.seen.set(body.id, answer);
    return Response.json(answer);
  };

  usage() {
    return this.received.filter((r) => r.kind === "usage").flatMap((r) => r.body.entries);
  }
}

export function makeEnv(overrides = {}, { sonara = new FakeSonara() } = {}) {
  const env = {
    MEDIA: new FakeBucket(),
    GATEWAY_SECRET: SECRET,
    SONARA_URL: "https://sonara.test",
    SONARA_LOCATION_ID: LOCATION,
    KEY_PREFIX: "music/",
    ...overrides,
  };
  if (!("LIMITER" in overrides)) {
    env.LIMITER = new FakeNamespace(env, {
      makeSonara: (options) => new SonaraForTests(options, sonara),
    });
  }
  return { env, sonara };
}

class SonaraForTests extends SonaraClient {
  constructor(options, fake) {
    super({ ...options, fetch: fake.fetch });
  }
}

export function claimsFor(overrides = {}) {
  const now = Math.floor(Date.now() / 1000);
  return {
    v: 1,
    loc: LOCATION,
    k: "music/song.flac",
    u: "user-1",
    d: "device-1",
    sid: "stream-1",
    jti: `jti-${Math.random().toString(36).slice(2)}`,
    iat: now,
    exp: now + 300,
    b: 1_000_000,
    sz: null,
    ct: "audio/flac",
    mt: "audio",
    p: "stream",
    ms: 0,
    top: false,
    ...overrides,
  };
}

export function bytes(n, seed = 7) {
  const out = new Uint8Array(n);
  for (let i = 0; i < n; i += 1) out[i] = (i * 31 + seed) & 0xff;
  return out;
}
