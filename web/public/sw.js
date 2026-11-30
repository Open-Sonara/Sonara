/*
 * Sonara service worker (hand-written, no build step).
 *
 * - Hashed build assets (/_next/static) and icons: cache first; they never change under a name.
 * - Pages (HTML and the router's RSC requests): network first, falling back to the last copy, so the app
 *   shell opens offline.
 * - The API is never cached here. Two exceptions serve copies the app itself saved for offline listening
 *   (Cache Storage "sonara-offline-v1"): track streams, answered with Range support, and artwork. They
 *   are used only when the network can't be reached.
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
  if (event.data && event.data.type === "SKIP_WAITING") self.skipWaiting();
  // The page saved or removed offline music.
  if (event.data && event.data.type === "OFFLINE_CHANGED") event.waitUntil(loadOfflineIds());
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

function offlineStream(request, trackId) {
  var fromCache = function () {
    return caches.open(OFFLINE_CACHE).then(function (cache) {
      return cache.match(SonaraSW.offlineTrackKey(trackId)).then(function (hit) {
        return hit ? SonaraSW.rangeResponse(hit, request.headers.get("Range")) : null;
      });
    });
  };
  if (self.navigator && self.navigator.onLine === false) {
    return fromCache().then(function (r) {
      return r || fetch(request);
    });
  }
  return fetch(request).catch(function (error) {
    return fromCache().then(function (r) {
      if (r) return r;
      throw error;
    });
  });
}

// Tracks with an offline copy (null until read): stream requests for other tracks aren't answered by the worker.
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
loadOfflineIds();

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

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") return;
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  var path = url.pathname;

  if (path.indexOf("/api/") === 0) {
    var trackId = SonaraSW.streamTrackId(path);
    if (trackId) {
      // No offline copy (and the device is online): the browser loads it itself, redirects to storage included.
      if (offlineIds !== null && !offlineIds.has(trackId) && !(self.navigator && self.navigator.onLine === false)) return;
      event.respondWith(offlineStream(request, trackId));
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
