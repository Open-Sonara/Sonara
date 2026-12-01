import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { endWithin, intersect, length, normalize, subtract, union } from "../src/intervals.js";
import { ifRangeMatches, parseRange } from "../src/ranges.js";

describe("byte intervals", () => {
  test("normalize merges overlapping and adjacent intervals and drops empty ones", () => {
    assert.deepEqual(normalize([[10, 20], [0, 5], [5, 8], [15, 30], [40, 40]]), [[0, 8], [10, 30]]);
  });

  test("union, subtract, intersect and length", () => {
    assert.deepEqual(union([[0, 10]], [[5, 15], [20, 25]]), [[0, 15], [20, 25]]);
    assert.deepEqual(subtract([[0, 100]], [[10, 20], [50, 60]]), [[0, 10], [20, 50], [60, 100]]);
    assert.deepEqual(subtract([[0, 10]], [[0, 10]]), []);
    assert.deepEqual(intersect([[0, 10], [20, 30]], [[5, 25]]), [[5, 10], [20, 25]]);
    assert.equal(length([[0, 10], [20, 25]]), 15);
  });

  test("endWithin finds where an allowance of fresh bytes runs out", () => {
    // [0, 100) with bytes 0-9 and 50-99 fresh (10-49 counted already): 30 fresh bytes reach byte 70
    assert.equal(endWithin(0, 100, [[0, 10], [50, 100]], 30), 70);
    assert.equal(endWithin(0, 100, [[0, 10], [50, 100]], 1000), 100);
    assert.equal(endWithin(0, 100, [[0, 10], [50, 100]], 0), 0);
  });
});

describe("Range header", () => {
  const size = 1000;

  test("single ranges, open-ended ranges and suffixes", () => {
    assert.deepEqual(parseRange("bytes=0-99", size), { kind: "range", start: 0, end: 99, openEnded: false });
    assert.deepEqual(parseRange("bytes=900-", size), { kind: "range", start: 900, end: 999, openEnded: true });
    assert.deepEqual(parseRange("bytes=-100", size), { kind: "range", start: 900, end: 999, openEnded: false });
    assert.deepEqual(parseRange("bytes=-5000", size), { kind: "range", start: 0, end: 999, openEnded: false });
    assert.deepEqual(parseRange("bytes=500-5000", size), { kind: "range", start: 500, end: 999, openEnded: false });
    assert.deepEqual(parseRange("bytes=0-1", size), { kind: "range", start: 0, end: 1, openEnded: false });
  });

  test("ranges past the end are unsatisfiable", () => {
    assert.deepEqual(parseRange("bytes=1000-", size), { kind: "unsatisfiable" });
    assert.deepEqual(parseRange("bytes=2000-2100", size), { kind: "unsatisfiable" });
    assert.deepEqual(parseRange("bytes=-0", size), { kind: "unsatisfiable" });
  });

  test("missing, malformed and multiple ranges are ignored (the whole object)", () => {
    for (const header of [null, "", "items=0-1", "bytes=abc", "bytes=10-5", "bytes=-", "bytes=0-1,5-9"]) {
      assert.deepEqual(parseRange(header, size), { kind: "full" }, String(header));
    }
  });

  test("If-Range: strong tags and dates match, weak tags never", () => {
    const meta = { etag: '"abc"', lastModified: new Date("2026-11-30T10:00:00Z") };
    assert.equal(ifRangeMatches('"abc"', meta), true);
    assert.equal(ifRangeMatches('"other"', meta), false);
    assert.equal(ifRangeMatches('W/"abc"', meta), false);
    assert.equal(ifRangeMatches("Mon, 30 Nov 2026 10:00:00 GMT", meta), true);
    assert.equal(ifRangeMatches("Mon, 30 Nov 2026 09:00:00 GMT", meta), false);
    assert.equal(ifRangeMatches(null, meta), true);
  });
});
