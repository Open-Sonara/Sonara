// The per-user Durable Object: atomic byte budgets per playback token, simultaneous streams, and usage reports.
//
// One instance per user (`idFromName(user id)`), so every request of a user meets the same state, one at a time:
// a lock serializes every change (Durable Objects run one event at a time, but a top-up call to Sonara is an
// await in the middle of a reservation, and the lock keeps that atomic too).
//
// Accounting, per token:
// - A request first *reserves* its range: the bytes of the range not yet counted (`fresh`) must fit in the budget
//   left (budget − counted − reserved by requests still sending). Bytes counted already (a retry, a repeated or
//   overlapping range, seeking back) cost nothing against the budget.
// - When the response ends (finished or cancelled), the request *settles*: the bytes it actually sent become
//   counted; reserved bytes it never sent are handed to another request still sending them, or released.
// - Repeats aren't free forever: all bytes sent for a token, repeats included, stay under `repeatFactor` × budget.
// - A request that doesn't settle within `leaseTtlSeconds` (the Worker was stopped) counts as fully sent.
// - Open-ended ranges are cut at the budget left (the player asks for the rest with the next range); when nothing
//   is left, the gateway asks Sonara to top the budget up (if the token allows it), which reserves more of the
//   user's allowance there.
//
// Usage goes to Sonara in batches (one in flight at a time, retried with the same id until Sonara accepts it).
// After a token expires and its last request settled, a final entry tells Sonara to settle its reservations.

import { readConfig } from "./config.js";
import * as iv from "./intervals.js";
import { SonaraClient } from "./sonara.js";

export const DEFAULTS = Object.freeze({
  skew: 30,
  maxStreamsPerUser: 0,
  idleSeconds: 30,
  repeatFactor: 2,
  maxRequestsPerToken: 2000,
  flushIntervalSeconds: 30,
  leaseTtlSeconds: 900,
  minResponseBytes: 256 * 1024,
  topupTimeoutMs: 5000,
  finalGraceSeconds: 60,
  retryMaxSeconds: 3600,
  batchMaxAgeSeconds: 7 * 86400,
  maxEntriesPerBatch: 500,
});

const PERMANENT = new Set([400, 404, 413, 422]);

const deny = (status, code, extra = {}) => ({ ok: false, status, code, ...extra });

function minPositive(...values) {
  const positive = values.filter((v) => Number.isFinite(v) && v > 0);
  return positive.length ? Math.min(...positive) : 0;
}

export class Limiter {
  /**
   * @param {{ storage: any, sonara?: any, now?: () => number, options?: object, locationId?: string,
   *           randomId?: () => string }} deps  `now` returns milliseconds.
   */
  constructor({ storage, sonara = null, now, options = {}, locationId = "", randomId }) {
    this.storage = storage;
    this.sonara = sonara;
    this.clock = now ?? (() => Date.now());
    this.o = { ...DEFAULTS, ...options };
    this.locationId = locationId;
    this.randomId = randomId ?? (() => crypto.randomUUID());
    /** @type {Map<string, any>} */
    this.tokens = new Map();
    /** @type {Map<string, { lastSeen: number, leases: number }>} */
    this.streams = new Map();
    this.open = {};
    this.batch = null;
    this.chain = Promise.resolve();
  }

  static async load(storage, deps = {}) {
    const limiter = new Limiter({ storage, ...deps });
    const tokens = await storage.list({ prefix: "t:" });
    for (const value of tokens.values()) limiter.tokens.set(value.jti, value);
    limiter.streams = new Map(Object.entries((await storage.get("streams")) ?? {}));
    limiter.open = (await storage.get("open")) ?? {};
    limiter.batch = (await storage.get("batch")) ?? null;
    return limiter;
  }

  /** Run `fn` after every change queued before it (one change at a time). */
  run(fn) {
    const result = this.chain.then(fn, fn);
    this.chain = result.catch(() => {});
    return result;
  }

  nowS(ms = this.clock()) {
    return Math.floor(ms / 1000);
  }

  // --- state ------------------------------------------------------------------------------------------------------

  token(claims) {
    let t = this.tokens.get(claims.jti);
    if (!t) {
      t = {
        jti: claims.jti,
        u: claims.u,
        d: claims.d ?? null,
        sid: claims.sid,
        p: claims.p,
        mt: claims.mt,
        exp: claims.exp,
        top: Boolean(claims.top),
        budget: claims.b,
        covered: [],
        leases: {},
        unique: 0,
        gross: 0,
        grossReserved: 0,
        requests: 0,
        reported: { unique: 0, gross: 0, requests: 0 },
      };
      this.tokens.set(claims.jti, t);
    }
    return t;
  }

  streamKey(t) {
    // A device plays one stream at a time (a preloaded next track or a crossfade is the same device); without a
    // device id, each stream counts on its own.
    return t.d ? `d:${t.d}` : `s:${t.sid}`;
  }

  pruneStreams(nowMs) {
    for (const [key, s] of this.streams) {
      if (s.leases <= 0 && nowMs - s.lastSeen >= this.o.idleSeconds * 1000) this.streams.delete(key);
    }
  }

  reservedOwn(t) {
    return Object.values(t.leases).flatMap((l) => l.own);
  }

  addUsage(t, { final = false } = {}) {
    const du = t.unique - t.reported.unique;
    const dg = t.gross - t.reported.gross;
    const dr = t.requests - t.reported.requests;
    if (!du && !dg && !dr && !final) return;
    const entry = this.open[t.jti] ?? {
      token_id: t.jti,
      user_id: t.u,
      device_id: t.d,
      stream_id: t.sid,
      purpose: t.p,
      media_type: t.mt,
      unique_bytes: 0,
      gross_bytes: 0,
      requests: 0,
      final: false,
      exp: t.exp,
    };
    entry.unique_bytes += du;
    entry.gross_bytes += dg;
    entry.requests += dr;
    if (final) entry.final = true;
    this.open[t.jti] = entry;
    t.reported = { unique: t.unique, gross: t.gross, requests: t.requests };
  }

  async persist(jtis = [], removed = []) {
    const entries = { streams: Object.fromEntries(this.streams), open: this.open };
    for (const jti of jtis) {
      const t = this.tokens.get(jti);
      if (t) entries[`t:${jti}`] = t;
    }
    const keys = Object.keys(entries);
    for (let i = 0; i < keys.length; i += 128) await this.storage.put(Object.fromEntries(keys.slice(i, i + 128).map((k) => [k, entries[k]])));
    if (this.batch) await this.storage.put("batch", this.batch);
    else await this.storage.delete("batch");
    // Durable Object storage takes at most 128 keys per call
    for (let i = 0; i < removed.length; i += 128) await this.storage.delete(removed.slice(i, i + 128).map((jti) => `t:${jti}`));
  }

  nextWake(nowMs) {
    let next = Infinity;
    if (this.batch) next = Math.min(next, this.batch.nextAt);
    else if (Object.keys(this.open).length) next = Math.min(next, nowMs + this.o.flushIntervalSeconds * 1000);
    for (const t of this.tokens.values()) {
      const leases = Object.values(t.leases);
      if (leases.length) for (const l of leases) next = Math.min(next, l.at + this.o.leaseTtlSeconds * 1000);
      else next = Math.min(next, (t.exp + this.o.skew + this.o.finalGraceSeconds) * 1000);
    }
    return next;
  }

  async reschedule(nowMs = this.clock()) {
    const next = this.nextWake(nowMs);
    if (!Number.isFinite(next) || typeof this.storage.setAlarm !== "function") return;
    const at = Math.max(next, nowMs + 1000);
    const current = await this.storage.getAlarm();
    if (current === null || current === undefined || current > at) await this.storage.setAlarm(at);
  }

  // --- requests -----------------------------------------------------------------------------------------------------

  async topUp(t, token, nbytes, { openEnded = false } = {}) {
    if (!t.top || !this.sonara || !token || nbytes <= 0) return 0;
    // open_ended: the player asked for "the rest"; Sonara grants a chunk of it rather than all of it
    const body = { id: this.randomId(), token, nbytes, open_ended: openEnded };
    const res = await this.sonara.post("reserve", body, { timeoutMs: this.o.topupTimeoutMs });
    const granted = res.ok && res.data ? Number(res.data.granted) : 0;
    if (!Number.isSafeInteger(granted) || granted <= 0) return 0;
    t.budget += granted;
    return granted;
  }

  /**
   * Reserve `[start, end]` (inclusive) for one GET. `exact`: the whole range or nothing (a response without
   * Range can't be cut short). Returns `{ ok: true, lease, start, end }` (the range may be shorter) or a refusal
   * `{ ok: false, status, code }`.
   */
  reserve({ claims, token = null, start, end, openEnded = false, exact = false }) {
    return this.run(async () => {
      const nowMs = this.clock();
      if (this.nowS(nowMs) > claims.exp + this.o.skew) return deny(403, "token_expired");
      if (!(Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end >= start)) return deny(416, "range_not_satisfiable");
      const t = this.token(claims);
      if (t.requests >= this.o.maxRequestsPerToken) return deny(429, "too_many_requests", { retryAfter: 60 });
      const key = this.streamKey(t);
      const limit = minPositive(claims.ms, this.o.maxStreamsPerUser);
      this.pruneStreams(nowMs);
      if (limit > 0 && !this.streams.has(key) && this.streams.size >= limit) {
        return deny(429, "too_many_streams", { retryAfter: this.o.idleSeconds });
      }

      let fresh = iv.subtract([[start, end + 1]], iv.union(t.covered, this.reservedOwn(t)));
      const freshBytes = iv.length(fresh);
      const left = () => t.budget - t.unique - iv.length(this.reservedOwn(t));
      let allowance = left();
      if (freshBytes > allowance) {
        const cutInstead = openEnded && !exact && allowance >= Math.min(this.o.minResponseBytes, freshBytes);
        if (!cutInstead) {
          await this.topUp(t, token, freshBytes - Math.max(0, allowance), { openEnded: openEnded && !exact });
          allowance = left();
        }
      }
      if (freshBytes > 0 && allowance <= 0) return this.refuse(t, "budget_exhausted");
      if (freshBytes > allowance) {
        if (exact) return this.refuse(t, "budget_exhausted");
        end = iv.endWithin(start, end + 1, fresh, allowance) - 1;
        if (end < start) return this.refuse(t, "budget_exhausted");
        fresh = iv.intersect(fresh, [[start, end + 1]]);
      }
      // every byte sent for this token, repeats included, stays under repeatFactor × budget
      const grossLeft = t.budget * this.o.repeatFactor - t.gross - t.grossReserved;
      if (grossLeft <= 0) return this.refuse(t, "budget_exhausted");
      if (end - start + 1 > grossLeft) {
        if (exact) return this.refuse(t, "budget_exhausted");
        end = start + grossLeft - 1;
        fresh = iv.intersect(fresh, [[start, end + 1]]);
      }

      const lease = this.randomId();
      t.leases[lease] = { start, end, own: fresh, at: nowMs, key };
      t.grossReserved += end - start + 1;
      t.requests += 1;
      const stream = this.streams.get(key) ?? { lastSeen: nowMs, leases: 0 };
      stream.leases += 1;
      stream.lastSeen = nowMs;
      this.streams.set(key, stream);
      this.addUsage(t);
      await this.persist([t.jti]);
      await this.reschedule(nowMs);
      return { ok: true, lease, start, end, budget: t.budget };
    });
  }

  async refuse(t, code) {
    t.requests += 1; // a refused request still costs a Worker and Durable Object request
    this.addUsage(t);
    await this.persist([t.jti]);
    await this.reschedule();
    return deny(403, code);
  }

  settleLease(t, id, sent, nowMs) {
    const lease = t.leases[id];
    delete t.leases[id];
    const size = lease.end - lease.start + 1;
    const delivered = Math.max(0, Math.min(Number(sent) || 0, size));
    const got = iv.intersect(lease.own, [[lease.start, lease.start + delivered]]);
    let unsent = iv.subtract(lease.own, [[lease.start, lease.start + delivered]]);
    t.covered = iv.union(t.covered, got);
    t.unique += iv.length(got);
    // Bytes this request reserved but didn't send may still be on their way in another request that skipped them
    // as "reserved": that request owns them now, so they're counted when it settles.
    for (const other of Object.values(t.leases)) {
      if (!unsent.length) break;
      const take = iv.intersect(unsent, [[other.start, other.end + 1]]);
      if (take.length) {
        other.own = iv.union(other.own, take);
        unsent = iv.subtract(unsent, take);
      }
    }
    t.gross += delivered;
    t.grossReserved = Math.max(0, t.grossReserved - size);
    const stream = this.streams.get(lease.key);
    if (stream) {
      stream.leases = Math.max(0, stream.leases - 1);
      stream.lastSeen = nowMs;
    }
    this.addUsage(t);
  }

  /** A GET finished or was cancelled after sending `sent` bytes. */
  settle({ jti, lease, sent }) {
    return this.run(async () => {
      const t = this.tokens.get(jti);
      if (!t || !t.leases[lease]) return { ok: true };
      const nowMs = this.clock();
      this.settleLease(t, lease, sent, nowMs);
      await this.persist([jti]);
      await this.reschedule(nowMs);
      return { ok: true };
    });
  }

  /** A HEAD: counted as a request, no bytes, no stream. */
  touch({ claims }) {
    return this.run(async () => {
      if (this.nowS() > claims.exp + this.o.skew) return deny(403, "token_expired");
      const t = this.token(claims);
      if (t.requests >= this.o.maxRequestsPerToken) return deny(429, "too_many_requests", { retryAfter: 60 });
      t.requests += 1;
      this.addUsage(t);
      await this.persist([t.jti]);
      await this.reschedule();
      return { ok: true };
    });
  }

  // --- maintenance and reports -----------------------------------------------------------------------------------

  /** Sweep stale requests, finish expired tokens, and seal the next batch. Returns a batch due for sending. */
  maintain({ force = false } = {}) {
    return this.run(async () => {
      const nowMs = this.clock();
      const nowS = this.nowS(nowMs);
      const changed = [];
      const removed = [];
      for (const t of this.tokens.values()) {
        for (const [id, lease] of Object.entries(t.leases)) {
          if (nowMs - lease.at >= this.o.leaseTtlSeconds * 1000) {
            this.settleLease(t, id, lease.end - lease.start + 1, nowMs); // never heard back: counted as sent
            changed.push(t.jti);
          }
        }
        if (!Object.keys(t.leases).length && nowS > t.exp + this.o.skew + this.o.finalGraceSeconds) {
          this.addUsage(t, { final: true });
          this.tokens.delete(t.jti);
          removed.push(t.jti);
        }
      }
      this.pruneStreams(nowMs);
      if (this.batch && nowMs - this.batch.createdAt > this.o.batchMaxAgeSeconds * 1000) {
        console.error(`usage batch ${this.batch.id} dropped: Sonara didn't accept it for ${this.o.batchMaxAgeSeconds} s`);
        this.batch = null;
      }
      const ids = Object.keys(this.open);
      if (!this.batch && ids.length) {
        const take = ids.slice(0, this.o.maxEntriesPerBatch);
        const entries = take.map((id) => this.open[id]);
        for (const id of take) delete this.open[id];
        const id = this.randomId();
        this.batch = {
          id,
          createdAt: nowMs,
          attempts: 0,
          nextAt: nowMs,
          payload: { id, location_id: this.locationId, sent_at: nowS, entries },
        };
      }
      await this.persist(changed.filter((j) => this.tokens.has(j)), removed);
      return this.batch && (force || this.batch.nextAt <= nowMs) ? this.batch : null;
    });
  }

  afterSend(id, res) {
    return this.run(async () => {
      if (!this.batch || this.batch.id !== id) return;
      const nowMs = this.clock();
      if (res.ok || res.status === 409) {
        this.batch = null;
      } else {
        this.batch.attempts += 1;
        if (PERMANENT.has(res.status) && this.batch.attempts >= 5) {
          console.error(`usage batch ${id} dropped: Sonara refused it (${res.status})`);
          this.batch = null;
        } else {
          const delay = Math.min(5 * 2 ** this.batch.attempts, this.o.retryMaxSeconds);
          this.batch.nextAt = nowMs + delay * 1000;
        }
      }
      await this.persist();
    });
  }

  /** The Durable Object alarm: maintenance, then send the batch that's due (outside the lock), then re-arm. */
  async alarm({ force = false } = {}) {
    const due = await this.maintain({ force });
    if (due && this.sonara) {
      const res = await this.sonara.post("usage", due.payload);
      await this.afterSend(due.id, res);
      // more waiting after a successful send: seal and send it on the next alarm, shortly
    }
    await this.run(() => this.reschedule());
  }

  /** Send what's waiting now (tests and the /flush route). */
  async flush() {
    await this.alarm({ force: true });
    return { ok: true, pending: Boolean(this.batch), open: Object.keys(this.open).length };
  }
}

/** The Durable Object class bound as LIMITER in wrangler.toml. */
export class GatewayLimiter {
  constructor(state, env, { makeSonara } = {}) {
    this.state = state;
    this.env = env;
    this.ready = state.blockConcurrencyWhile(async () => {
      const config = readConfig(env);
      const sonara = config.sonaraUrl && config.secrets.length
        ? (makeSonara ?? ((o) => new SonaraClient(o)))({ baseUrl: config.sonaraUrl, locationId: config.locationId, secrets: config.secrets })
        : null;
      this.limiter = await Limiter.load(state.storage, { sonara, options: config.limits, locationId: config.locationId });
    });
  }

  async fetch(request) {
    await this.ready;
    const { pathname } = new URL(request.url);
    const body = request.method === "POST" ? await request.json() : {};
    let result;
    if (pathname === "/reserve") result = await this.limiter.reserve(body);
    else if (pathname === "/settle") result = await this.limiter.settle(body);
    else if (pathname === "/touch") result = await this.limiter.touch(body);
    else if (pathname === "/flush") result = await this.limiter.flush();
    else return new Response("Not found", { status: 404 });
    return Response.json(result);
  }

  async alarm() {
    await this.ready;
    await this.limiter.alarm();
  }
}
