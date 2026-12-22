/*
 * Sonara service worker (hand-written, no build step).
 *
 * - Hashed build assets (/_next/static) and icons: cache first; they never change under a name.
 * - Pages (HTML and the router's RSC requests): network first, falling back to the last copy, so the app
 *   shell opens offline.
 * - The API is never cached here, with these exceptions for track streams and artwork:
 *   - Offline copies the app saved itself (Cache Storage "sonara-offline-v1"): artwork when the network can't be
 *     reached; a track stream from the copy when the server confirms the copy is current (304 to If-None-Match with
 *     the copy's media key) or can't be reached.
 *   - Phase 34, the streaming cache (off unless the listener turns it on; Cache Storage "sonara-stream-v1-<account>",
 *     records in IndexedDB "sonara-stream"): a whole file the player streamed from this server is kept while it plays,
 *     and later plays are answered from it after a 304 (with Range support). Files the server redirects to a storage
 *     location (direct streams) are never kept: the browser follows that redirect itself.
 * - Auth endpoints and the Connect socket are never touched.
 *
 * /sw-version.js carries the build id: a new build changes it, the browser installs this worker again,
 * and the page offers "Reload" (the new worker waits until then).
 */
/* global SonaraSW */
importScripts("/sw-lib.js", "/sw-version.js");

var VERSION = self.SONARA_SW_VERSION || "dev";
var STATIC_CACHE = "sonara-static-" + VERSION;
var PAGES_CACHE = "sonara-pages-" + VERSION;
var OFFLINE_CACHE = SonaraSW.OFFLINE_CACHE;

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(PAGES_CACHE).then(function (cache) {
      // The start page, so a cold start offline has a shell. Failures don't block installing.
      return cache.add(new Request("/", { cache: "reload" })).catch(function () {});
    }),
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches
      .keys()
      .then(function (keys) {
        return Promise.all(
          keys
            .filter(function (k) {
              return (k.indexOf("sonara-static-") === 0 && k !== STATIC_CACHE) || (k.indexOf("sonara-pages-") === 0 && k !== PAGES_CACHE);
            })
            .map(function (k) {
              return caches.delete(k);
            }),
        );
      })
      .then(function () {
        return self.clients.claim();
      }),
  );
});

self.addEventListener("message", function (event) {
  var data = event.data;
  if (!data) return;
  if (data.type === "SKIP_WAITING") self.skipWaiting();
  // The page saved or removed offline music.
  if (data.type === "OFFLINE_CHANGED") event.waitUntil(loadOfflineIds());
  // Phase 34: who is signed in, the streaming cache's settings and the protected tracks.
  if (data.type === "STREAM_CACHE_CONFIG") event.waitUntil(applyStreamConfig(data));
  if (data.type === "STREAM_CACHE_CLEAR") event.waitUntil(clearStream(data.account));
});

function cacheFirst(request) {
  return caches.open(STATIC_CACHE).then(function (cache) {
    return cache.match(request).then(function (hit) {
      if (hit) return hit;
      return fetch(request).then(function (response) {
        if (response.ok && response.type === "basic") cache.put(request, response.clone());
        return response;
      });
    });
  });
}

function networkFirstPage(request, isNavigation) {
  return fetch(request)
    .then(function (response) {
      if (response.ok && response.type === "basic") {
        var copy = response.clone();
        caches.open(PAGES_CACHE).then(function (cache) {
          cache.put(request, copy);
        });
      }
      return response;
    })
    .catch(function () {
      return caches.open(PAGES_CACHE).then(function (cache) {
        return cache.match(request).then(function (hit) {
          if (hit) return hit;
          if (!isNavigation) return Response.error();
          return cache.match(request, { ignoreSearch: true }).then(function (loose) {
            if (loose) return loose;
            return cache.match("/").then(function (start) {
              return start || Response.error();
            });
          });
        });
      });
    });
}

// Tracks with an offline copy (null until read): stream requests for other tracks aren't answered by the worker
// unless the streaming cache is on.
var offlineIds = null;
function loadOfflineIds() {
  return caches
    .open(OFFLINE_CACHE)
    .then(function (cache) {
      return cache.keys();
    })
    .then(function (requests) {
      offlineIds = SonaraSW.offlineIdsFrom(
        requests.map(function (r) {
          return new URL(r.url).pathname;
        }),
      );
    })
    .catch(function () {});
}
var offlineReady = loadOfflineIds();

function offlineArtwork(request) {
  return fetch(request).catch(function (error) {
    return caches.open(OFFLINE_CACHE).then(function (cache) {
      return cache.match(request).then(function (hit) {
        if (hit) return hit;
        throw error;
      });
    });
  });
}

// ----- Phase 34: the streaming cache's state ---------------------------------------------------------------------

/** The account signed in on the page (null: the streaming cache is neither read nor written), its settings and the
 *  protected track ids. Persisted in IndexedDB, since the browser stops this worker when idle. */
var stream = { account: null, config: SonaraSW.normalizeStreamConfig(null), protectedIds: new Set() };
var streamLoaded = false;
/** Tracks the server answered with a redirect to storage, until when (ms): left to the browser meanwhile. */
var directUntil = new Map();

var streamDbOpening = null;
function streamDb() {
  if (streamDbOpening) return streamDbOpening;
  streamDbOpening = new Promise(function (resolve, reject) {
    var req = indexedDB.open(SonaraSW.STREAM_DB, 1);
    req.onupgradeneeded = function () {
      var db = req.result;
      if (!db.objectStoreNames.contains("entries")) db.createObjectStore("entries", { keyPath: "id" });
      if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta", { keyPath: "key" });
    };
    req.onsuccess = function () {
      var db = req.result;
      // The page deletes the database on sign-out: let it.
      db.onversionchange = function () {
        db.close();
        streamDbOpening = null;
      };
      resolve(db);
    };
    req.onerror = function () {
      streamDbOpening = null;
      reject(req.error);
    };
  });
  return streamDbOpening;
}

/** Runs `fn(store)` in a transaction; resolves with the request's result once the transaction completes. */
function streamTx(storeName, mode, fn) {
  return streamDb().then(function (db) {
    return new Promise(function (resolve, reject) {
      var tx = db.transaction(storeName, mode);
      var req = fn(tx.objectStore(storeName));
      tx.oncomplete = function () {
        resolve(req ? req.result : undefined);
      };
      tx.onerror = tx.onabort = function () {
        reject(tx.error);
      };
    });
  });
}

function streamEntries(account) {
  return streamTx("entries", "readonly", function (s) {
    return s.getAll();
  })
    .then(function (all) {
      return (all || []).filter(function (e) {
        return account === undefined || e.account === account;
      });
    })
    .catch(function () {
      return [];
    });
}

function putStreamEntry(entry) {
  return streamTx("entries", "readwrite", function (s) {
    return s.put(entry);
  });
}

function deleteStreamEntries(ids) {
  if (ids.length === 0) return Promise.resolve();
  return streamTx("entries", "readwrite", function (s) {
    ids.forEach(function (id) {
      s.delete(id);
    });
  }).catch(function () {});
}

function entryId(account, key) {
  return account + "|" + key;
}

function loadStreamState() {
  return streamTx("meta", "readonly", function (s) {
    return s.get("config");
  })
    .then(function (row) {
      // A config message that arrived meanwhile is newer.
      if (row && row.value && !streamLoaded) setStreamState(row.value);
    })
    .catch(function () {})
    .then(function () {
      streamLoaded = true;
    });
}
var streamReady = loadStreamState();

function setStreamState(value) {
  var account = SonaraSW.streamCacheName(value.account) ? String(value.account).toLowerCase() : null;
  var ids = Array.isArray(value.protectedIds) ? value.protectedIds : [];
  stream = {
    account: account,
    config: SonaraSW.normalizeStreamConfig(value.config),
    protectedIds: new Set(
      ids
        .filter(function (id) {
          return typeof id === "string";
        })
        .map(function (id) {
          return id.toLowerCase();
        }),
    ),
  };
}

/** The streaming cache can be read and written: an account is known and the listener turned it on. */
function streamOn() {
  return Boolean(stream.account && stream.config.enabled);
}

function applyStreamConfig(data) {
  setStreamState(data);
  streamLoaded = true;
  var saved = { account: stream.account, config: stream.config, protectedIds: Array.from(stream.protectedIds) };
  return streamTx("meta", "readwrite", function (s) {
    return s.put({ key: "config", value: saved });
  })
    .catch(function () {})
    .then(dropOtherAccounts)
    .then(evictStream)
    .then(notifyPages);
}

/** Files and records of any other account (left from a sign-out that couldn't finish) go. */
function dropOtherAccounts() {
  var mine = SonaraSW.streamCacheName(stream.account);
  return caches
    .keys()
    .then(function (names) {
      return Promise.all(
        names
          .filter(function (n) {
            return SonaraSW.isStreamCacheName(n) && n !== mine;
          })
          .map(function (n) {
            return caches.delete(n);
          }),
      );
    })
    .then(function () {
      return streamEntries(undefined);
    })
    .then(function (all) {
      return deleteStreamEntries(
        all
          .filter(function (e) {
            return e.account !== stream.account;
          })
          .map(function (e) {
            return e.id;
          }),
      );
    })
    .catch(function () {});
}

function clearStream(account) {
  var name = SonaraSW.streamCacheName(account);
  if (!name) return Promise.resolve();
  var id = String(account).toLowerCase();
  return caches
    .delete(name)
    .then(function () {
      return streamEntries(id);
    })
    .then(function (entries) {
      return deleteStreamEntries(
        entries.map(function (e) {
          return e.id;
        }),
      );
    })
    .catch(function () {})
    .then(notifyPages);
}

function storageFree() {
  var storage = self.navigator && self.navigator.storage;
  if (!storage || !storage.estimate) return Promise.resolve(null);
  return storage.estimate().then(SonaraSW.freeBytes, function () {
    return null;
  });
}

function connection() {
  return (self.navigator && self.navigator.connection) || null;
}

/**
 * Applies the settings to what's kept: deletes what the eviction plan names, records whose file is gone (the page or
 * the browser removed it) and files without a record.
 */
function evictStream() {
  var account = stream.account;
  var name = SonaraSW.streamCacheName(account);
  if (!name) return Promise.resolve();
  return caches
    .has(name)
    .then(function (exists) {
      if (!exists) {
        // Nothing is kept: records left behind go.
        return streamEntries(account).then(function (entries) {
          return deleteStreamEntries(
            entries.map(function (e) {
              return e.id;
            }),
          );
        });
      }
      return caches.open(name).then(function (cache) {
        return Promise.all([streamEntries(account), cache.keys(), storageFree()]).then(function (found) {
          var entries = found[0];
          var paths = found[1].map(function (r) {
            return new URL(r.url).pathname;
          });
          var present = new Set(paths);
          var live = entries.filter(function (e) {
            return present.has(e.key);
          });
          var gone = entries.filter(function (e) {
            return !present.has(e.key);
          });
          var known = new Set(
            live.map(function (e) {
              return e.key;
            }),
          );
          var plan = SonaraSW.evictionPlan(live, stream.config, { now: Date.now(), protectedIds: stream.protectedIds, free: found[2] });
          var orphans = paths.filter(function (p) {
            return !known.has(p);
          });
          var deleteKeys = plan.concat(orphans);
          return Promise.all(
            deleteKeys.map(function (k) {
              return cache.delete(k);
            }),
          ).then(function () {
            return deleteStreamEntries(
              gone.concat(
                live.filter(function (e) {
                  return plan.indexOf(e.key) >= 0;
                }),
              ).map(function (e) {
                return e.id;
              }),
            );
          });
        });
      });
    })
    .catch(function () {});
}

/** Tells open pages the streaming cache changed (the settings show its usage). */
function notifyPages() {
  return self.clients
    .matchAll({ type: "window" })
    .then(function (pages) {
      pages.forEach(function (p) {
        p.postMessage({ type: "STREAM_CACHE_CHANGED" });
      });
    })
    .catch(function () {});
}

// ----- Phase 34: answering track streams ---------------------------------------------------------------------------

function isDirect(trackId) {
  var until = directUntil.get(trackId);
  if (until === undefined) return false;
  if (until > Date.now()) return true;
  directUntil.delete(trackId);
  return false;
}

/** The offline copy of a track, as a candidate (its media key from the copy's X-Sonara-Media-Key), or null. */
function offlineCandidate(trackId) {
  return caches
    .open(OFFLINE_CACHE)
    .then(function (cache) {
      return cache.match(SonaraSW.offlineTrackKey(trackId));
    })
    .then(function (hit) {
      if (!hit) return null;
      var key = hit.headers.get("X-Sonara-Media-Key");
      return { kind: "offline", cacheName: OFFLINE_CACHE, key: SonaraSW.offlineTrackKey(trackId), mediaKey: SonaraSW.parseMediaKey(key) ? key : null, savedAt: 0, response: hit };
    })
    .catch(function () {
      return null;
    });
}

/** The kept files of a track for the signed-in account, newest first, as candidates. */
function streamCandidates(trackId) {
  if (!streamOn()) return Promise.resolve([]);
  var account = stream.account;
  return streamEntries(account).then(function (entries) {
    return entries
      .filter(function (e) {
        return e.trackId === trackId;
      })
      .sort(function (a, b) {
        return b.savedAt - a.savedAt;
      })
      .map(function (e) {
        return { kind: "stream", cacheName: SonaraSW.streamCacheName(account), key: e.key, mediaKey: e.mediaKey, savedAt: e.savedAt, entry: e };
      });
  });
}

/** Answers from a candidate (with Range support), recording the play for a kept file. Null when its file is gone. */
function serveCandidate(event, candidate, range) {
  var found = candidate.response
    ? Promise.resolve(candidate.response)
    : caches.open(candidate.cacheName).then(function (cache) {
        return cache.match(candidate.key);
      });
  return found.then(function (hit) {
    if (!hit) {
      if (candidate.entry) deleteStreamEntries([candidate.entry.id]);
      return null;
    }
    if (candidate.entry) {
      var e = candidate.entry;
      var touched = Object.assign({}, e, { lastAccess: Date.now(), hits: (e.hits || 0) + 1 });
      try {
        event.waitUntil(putStreamEntry(touched).catch(function () {}));
      } catch {
        // The fetch event is over: record it anyway.
        putStreamEntry(touched).catch(function () {});
      }
    }
    return SonaraSW.rangeResponse(hit, range, candidate.mediaKey);
  });
}

/** The browser asks again with the marker that sends the request past this worker, and follows the redirect itself. */
function bypass(request, trackId) {
  directUntil.set(trackId, Date.now() + SonaraSW.DIRECT_MEMORY_MS);
  return Response.redirect(SonaraSW.bypassUrl(request.url), 307);
}

/** The page's request again, from this worker: Range kept, If-None-Match with the keys held, redirects not followed. */
function conditionalFetch(request, keys) {
  var headers = new Headers();
  var range = request.headers.get("Range");
  if (range) headers.set("Range", range);
  var accept = request.headers.get("Accept");
  if (accept) headers.set("Accept", accept);
  var tags = SonaraSW.ifNoneMatch(keys);
  var init = { method: "GET", headers: headers, mode: "same-origin", credentials: "same-origin", redirect: "manual" };
  if (tags) {
    headers.set("If-None-Match", tags);
    // A conditional request of our own: the HTTP cache stays out of it.
    init.cache = "no-store";
  }
  return fetch(new Request(request.url, init));
}

/**
 * Passes a full-file response to the page through a stream this worker pulls only as fast as the page reads, keeping
 * the chunks; once the page has read it all and the length matches, the file is kept. When the page cancels (a skip,
 * a seek to a part not buffered yet), the download is cancelled and nothing is kept. `settle` ends the fetch event's
 * extended lifetime.
 */
function keepWhilePlaying(response, info, settle) {
  var reader = response.body.getReader();
  var chunks = [];
  var received = 0;
  var done = false;
  var finish = function () {
    if (done) return;
    done = true;
    chunks = null;
    settle();
  };
  var body = new ReadableStream(
    {
      pull: function (controller) {
        return reader.read().then(
          function (step) {
            if (step.done) {
              controller.close();
              var parts = chunks;
              chunks = null;
              if (parts && (info.size < 0 || received === info.size) && received <= SonaraSW.MAX_STREAM_ENTRY_BYTES) {
                keepFile(info, parts, received).then(finish, finish);
              } else finish();
              return;
            }
            var chunk = step.value;
            received += chunk.byteLength;
            if (chunks) {
              if (received > SonaraSW.MAX_STREAM_ENTRY_BYTES) chunks = null;
              else chunks.push(chunk);
            }
            controller.enqueue(chunk);
          },
          function (error) {
            finish();
            controller.error(error);
          },
        );
      },
      cancel: function (reason) {
        finish();
        return reader.cancel(reason);
      },
    },
    { highWaterMark: 0 },
  );
  return new Response(body, { status: response.status, statusText: response.statusText, headers: response.headers });
}

/** Stores a played file and its record, drops the track's files of an older version, then applies the limits. */
function keepFile(info, parts, size) {
  // Signed out, another account, or turned off while it played: nothing is kept.
  if (stream.account !== info.account || !streamOn()) return Promise.resolve();
  var name = SonaraSW.streamCacheName(info.account);
  var key = SonaraSW.streamEntryKey(info.trackId, info.mediaKey);
  var blob = new Blob(parts, { type: info.type });
  var headers = { "Content-Type": info.type, "Content-Length": String(size), "X-Sonara-Media-Key": info.mediaKey };
  return caches
    .open(name)
    .then(function (cache) {
      return cache.put(key, new Response(blob, { headers: headers })).then(function () {
        return streamEntries(info.account).then(function (entries) {
          var now = Date.now();
          var stale = SonaraSW.staleEntries(entries, info.trackId, info.mediaKey);
          return putStreamEntry({ id: entryId(info.account, key), account: info.account, key: key, trackId: info.trackId, mediaKey: info.mediaKey, size: size, type: info.type, savedAt: now, lastAccess: now, hits: 1 })
            .then(function () {
              return Promise.all(
                stale.map(function (e) {
                  return cache.delete(e.key);
                }),
              );
            })
            .then(function () {
              return deleteStreamEntries(
                stale.map(function (e) {
                  return e.id;
                }),
              );
            });
        });
      });
    })
    .then(evictStream)
    .then(notifyPages)
    .catch(function () {});
}

/** A fresh 200/206 from the server: kept while it plays when the settings allow it, otherwise passed through. */
function maybeKeep(response, ctx) {
  if (!streamOn() || response.type !== "basic" || !response.body) return Promise.resolve(response);
  var size = SonaraSW.wholeFileSize(response.status, response.headers.get("Content-Range"), response.headers.get("Content-Length"));
  if (size === null) return Promise.resolve(response);
  var mediaKey = response.headers.get("X-Sonara-Media-Key");
  var type = response.headers.get("Content-Type") || "application/octet-stream";
  var account = stream.account;
  return storageFree().then(function (free) {
    var reason = SonaraSW.storeDecision(stream.config, {
      account: account,
      purpose: ctx.purpose,
      connection: connection(),
      free: free,
      size: size,
      contentType: type,
      mediaKey: mediaKey,
      trackId: ctx.trackId,
      protectedIds: stream.protectedIds,
    });
    if (reason) return response;
    // Already kept under this key (the page asked without it): nothing to add.
    return streamEntries(account).then(function (entries) {
      var key = SonaraSW.streamEntryKey(ctx.trackId, mediaKey);
      if (
        entries.some(function (e) {
          return e.key === key;
        })
      )
        return response;
      ctx.keeping = true;
      return keepWhilePlaying(response, { account: account, trackId: ctx.trackId, mediaKey: mediaKey, type: type, size: size }, ctx.settle);
    });
  });
}

/** What a server answer becomes for the page. `candidates` are the copies held for the track. */
function fromServer(event, request, response, candidates, ctx) {
  if (response.type === "opaqueredirect") return bypass(request, ctx.trackId);
  if (response.status === 304) {
    var hit = SonaraSW.matchingCandidate(candidates, response.headers.get("ETag"));
    var served = hit ? serveCandidate(event, hit, request.headers.get("Range")) : Promise.resolve(null);
    return served.then(function (r) {
      if (r || ctx.retried) return r || response;
      // A 304 for nothing held any more: ask again without conditions (once).
      ctx.retried = true;
      return conditionalFetch(request, []).then(function (again) {
        return fromServer(event, request, again, [], ctx);
      });
    });
  }
  // The server can't serve it now (a storage location down, maintenance): a copy held here plays instead.
  if ((response.status === 502 || response.status === 503 || response.status === 504) && candidates.length) {
    return serveCandidate(event, SonaraSW.bestCandidate(candidates), request.headers.get("Range")).then(function (r) {
      return r || response;
    });
  }
  if (response.status === 200 || response.status === 206) return maybeKeep(response, ctx);
  return Promise.resolve(response);
}

function answerStream(event, request, ctx) {
  return Promise.all([streamReady, offlineReady])
    .then(function () {
      var hasOffline = offlineIds !== null && offlineIds.has(ctx.trackId);
      return Promise.all([hasOffline ? offlineCandidate(ctx.trackId) : null, streamCandidates(ctx.trackId)]);
    })
    .then(function (found) {
      var candidates = (found[0] ? [found[0]] : []).concat(found[1]);
      var range = request.headers.get("Range");
      var fallback = function (error) {
        var best = SonaraSW.bestCandidate(candidates);
        if (!best) throw error;
        return serveCandidate(event, best, range).then(function (r) {
          if (r) return r;
          throw error;
        });
      };
      if (self.navigator && self.navigator.onLine === false && candidates.length) {
        return fallback(new Error("offline")).catch(function () {
          return fetch(request);
        });
      }
      // Nothing held and nothing to keep: the request as it came (a redirect to storage is the browser's).
      if (candidates.length === 0 && !streamOn()) {
        return conditionalFetch(request, []).then(function (r) {
          return r.type === "opaqueredirect" ? bypass(request, ctx.trackId) : r;
        });
      }
      var keys = candidates
        .map(function (c) {
          return c.mediaKey;
        })
        .filter(Boolean);
      return conditionalFetch(request, keys).then(function (response) {
        return fromServer(event, request, response, candidates, ctx);
      }, fallback);
    });
}

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") return;
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  var path = url.pathname;
  // The pages for guests of a Blend (Phase 42), for links from Insights (Phase 43) and the Visualizer's overlays (Phase 44): never
  // answered from here and never kept. By the Fetch standard a request's address has what is behind the #, here the token of a
  // link; kept pages would hold on to it.
  if (/^\/(blend-guest|shared|overlay)(\/|$)/.test(path)) return;

  if (path.indexOf("/api/") === 0) {
    var trackId = SonaraSW.streamTrackId(path);
    if (trackId) {
      // Sent past the worker (it answered with a redirect to storage before): the browser loads it itself.
      if (SonaraSW.isBypass(request.url)) return;
      var purpose = SonaraSW.streamPurpose(request.url);
      // Offline downloads and syncs go straight to the network and are never kept here.
      if (purpose === "offline" || purpose === "sync") return;
      var offline = self.navigator && self.navigator.onLine === false;
      var hasOffline = offlineIds !== null && offlineIds.has(trackId);
      if (!offline && !hasOffline && offlineIds !== null && streamLoaded) {
        // No offline copy and no streaming cache: the browser loads it itself, redirects to storage included.
        if (!streamOn()) return;
        // A direct stream from storage (redirected within the last hour): never kept, so left alone.
        if (isDirect(trackId)) return;
      }
      var settle;
      var finished = new Promise(function (resolve) {
        settle = resolve;
      });
      // Keeps the worker alive while a file it keeps is still playing (at most a few minutes; browsers cap it).
      event.waitUntil(
        Promise.race([
          finished,
          new Promise(function (resolve) {
            setTimeout(resolve, 270000);
          }),
        ]),
      );
      var ctx = { trackId: trackId, purpose: purpose, keeping: false, retried: false, settle: settle };
      event.respondWith(
        answerStream(event, request, ctx).then(
          function (response) {
            if (!ctx.keeping) settle();
            return response;
          },
          function (error) {
            settle();
            throw error;
          },
        ),
      );
    } else if (path.indexOf("/api/v1/artwork/") === 0) {
      event.respondWith(offlineArtwork(request));
    }
    return; // every other API call goes straight to the network and is never stored
  }
  if (path.indexOf("/ws/") === 0 || path.indexOf("/rest/") === 0) return;
  if (path.indexOf("/_next/static/") === 0 || path.indexOf("/icons/") === 0) {
    event.respondWith(cacheFirst(request));
    return;
  }
  var isNavigation = request.mode === "navigate";
  if (isNavigation || request.headers.get("RSC") === "1") {
    event.respondWith(networkFirstPage(request, isNavigation));
  }
});
