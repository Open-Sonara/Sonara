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
   * the requested slice (206) with one, or 416 when the range can't be satisfied.
   */
  function rangeResponse(cached, rangeHeader) {
    var type = cached.headers.get("Content-Type") || "application/octet-stream";
    return cached.blob().then(function (blob) {
      var size = blob.size;
      var range = parseRange(rangeHeader, size);
      if (range === null) {
        return new Response(blob, {
          status: 200,
          headers: { "Content-Type": type, "Content-Length": String(size), "Accept-Ranges": "bytes", "X-Sonara-Offline": "1" },
        });
      }
      if (range === "unsatisfiable") {
        return new Response(null, { status: 416, headers: { "Content-Range": "bytes */" + size, "X-Sonara-Offline": "1" } });
      }
      var part = blob.slice(range.start, range.end + 1, type);
      return new Response(part, {
        status: 206,
        headers: {
          "Content-Type": type,
          "Content-Length": String(range.end - range.start + 1),
          "Content-Range": "bytes " + range.start + "-" + range.end + "/" + size,
          "Accept-Ranges": "bytes",
          "X-Sonara-Offline": "1",
        },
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

  var api = { OFFLINE_CACHE: OFFLINE_CACHE, streamTrackId: streamTrackId, offlineTrackKey: offlineTrackKey, parseRange: parseRange, rangeResponse: rangeResponse, offlineIdsFrom: offlineIdsFrom };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SonaraSW = api;
})(typeof self !== "undefined" ? self : this);
