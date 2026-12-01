// HTTP Range and If-Range handling (RFC 9110 §14) for one representation of a known size.

/**
 * Parse a Range header against an object of `size` bytes.
 *
 * Returns one of:
 * - `{ kind: "full" }`: no Range, or one the server ignores (not `bytes=`, malformed, several ranges);
 * - `{ kind: "range", start, end, openEnded }`: inclusive byte positions, `end` clamped to the object;
 * - `{ kind: "unsatisfiable" }`: the range starts at or after the end of the object (416).
 *
 * Several ranges in one request are ignored (served as the whole object, within the token's budget): RFC 9110
 * allows that, and media players never ask for them.
 */
export function parseRange(header, size) {
  if (!header) return { kind: "full" };
  const value = header.trim();
  const match = /^bytes\s*=\s*(.+)$/i.exec(value);
  if (!match) return { kind: "full" };
  const spec = match[1].trim();
  if (spec.includes(",")) return { kind: "full" };
  const parts = /^(\d*)\s*-\s*(\d*)$/.exec(spec);
  if (!parts || (parts[1] === "" && parts[2] === "")) return { kind: "full" };
  if (parts[1] === "") {
    // suffix: the last N bytes
    const suffix = Number(parts[2]);
    if (!Number.isSafeInteger(suffix)) return { kind: "full" };
    if (suffix === 0 || size === 0) return { kind: "unsatisfiable" };
    return { kind: "range", start: Math.max(0, size - suffix), end: size - 1, openEnded: false };
  }
  const start = Number(parts[1]);
  if (!Number.isSafeInteger(start)) return { kind: "full" };
  if (parts[2] === "") {
    if (start >= size) return { kind: "unsatisfiable" };
    return { kind: "range", start, end: size - 1, openEnded: true };
  }
  const end = Number(parts[2]);
  if (!Number.isSafeInteger(end) || end < start) return { kind: "full" };
  if (start >= size) return { kind: "unsatisfiable" };
  return { kind: "range", start, end: Math.min(end, size - 1), openEnded: false };
}

/**
 * Whether an If-Range precondition holds for the stored object: a strong entity tag that equals the object's, or
 * an HTTP date equal to its last modification (to the second). Weak tags never match (RFC 9110 §13.1.5).
 */
export function ifRangeMatches(value, { etag, lastModified }) {
  if (!value) return true;
  const v = value.trim();
  if (v.startsWith("W/")) return false;
  if (v.startsWith('"')) return Boolean(etag) && v === etag;
  const date = Date.parse(v);
  if (Number.isNaN(date) || !lastModified) return false;
  return Math.floor(date / 1000) === Math.floor(lastModified.getTime() / 1000);
}
