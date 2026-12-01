// Byte interval sets: sorted, disjoint, half-open [start, end) pairs. Used to count each byte of a file once per
// playback token, however the player's range requests overlap, repeat or get retried.

/** @typedef {[number, number]} Interval */

/** Sorted, merged (overlapping and adjacent intervals joined), empty ones dropped. */
export function normalize(list) {
  const items = list.filter(([s, e]) => e > s).map(([s, e]) => [s, e]).sort((a, b) => a[0] - b[0]);
  const out = [];
  for (const [s, e] of items) {
    const last = out[out.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else out.push([s, e]);
  }
  return out;
}

export function union(a, b) {
  return normalize([...a, ...b]);
}

/** The parts of `a` not in `b`. */
export function subtract(a, b) {
  const cut = normalize(b);
  const out = [];
  for (const [s0, e0] of normalize(a)) {
    let s = s0;
    for (const [bs, be] of cut) {
      if (be <= s) continue;
      if (bs >= e0) break;
      if (bs > s) out.push([s, Math.min(bs, e0)]);
      s = Math.max(s, be);
      if (s >= e0) break;
    }
    if (s < e0) out.push([s, e0]);
  }
  return out;
}

export function intersect(a, b) {
  const x = normalize(a);
  const y = normalize(b);
  const out = [];
  let i = 0;
  let j = 0;
  while (i < x.length && j < y.length) {
    const s = Math.max(x[i][0], y[j][0]);
    const e = Math.min(x[i][1], y[j][1]);
    if (e > s) out.push([s, e]);
    if (x[i][1] < y[j][1]) i += 1;
    else j += 1;
  }
  return out;
}

export function length(list) {
  return list.reduce((sum, [s, e]) => sum + (e - s), 0);
}

/**
 * The end (exclusive) of the longest prefix of `[start, end)` that contains at most `allowance` bytes of `fresh`
 * (the bytes not counted yet). `fresh` must lie within `[start, end)`.
 */
export function endWithin(start, end, fresh, allowance) {
  let left = allowance;
  for (const [s, e] of normalize(fresh)) {
    const size = e - s;
    if (size > left) return s + left;
    left -= size;
  }
  return end;
}
