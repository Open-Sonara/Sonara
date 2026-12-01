/*
 * Helpers shared by the service worker (sw.js) and the unit tests. Plain JavaScript on purpose: the
 * service worker loads it with importScripts, and Node loads it as CommonJS.
 */
(function (root) {
  "use strict";

  var OFFLINE_CACHE = "sonara-offline-v1";

  /** Track id of a stream request (/api/v1/tracks/{id}/stream), or null. */
  function streamTrackId(pathname) {
    var m = /^\/api\/v1\/tracks\/([0-9a-fA-F-]{36})\/stream\/?$/.exec(pathname);
    return m ? m[1].toLowerCase() : null;
  }

  /** The Cache Storage key a track's offline copy is stored under. */
  function offlineTrackKey(trackId) {
    return "/__offline/track/" + String(trackId).toLowerCase();
  }

  /**
   * Parses a single-range "bytes=…" header against a body of `size` bytes.
   * Returns null without a header, { start, end } (inclusive) for a satisfiable range,
   * or "unsatisfiable". Multiple ranges aren't supported (the first is used).
   */
  function parseRange(header, size) {
    if (!header) return null;
    var m = /^bytes=\s*(\d*)\s*-\s*(\d*)/i.exec(String(header).trim());
    if (!m || (m[1] === "" && m[2] === "")) return "unsatisfiable";
    var start;
    var end;
    if (m[1] === "") {
      // A suffix range: the last N bytes.
      var suffix = parseInt(m[2], 10);
      if (!(suffix > 0)) return "unsatisfiable";
      start = Math.max(0, size - suffix);
      end = size - 1;
    } else {
      start = parseInt(m[1], 10);
      end = m[2] === "" ? size - 1 : Math.min(parseInt(m[2], 10), size - 1);
    }
    if (start >= size || start > end) return "unsatisfiable";
    return { start: start, end: end };
  }

  /**
   * Answers a request from a cached full response: the whole body (200) without a Range header,
   * the requested slice (206) with one, or 416 when the range can't be satisfied. `mediaKey` (Phase 34), when
   * known, is sent back as the ETag and in X-Sonara-Media-Key, as the server would.
   */
  function rangeResponse(cached, rangeHeader, mediaKey) {
    var type = cached.headers.get("Content-Type") || "application/octet-stream";
    var key = mediaKey || cached.headers.get("X-Sonara-Media-Key");
    var tagged = function (headers) {
      if (key && parseMediaKey(key)) {
        headers.ETag = '"' + key + '"';
        headers["X-Sonara-Media-Key"] = key;
      }
      return headers;
    };
    return cached.blob().then(function (blob) {
      var size = blob.size;
      var range = parseRange(rangeHeader, size);
      if (range === null) {
        return new Response(blob, {
          status: 200,
          headers: tagged({ "Content-Type": type, "Content-Length": String(size), "Accept-Ranges": "bytes", "X-Sonara-Offline": "1" }),
        });
      }
      if (range === "unsatisfiable") {
        return new Response(null, { status: 416, headers: { "Content-Range": "bytes */" + size, "X-Sonara-Offline": "1" } });
      }
      var part = blob.slice(range.start, range.end + 1, type);
      return new Response(part, {
        status: 206,
        headers: tagged({
          "Content-Type": type,
          "Content-Length": String(range.end - range.start + 1),
          "Content-Range": "bytes " + range.start + "-" + range.end + "/" + size,
          "Accept-Ranges": "bytes",
          "X-Sonara-Offline": "1",
        }),
      });
    });
  }

  /**
   * Track ids that have an offline copy, from the offline cache's request URLs (``/__offline/track/<id>``). Stream
   * requests for other tracks go straight to the network: the worker has nothing to answer them with, and staying out
   * keeps the browser's own handling, such as following a redirect to a direct stream from storage (Phase 31), which
   * a worker's fetch can't do for a ranged request.
   */
  function offlineIdsFrom(urls) {
    var ids = new Set();
    for (var i = 0; i < urls.length; i++) {
      var m = /\/__offline\/track\/([0-9a-fA-F-]{36})$/.exec(String(urls[i]));
      if (m) ids.add(m[1].toLowerCase());
    }
    return ids;
  }

  // ---------------------------------------------------------------------------------------------------------------
  // Phase 34: the streaming cache. Whole files of tracks played on this device, per account, in their own Cache
  // Storage ("sonara-stream-v1-<account>") under keys made from the media key, never the request URL. The worker's
  // records (size, saved, last played, plays) are in IndexedDB "sonara-stream". Everything below is pure, so the unit
  // tests can cover it; sw.js does the I/O.

  var STREAM_CACHE_PREFIX = "sonara-stream-v1-";
  var STREAM_DB = "sonara-stream";
  /** The query parameter that sends a stream request past the worker (rule: a redirect to storage is the browser's). */
  var BYPASS_PARAM = "sw";
  var BYPASS_VALUE = "bypass";
  /** Files larger than this are never kept (the worker holds a file in memory while it streams it). */
  var MAX_STREAM_ENTRY_BYTES = 80 * 1024 * 1024;
  /** How long a track that answered with a redirect to storage is left to the browser. */
  var DIRECT_MEMORY_MS = 60 * 60 * 1000;
  var MB = 1024 * 1024;
  var DAY_MS = 24 * 60 * 60 * 1000;

  var DEFAULT_STREAM_CONFIG = {
    enabled: false,
    maxMb: 1024,
    maxAgeDays: 0,
    minFreeMb: 512,
    policy: "lru",
    keep: "all",
    quality: "any",
    wifiOnly: false,
    avoidMetered: true,
    favorites: true,
    playlists: [],
  };

  function clampInt(v, min, max, fallback) {
    if (typeof v !== "number" || !isFinite(v)) return fallback;
    return Math.min(max, Math.max(min, Math.round(v)));
  }

  /** A valid configuration from whatever the page sent (defaults for anything missing or wrong). */
  function normalizeStreamConfig(raw) {
    var c = raw && typeof raw === "object" ? raw : {};
    var d = DEFAULT_STREAM_CONFIG;
    var playlists = Array.isArray(c.playlists)
      ? c.playlists
          .filter(function (id) {
            return typeof id === "string" && /^[0-9a-fA-F-]{36}$/.test(id);
          })
          .map(function (id) {
            return id.toLowerCase();
          })
          .filter(function (id, i, list) {
            return list.indexOf(id) === i;
          })
          .slice(0, 100)
      : [];
    return {
      enabled: c.enabled === true,
      maxMb: clampInt(c.maxMb, 64, 102400, d.maxMb),
      maxAgeDays: clampInt(c.maxAgeDays, 0, 3650, d.maxAgeDays),
      minFreeMb: clampInt(c.minFreeMb, 0, 102400, d.minFreeMb),
      policy: c.policy === "frequent" || c.policy === "recent" ? c.policy : "lru",
      keep: c.keep === "protected" ? "protected" : "all",
      quality: c.quality === "compressed" ? "compressed" : "any",
      wifiOnly: c.wifiOnly === true,
      avoidMetered: c.avoidMetered !== false,
      favorites: c.favorites !== false,
      playlists: playlists,
    };
  }

  /** The Cache Storage name for an account's streaming cache, or null for anything that isn't an account id. */
  function streamCacheName(account) {
    var id = typeof account === "string" ? account : "";
    return /^[0-9a-zA-Z-]{1,64}$/.test(id) ? STREAM_CACHE_PREFIX + id.toLowerCase() : null;
  }

  function isStreamCacheName(name) {
    return String(name).indexOf(STREAM_CACHE_PREFIX) === 0;
  }

  /**
   * A media key (`<audio file id, 32 hex>.<content version, 16 hex>.<encoding>`) split into its parts, or null. The
   * source (the first two parts) changes when the file's content changes; same source + same encoding = same bytes.
   */
  function parseMediaKey(key) {
    var m = /^([0-9a-fA-F]{32})\.([0-9a-fA-F]{16})\.([0-9A-Za-z][0-9A-Za-z-]{0,63})$/.exec(typeof key === "string" ? key.trim() : "");
    return m ? { key: m[0], audio: m[1], version: m[2], encoding: m[3], source: m[1] + "." + m[2] } : null;
  }

  function mediaSource(key) {
    var parsed = parseMediaKey(key);
    return parsed ? parsed.source : null;
  }

  /** The synthetic Cache Storage key of a kept file: `/__stream/<track id>/<media key>`. */
  function streamEntryKey(trackId, mediaKey) {
    return "/__stream/" + String(trackId).toLowerCase() + "/" + mediaKey;
  }

  /** `bytes 0-99/100` → { start, end, size } (size null for `*`), or null. */
  function parseContentRange(header) {
    var m = /^bytes\s+(\d+)-(\d+)\/(\d+|\*)$/i.exec(String(header || "").trim());
    if (!m) return null;
    var start = parseInt(m[1], 10);
    var end = parseInt(m[2], 10);
    var size = m[3] === "*" ? null : parseInt(m[3], 10);
    if (end < start || (size !== null && end >= size)) return null;
    return { start: start, end: end, size: size };
  }

  /**
   * The file's size when a response carries the whole file: a 200 (its Content-Length, or -1 when it has none), or a
   * 206 whose range starts at byte 0 and ends at the last byte (`bytes 0-(N-1)/N`). Null for anything else.
   */
  function wholeFileSize(status, contentRange, contentLength) {
    if (status === 200) {
      var text = String(contentLength == null ? "" : contentLength).trim();
      return /^\d+$/.test(text) ? parseInt(text, 10) : -1;
    }
    if (status === 206) {
      var r = parseContentRange(contentRange);
      if (r && r.start === 0 && r.size !== null && r.end === r.size - 1) return r.size;
    }
    return null;
  }

  /** An If-None-Match header listing these media keys as strong entity tags (`"k1", "k2"`); "" without valid keys. */
  function ifNoneMatch(keys) {
    var seen = [];
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (parseMediaKey(k) && seen.indexOf(k) < 0) seen.push(k);
    }
    return seen
      .map(function (k) {
        return '"' + k + '"';
      })
      .join(", ");
  }

  /** The key in an ETag header (`"k"` or `W/"k"`), or null. */
  function etagKey(etag) {
    var m = /^(?:W\/)?"([^"]*)"$/.exec(String(etag || "").trim());
    return m ? m[1] : null;
  }

  /** The candidate (an offline copy or a kept file) a 304's ETag names, or null. */
  function matchingCandidate(candidates, etag) {
    var key = etagKey(etag);
    if (!key) return null;
    for (var i = 0; i < candidates.length; i++) if (candidates[i].mediaKey === key) return candidates[i];
    return null;
  }

  /** What to play with no answer from the server: the offline copy first, then the most recently kept file. */
  function bestCandidate(candidates) {
    var best = null;
    for (var i = 0; i < candidates.length; i++) {
      var c = candidates[i];
      if (c.kind === "offline") return c;
      if (!best || (c.savedAt || 0) > (best.savedAt || 0)) best = c;
    }
    return best;
  }

  /** Lossless files (FLAC, WAV, AIFF, ALAC), from the Content-Type or the media key's encoding. */
  function isLossless(contentType, mediaKey) {
    if (/(flac|wav|wave|aiff|aif)\b/i.test(String(contentType || ""))) return true;
    var parsed = parseMediaKey(mediaKey);
    return Boolean(parsed && /^(flac|wav|aiff|alac)(-|$)/i.test(parsed.encoding));
  }

  /**
   * Whether the connection allows keeping files. Only what the browser reports counts (`navigator.connection`, mostly
   * Chromium on Android): without a report, nothing is held back.
   */
  function connectionAllows(config, connection) {
    if (!connection) return true;
    var type = typeof connection.type === "string" ? connection.type : "";
    if (config.avoidMetered && (connection.saveData === true || type === "cellular")) return false;
    if (config.wifiOnly && type && type !== "unknown" && type !== "wifi" && type !== "ethernet") return false;
    return true;
  }

  /** Space this site may still use, from navigator.storage.estimate() (quota − usage), or null when unknown. */
  function freeBytes(estimate) {
    if (!estimate || typeof estimate.quota !== "number" || typeof estimate.usage !== "number") return null;
    return Math.max(0, estimate.quota - estimate.usage);
  }

  /**
   * Why a file shouldn't be kept (a short reason), or null to keep it. `facts`: account, purpose, connection, free
   * (bytes or null), size (bytes, -1 unknown), contentType, mediaKey, trackId, protectedIds (a Set).
   */
  function storeDecision(config, facts) {
    if (!config || !config.enabled) return "disabled";
    if (!streamCacheName(facts.account)) return "no-account";
    if (facts.purpose === "offline" || facts.purpose === "sync") return "purpose";
    if (!connectionAllows(config, facts.connection)) return "network";
    if (!parseMediaKey(facts.mediaKey)) return "no-key";
    var size = typeof facts.size === "number" ? facts.size : -1;
    if (size > MAX_STREAM_ENTRY_BYTES || size > config.maxMb * MB) return "too-large";
    if (config.quality === "compressed" && isLossless(facts.contentType, facts.mediaKey)) return "lossless";
    var prot = facts.protectedIds;
    if (config.keep === "protected" && !(prot && prot.has(String(facts.trackId).toLowerCase()))) return "not-protected";
    if (config.minFreeMb > 0 && typeof facts.free === "number" && facts.free - Math.max(0, size) < config.minFreeMb * MB) return "low-space";
    return null;
  }

  /** Entries in the order they go: `lru` least recently played, `frequent` fewest plays, `recent` oldest saved. */
  function evictionOrder(entries, policy) {
    var last = function (e) {
      return e.lastAccess || e.savedAt || 0;
    };
    return entries.slice().sort(function (a, b) {
      if (policy === "frequent") return (a.hits || 0) - (b.hits || 0) || last(a) - last(b);
      if (policy === "recent") return (a.savedAt || 0) - (b.savedAt || 0) || last(a) - last(b);
      return last(a) - last(b) || (a.savedAt || 0) - (b.savedAt || 0);
    });
  }

  /**
   * The kept files to delete (their cache keys). In this order:
   * - everything when the cache is off;
   * - lossless files when only compressed ones are kept;
   * - files of unprotected tracks when only protected tracks are kept, or not played for longer than the maximum age;
   * - then, by the eviction policy, unprotected files first and protected ones last, until the total fits the
   *   maximum size and the free space (opts.free, bytes or null) is back above the minimum.
   * opts: { now, protectedIds (a Set of track ids), free }.
   */
  function evictionPlan(entries, config, opts) {
    var o = opts || {};
    var now = typeof o.now === "number" ? o.now : Date.now();
    var prot = o.protectedIds || new Set();
    var free = typeof o.free === "number" ? o.free : null;
    var removed = {};
    var plan = [];
    var freed = 0;
    var drop = function (e) {
      if (removed[e.key]) return;
      removed[e.key] = true;
      plan.push(e.key);
      freed += e.size || 0;
    };
    var isProtected = function (e) {
      return prot.has(String(e.trackId).toLowerCase());
    };
    var maxAge = config.maxAgeDays > 0 ? config.maxAgeDays * DAY_MS : 0;
    entries.forEach(function (e) {
      if (!config.enabled) return drop(e);
      if (config.quality === "compressed" && isLossless(e.type, e.mediaKey)) return drop(e);
      if (isProtected(e)) return;
      if (config.keep === "protected") return drop(e);
      if (maxAge && now - (e.lastAccess || e.savedAt || 0) > maxAge) return drop(e);
    });
    var rest = entries.filter(function (e) {
      return !removed[e.key];
    });
    var total = rest.reduce(function (sum, e) {
      return sum + (e.size || 0);
    }, 0);
    var need = Math.max(0, total - config.maxMb * MB);
    if (free !== null && config.minFreeMb > 0) need = Math.max(need, config.minFreeMb * MB - (free + freed));
    if (need > 0) {
      var order = evictionOrder(
        rest.filter(function (e) {
          return !isProtected(e);
        }),
        config.policy,
      ).concat(evictionOrder(rest.filter(isProtected), config.policy));
      for (var i = 0; i < order.length && need > 0; i++) {
        drop(order[i]);
        need -= order[i].size || 0;
      }
    }
    return plan;
  }

  /** A track's kept files made from an older version of its file (another source than `mediaKey`'s). */
  function staleEntries(entries, trackId, mediaKey) {
    var source = mediaSource(mediaKey);
    var id = String(trackId).toLowerCase();
    return entries.filter(function (e) {
      return e.trackId === id && source !== null && mediaSource(e.mediaKey) !== source;
    });
  }

  /** The URL with the marker that sends it past the worker (`sw=bypass`). */
  function bypassUrl(url) {
    var u = new URL(url);
    u.searchParams.set(BYPASS_PARAM, BYPASS_VALUE);
    return u.toString();
  }

  function isBypass(url) {
    return new URL(url).searchParams.get(BYPASS_PARAM) === BYPASS_VALUE;
  }

  /** `purpose=` of a stream URL: stream (the default), prefetch, offline or sync. */
  function streamPurpose(url) {
    var p = new URL(url).searchParams.get("purpose");
    return p === "prefetch" || p === "offline" || p === "sync" ? p : "stream";
  }

  var api = {
    OFFLINE_CACHE: OFFLINE_CACHE,
    streamTrackId: streamTrackId,
    offlineTrackKey: offlineTrackKey,
    parseRange: parseRange,
    rangeResponse: rangeResponse,
    offlineIdsFrom: offlineIdsFrom,
    STREAM_CACHE_PREFIX: STREAM_CACHE_PREFIX,
    STREAM_DB: STREAM_DB,
    BYPASS_PARAM: BYPASS_PARAM,
    BYPASS_VALUE: BYPASS_VALUE,
    MAX_STREAM_ENTRY_BYTES: MAX_STREAM_ENTRY_BYTES,
    DIRECT_MEMORY_MS: DIRECT_MEMORY_MS,
    DEFAULT_STREAM_CONFIG: DEFAULT_STREAM_CONFIG,
    normalizeStreamConfig: normalizeStreamConfig,
    streamCacheName: streamCacheName,
    isStreamCacheName: isStreamCacheName,
    parseMediaKey: parseMediaKey,
    mediaSource: mediaSource,
    streamEntryKey: streamEntryKey,
    parseContentRange: parseContentRange,
    wholeFileSize: wholeFileSize,
    ifNoneMatch: ifNoneMatch,
    etagKey: etagKey,
    matchingCandidate: matchingCandidate,
    bestCandidate: bestCandidate,
    isLossless: isLossless,
    connectionAllows: connectionAllows,
    freeBytes: freeBytes,
    storeDecision: storeDecision,
    evictionOrder: evictionOrder,
    evictionPlan: evictionPlan,
    staleEntries: staleEntries,
    bypassUrl: bypassUrl,
    isBypass: isBypass,
    streamPurpose: streamPurpose,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SonaraSW = api;
})(typeof self !== "undefined" ? self : this);
