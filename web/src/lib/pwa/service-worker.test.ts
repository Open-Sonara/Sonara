// @vitest-environment node
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * Phase 34: the real public/sw.js, run against in-memory Cache Storage, IndexedDB and network fakes, for the stream
 * paths: keeping a file while it plays, cancelling on a skip, answering after a 304, staying out of direct streams,
 * playing offline, and keeping accounts apart.
 */

const ORIGIN = "https://sonara.test";
const ACCOUNT = "0193b0c2-0000-7000-8000-00000000000a";
const OTHER = "0193b0c2-0000-7000-8000-00000000000b";
const TRACK = "01a21e5e-def3-7021-9082-06f69c010001";
const KEY = "0123456789abcdef0123456789abcdef.00000000000000a1.opus-128-48000-2-1a2b3c4d";
const NEW_KEY = "0123456789abcdef0123456789abcdef.00000000000000b2.opus-128-48000-2-1a2b3c4d";
const STREAM = `${ORIGIN}/api/v1/tracks/${TRACK}/stream?formats=opus`;

const swLib = createRequire(import.meta.url)("../../../public/sw-lib.js") as Record<string, unknown>;
const swSource = readFileSync(fileURLToPath(new URL("../../../public/sw.js", import.meta.url)), "utf8");

// ----- fakes -----------------------------------------------------------------------------------------------------

type Rows = Map<unknown, unknown>;

function fakeIndexedDB() {
  const dbs = new Map<string, Map<string, { keyPath: string; rows: Rows }>>();
  const later = (fn: () => void) => setTimeout(fn, 0);
  return {
    dbs,
    open(name: string) {
      const req: { result: unknown; onupgradeneeded: (() => void) | null; onsuccess: (() => void) | null; onerror: (() => void) | null } = {
        result: null,
        onupgradeneeded: null,
        onsuccess: null,
        onerror: null,
      };
      later(() => {
        let stores = dbs.get(name);
        const fresh = !stores;
        if (!stores) {
          stores = new Map();
          dbs.set(name, stores);
        }
        const s = stores;
        req.result = {
          objectStoreNames: { contains: (n: string) => s.has(n) },
          createObjectStore: (n: string, opts: { keyPath: string }) => s.set(n, { keyPath: opts.keyPath, rows: new Map() }),
          transaction: (n: string) => {
            const store = s.get(n)!;
            const tx: Record<string, unknown> = { oncomplete: null, onerror: null, onabort: null };
            tx.objectStore = () => ({
              getAll: () => ({ result: [...store.rows.values()].map((v) => structuredClone(v)) }),
              get: (k: unknown) => ({ result: structuredClone(store.rows.get(k)) }),
              put: (v: Record<string, unknown>) => {
                store.rows.set(v[store.keyPath], structuredClone(v));
                return { result: v[store.keyPath] };
              },
              delete: (k: unknown) => {
                store.rows.delete(k);
                return { result: undefined };
              },
            });
            later(() => (tx.oncomplete as (() => void) | null)?.());
            return tx;
          },
          close: () => undefined,
          onversionchange: null,
        };
        if (fresh) req.onupgradeneeded?.();
        req.onsuccess?.();
      });
      return req;
    },
  };
}

function fakeCaches() {
  const stores = new Map<string, Map<string, Response>>();
  const norm = (k: string | Request) => new URL(typeof k === "string" ? k : k.url, ORIGIN).toString();
  const cacheFor = (map: Map<string, Response>) => ({
    match: async (k: string | Request) => map.get(norm(k))?.clone(),
    put: async (k: string | Request, r: Response) => void map.set(norm(k), r),
    delete: async (k: string | Request) => map.delete(norm(k)),
    keys: async () => [...map.keys()].map((u) => new Request(u)),
  });
  return {
    stores,
    open: async (n: string) => {
      if (!stores.has(n)) stores.set(n, new Map());
      return cacheFor(stores.get(n)!);
    },
    has: async (n: string) => stores.has(n),
    delete: async (n: string) => stores.delete(n),
    keys: async () => [...stores.keys()],
    paths: (n: string) => [...(stores.get(n)?.keys() ?? [])].map((u) => new URL(u).pathname),
  };
}

/** A same-origin response as fetch() gives it ("basic"); constructed Responses say "default". */
function basic(body: BodyInit | null, init: ResponseInit): Response {
  const r = new Response(body, init);
  Object.defineProperty(r, "type", { value: "basic" });
  return r;
}

/** An upstream body that counts how many chunks were pulled and whether it was cancelled. */
function countedBody(bytes: Uint8Array, chunk = 4) {
  const state = { pulled: 0, cancelled: false };
  let offset = 0;
  const stream = new ReadableStream<Uint8Array>(
    {
      pull(controller) {
        if (offset >= bytes.length) return controller.close();
        state.pulled += 1;
        controller.enqueue(bytes.slice(offset, offset + chunk));
        offset += chunk;
      },
      cancel() {
        state.cancelled = true;
      },
    },
    { highWaterMark: 0 },
  );
  return { stream, state };
}

const FILE = new Uint8Array(Array.from({ length: 40 }, (_, i) => i));

interface Harness {
  caches: ReturnType<typeof fakeCaches>;
  idb: ReturnType<typeof fakeIndexedDB>;
  network: ReturnType<typeof vi.fn>;
  navigator: { onLine: boolean; storage: { estimate: () => Promise<{ quota: number; usage: number }> }; connection?: { type?: string; saveData?: boolean } };
  posted: unknown[];
  message(data: unknown): Promise<void>;
  fetch(url: string, headers?: Record<string, string>): Promise<{ response: Response | null; settled: Promise<unknown> }>;
}

function startWorker(): Harness {
  const caches = fakeCaches();
  const idb = fakeIndexedDB();
  const handlers: Record<string, (event: unknown) => void> = {};
  const posted: unknown[] = [];
  const nav: Harness["navigator"] = { onLine: true, storage: { estimate: async () => ({ quota: 50e9, usage: 1e6 }) } };
  const network = vi.fn<(request: Request) => Promise<Response>>();
  const self = {
    location: { origin: ORIGIN },
    navigator: nav,
    SONARA_SW_VERSION: "test",
    addEventListener: (type: string, fn: (event: unknown) => void) => {
      handlers[type] = fn;
    },
    clients: { matchAll: async () => [{ postMessage: (m: unknown) => posted.push(m) }], claim: async () => undefined },
    skipWaiting: () => undefined,
  };
  const run = new Function("self", "caches", "indexedDB", "fetch", "importScripts", "SonaraSW", swSource);
  run(self, caches, idb, (r: Request) => network(r), () => undefined, swLib);
  return {
    caches,
    idb,
    network,
    navigator: nav,
    posted,
    async message(data) {
      const waits: Promise<unknown>[] = [];
      handlers.message({ data, waitUntil: (p: Promise<unknown>) => waits.push(p) });
      await Promise.all(waits);
    },
    async fetch(url, headers = {}) {
      const waits: Promise<unknown>[] = [];
      let responded: Promise<Response> | null = null;
      handlers.fetch({
        request: new Request(url, { headers }),
        respondWith: (p: Promise<Response>) => {
          responded = Promise.resolve(p);
        },
        waitUntil: (p: Promise<unknown>) => waits.push(p),
      });
      const response = responded ? await responded : null;
      return { response, settled: Promise.all(waits) };
    },
  };
}

const configure = (h: Harness, account: string | null, config: Record<string, unknown> = {}, protectedIds: string[] = []) =>
  h.message({ type: "STREAM_CACHE_CONFIG", account, config: { enabled: true, ...config }, protectedIds });

/** The server: a 304 when If-None-Match names `current`, else the file (206 for a Range from 0, 200 without). */
function serve(h: Harness, current = KEY, file = FILE) {
  h.network.mockImplementation(async (request: Request) => {
    const tags = request.headers.get("If-None-Match") ?? "";
    if (tags.includes(`"${current}"`)) return basic(null, { status: 304, headers: { ETag: `"${current}"` } });
    const range = request.headers.get("Range");
    const headers: Record<string, string> = { "Content-Type": "audio/ogg", "Content-Length": String(file.length), ETag: `"${current}"`, "X-Sonara-Media-Key": current };
    if (range === "bytes=0-") return basic(file.slice(), { status: 206, headers: { ...headers, "Content-Range": `bytes 0-${file.length - 1}/${file.length}` } });
    if (range) {
      const start = Number(/bytes=(\d+)-/.exec(range)![1]);
      return basic(file.slice(start), { status: 206, headers: { ...headers, "Content-Length": String(file.length - start), "Content-Range": `bytes ${start}-${file.length - 1}/${file.length}` } });
    }
    return basic(file.slice(), { status: 200, headers });
  });
}

const cacheName = `sonara-stream-v1-${ACCOUNT}`;
const entryPath = `/__stream/${TRACK}/${KEY}`;
const records = (h: Harness) => [...(h.idb.dbs.get("sonara-stream")?.get("entries")?.rows.values() ?? [])] as { key: string; account: string; hits: number; size: number }[];

describe("service worker: the streaming cache", () => {
  let h: Harness;
  beforeEach(async () => {
    h = startWorker();
    serve(h);
  });

  it("stays out of streams while the cache is off and nothing is saved", async () => {
    await configure(h, ACCOUNT, { enabled: false });
    const { response } = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect(response).toBeNull();
    expect(h.network).not.toHaveBeenCalled();
  });

  it("keeps a whole file once the player has read it all, then answers from it after a 304", async () => {
    await configure(h, ACCOUNT);
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect(first.response!.status).toBe(206);
    // The server's request: same origin, redirects not followed, no conditions (nothing held yet).
    const sent = h.network.mock.calls[0][0] as Request;
    expect(sent.redirect).toBe("manual");
    expect(sent.headers.get("Range")).toBe("bytes=0-");
    expect(sent.headers.get("If-None-Match")).toBeNull();
    expect(new Uint8Array(await first.response!.arrayBuffer())).toEqual(FILE);
    await first.settled;
    expect(h.caches.paths(cacheName)).toEqual([entryPath]);
    expect(records(h)).toMatchObject([{ key: entryPath, account: ACCOUNT, size: FILE.length, hits: 1 }]);
    expect(h.posted).toContainEqual({ type: "STREAM_CACHE_CHANGED" });

    // Played again, from the middle: the server confirms the key (304) and the slice comes from the kept file.
    const again = await h.fetch(STREAM, { Range: "bytes=10-19" });
    const conditional = h.network.mock.calls[1][0] as Request;
    expect(conditional.headers.get("If-None-Match")).toBe(`"${KEY}"`);
    expect(conditional.headers.get("Range")).toBe("bytes=10-19");
    expect(again.response!.status).toBe(206);
    expect(again.response!.headers.get("Content-Range")).toBe(`bytes 10-19/${FILE.length}`);
    expect([...new Uint8Array(await again.response!.arrayBuffer())]).toEqual([10, 11, 12, 13, 14, 15, 16, 17, 18, 19]);
    await again.settled;
    expect(records(h)[0].hits).toBe(2);
  });

  it("drops the download and keeps nothing when the player cancels (a skip)", async () => {
    const upstream = countedBody(FILE);
    h.network.mockResolvedValueOnce(
      basic(upstream.stream, { status: 206, headers: { "Content-Type": "audio/ogg", "Content-Length": "40", "Content-Range": "bytes 0-39/40", "X-Sonara-Media-Key": KEY } }),
    );
    await configure(h, ACCOUNT);
    const { response, settled } = await h.fetch(STREAM, { Range: "bytes=0-" });
    const reader = response!.body!.getReader();
    await reader.read();
    await reader.cancel();
    await settled;
    expect(upstream.state.cancelled).toBe(true);
    // Pulled only as fast as the player read: no transfer after the skip.
    expect(upstream.state.pulled).toBeLessThanOrEqual(2);
    expect(h.caches.paths(cacheName)).toEqual([]);
    expect(records(h)).toEqual([]);
  });

  it("keeps nothing from a part of the file or a response without a media key", async () => {
    await configure(h, ACCOUNT);
    const part = await h.fetch(STREAM, { Range: "bytes=8-" });
    await part.response!.arrayBuffer();
    await part.settled;
    h.network.mockResolvedValueOnce(basic(FILE.slice(), { status: 200, headers: { "Content-Type": "audio/ogg", "Content-Length": "40" } }));
    const unkeyed = await h.fetch(STREAM);
    await unkeyed.response!.arrayBuffer();
    await unkeyed.settled;
    expect(h.caches.paths(cacheName)).toEqual([]);
  });

  it("sends direct streams back to the browser and leaves them alone for a while", async () => {
    await configure(h, ACCOUNT);
    h.network.mockResolvedValueOnce({ type: "opaqueredirect", status: 0, headers: new Headers() } as Response);
    const { response } = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect(response!.status).toBe(307);
    expect(response!.headers.get("Location")).toBe(`${STREAM}&sw=bypass`);
    // The browser's own request with the marker, and later requests for the track, aren't touched.
    expect((await h.fetch(`${STREAM}&sw=bypass`, { Range: "bytes=0-" })).response).toBeNull();
    expect((await h.fetch(STREAM, { Range: "bytes=0-" })).response).toBeNull();
    expect(h.network).toHaveBeenCalledTimes(1);
  });

  it("never touches offline downloads", async () => {
    await configure(h, ACCOUNT);
    expect((await h.fetch(`${STREAM}&purpose=offline&proxy=1`)).response).toBeNull();
  });

  it("plays a kept file without a connection, and a newer file replaces an older one", async () => {
    await configure(h, ACCOUNT);
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    await first.response!.arrayBuffer();
    await first.settled;

    h.navigator.onLine = false;
    const offline = await h.fetch(STREAM, { Range: "bytes=0-3" });
    expect(offline.response!.status).toBe(206);
    expect([...new Uint8Array(await offline.response!.arrayBuffer())]).toEqual([0, 1, 2, 3]);

    // Back online, the file changed on the server: the fresh file plays and replaces the old one.
    h.navigator.onLine = true;
    serve(h, NEW_KEY);
    const fresh = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect((h.network.mock.calls.at(-1)![0] as Request).headers.get("If-None-Match")).toBe(`"${KEY}"`);
    await fresh.response!.arrayBuffer();
    await fresh.settled;
    expect(h.caches.paths(cacheName)).toEqual([`/__stream/${TRACK}/${NEW_KEY}`]);
  });

  it("serves a kept file when the network fails", async () => {
    await configure(h, ACCOUNT);
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    await first.response!.arrayBuffer();
    await first.settled;
    h.network.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const { response } = await h.fetch(STREAM, { Range: "bytes=0-1" });
    expect([...new Uint8Array(await response!.arrayBuffer())]).toEqual([0, 1]);
  });

  it("keeps accounts apart: another account neither sees nor keeps the first one's files", async () => {
    await configure(h, ACCOUNT);
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    await first.response!.arrayBuffer();
    await first.settled;
    expect(h.caches.stores.has(cacheName)).toBe(true);

    await configure(h, OTHER);
    // The first account's cache and records went with the switch.
    expect(h.caches.stores.has(cacheName)).toBe(false);
    expect(records(h)).toEqual([]);
    const second = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect((h.network.mock.calls.at(-1)![0] as Request).headers.get("If-None-Match")).toBeNull();
    await second.response!.arrayBuffer();
    await second.settled;
    expect(h.caches.paths(`sonara-stream-v1-${OTHER}`)).toEqual([entryPath]);

    // Signed out: nothing is read or written, and everything kept goes.
    await configure(h, null);
    expect([...h.caches.stores.keys()].filter((n) => n.startsWith("sonara-stream-v1-"))).toEqual([]);
    const none = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect(none.response).toBeNull();
  });

  it("applies the limits after keeping a file, and turning it off empties it", async () => {
    await configure(h, ACCOUNT, { maxMb: 64 });
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    await first.response!.arrayBuffer();
    await first.settled;
    expect(h.caches.paths(cacheName)).toEqual([entryPath]);
    // Only protected tracks, and this one isn't: it goes when the settings change.
    await configure(h, ACCOUNT, { keep: "protected" });
    expect(h.caches.paths(cacheName)).toEqual([]);
    expect(records(h)).toEqual([]);
  });

  it("doesn't keep files on a metered connection when told not to", async () => {
    h.navigator.connection = { type: "cellular" };
    await configure(h, ACCOUNT);
    const first = await h.fetch(STREAM, { Range: "bytes=0-" });
    await first.response!.arrayBuffer();
    await first.settled;
    expect(h.caches.paths(cacheName)).toEqual([]);
  });
});

describe("service worker: offline copies", () => {
  it("plays a saved copy after the server confirms its key, instead of downloading it again", async () => {
    const h = startWorker();
    serve(h);
    const offline = await h.caches.open("sonara-offline-v1");
    await offline.put(`/__offline/track/${TRACK}`, new Response(FILE.slice(), { headers: { "Content-Type": "audio/ogg", "Content-Length": "40", "X-Sonara-Media-Key": KEY } }));
    await h.message({ type: "OFFLINE_CHANGED" });
    // The streaming cache is off: only the offline copy counts.
    await configure(h, ACCOUNT, { enabled: false });
    const { response } = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect((h.network.mock.calls[0][0] as Request).headers.get("If-None-Match")).toBe(`"${KEY}"`);
    expect(response!.headers.get("X-Sonara-Offline")).toBe("1");
    expect(new Uint8Array(await response!.arrayBuffer())).toEqual(FILE);
  });

  it("streams from the server when the copy is of another version", async () => {
    const h = startWorker();
    serve(h, NEW_KEY);
    const offline = await h.caches.open("sonara-offline-v1");
    await offline.put(`/__offline/track/${TRACK}`, new Response(FILE.slice(0, 4), { headers: { "Content-Type": "audio/ogg", "X-Sonara-Media-Key": KEY } }));
    await h.message({ type: "OFFLINE_CHANGED" });
    const { response } = await h.fetch(STREAM, { Range: "bytes=0-" });
    expect(response!.headers.get("X-Sonara-Offline")).toBeNull();
    expect(new Uint8Array(await response!.arrayBuffer())).toEqual(FILE);
  });
});

describe("service worker: the pages for people without an account", () => {
  it.each(["/blend-guest", "/shared"])("never answers %s or keeps it: a navigation's address holds the link's token", async (path) => {
    const PAGE = `${ORIGIN}${path}`;
    const h = startWorker();
    h.network.mockImplementation(async () => basic("<html>", { status: 200 }));
    for (const url of [`${PAGE}#a-token`, PAGE, `${PAGE}/`, `${PAGE}?_rsc=1`]) {
      expect((await h.fetch(url, { RSC: "1" })).response).toBeNull();
    }
    expect(h.network).not.toHaveBeenCalled();
    expect([...h.caches.stores.keys()].filter((name) => name.startsWith("sonara-pages-"))).toEqual([]);
    // the same request for a page of the app is kept, so the test above means something
    expect((await h.fetch(`${ORIGIN}/blends`, { RSC: "1" })).response?.status).toBe(200);
    await vi.waitFor(() => expect(h.caches.paths("sonara-pages-test")).toEqual(["/blends"]));
  });

  it("leaves their API and the signed covers to the browser", async () => {
    const h = startWorker();
    for (const path of ["/api/v1/public/insights/link", "/api/v1/public/insights/link/card.png", "/api/v1/public/blends/me", "/api/v1/public/artwork/1?sig=x"]) {
      expect((await h.fetch(`${ORIGIN}${path}`)).response).toBeNull();
    }
    expect(h.network).not.toHaveBeenCalled();
  });
});
