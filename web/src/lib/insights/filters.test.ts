import { describe, expect, it } from "vitest";
import { allOf, both, fieldsOf, filterText, nodeText, parseFilter, partsOf, usableFilter, withoutPart } from "./filters";
import type { FieldInfo, FilterNode } from "./types";

const field = (key: string, over: Partial<FieldInfo> = {}): FieldInfo => ({ key, label: key, kind: "choice", entity: null, grain: null, ops: ["eq", "in"], unit: null, minimum: null, maximum: null, group: "", values: [], ...over });
const FIELDS = [
  field("weekday", { label: "Weekday", values: [{ id: "6", label: "Saturday" }, { id: "7", label: "Sunday" }] }),
  field("artist", { label: "Artist", kind: "entity", entity: "artist" }),
  field("month", { label: "Month", kind: "time", grain: "month" }),
  field("length", { label: "Length", kind: "number", unit: "ms" }),
  field("title", { label: "Title", kind: "text" }),
];
const WEEKEND: FilterNode = { field: "weekday", op: "in", value: ["6", "7"] };
const ARTIST: FilterNode = { field: "artist", op: "eq", value: "a1" };
const read = (value: unknown) => parseFilter(new URLSearchParams({ filter: JSON.stringify(value) }));

describe("a filter in the address", () => {
  it("is read as it was written", () => {
    const node: FilterNode = { all: [WEEKEND, { any: [ARTIST, { not: { field: "title", op: "empty" } }] }] };
    expect(parseFilter(new URLSearchParams({ filter: filterText(node) as string }))).toEqual(node);
    expect(parseFilter(new URLSearchParams())).toBeNull();
    expect(filterText(null)).toBeNull();
  });

  it("is refused when it isn't a filter", () => {
    const deep = (n: number): FilterNode => (n === 0 ? WEEKEND : { not: deep(n - 1) });
    for (const bad of [null, 5, [], {}, { all: [] }, { field: "weekday" }, { field: "weekday", op: "like", value: "x" }, { field: "We ekday", op: "eq", value: "x" }, { field: "a", op: "in", value: [] }, { field: "a", op: "eq" }, { field: "a", op: "eq", value: { b: 1 } }, deep(5), { any: Array(61).fill(WEEKEND) }])
      expect(read(bad), JSON.stringify(bad).slice(0, 60)).toBeNull();
    expect(read(deep(4))).not.toBeNull();
    expect(parseFilter(new URLSearchParams("filter={"))).toBeNull();
    expect(filterText({ field: "title", op: "contains", value: "x".repeat(5000) })).toBeNull();
    expect(read({ field: "a", op: "eq", value: "x", extra: 1 })).toEqual({ field: "a", op: "eq", value: "x" });
  });
});

describe("the parts of a filter", () => {
  it("are taken apart and put together", () => {
    const tree: FilterNode = { all: [WEEKEND, { all: [ARTIST] }] };
    expect(partsOf(tree)).toEqual([WEEKEND, ARTIST]);
    expect(allOf([])).toBeNull();
    expect(allOf([ARTIST])).toEqual(ARTIST);
    expect(both(WEEKEND, { all: [ARTIST, WEEKEND] })).toEqual({ all: [WEEKEND, ARTIST] });
    expect(both(null, undefined)).toBeNull();
    expect(withoutPart(tree, 0)).toEqual(ARTIST);
    expect(withoutPart(ARTIST, 0)).toBeNull();
  });

  it("are used where the data has their fields", () => {
    const tree: FilterNode = { all: [WEEKEND, { any: [ARTIST, { field: "codec", op: "eq", value: "flac" }] }] };
    expect(fieldsOf(tree)).toEqual(new Set(["weekday", "artist", "codec"]));
    expect(usableFilter(tree, FIELDS)).toEqual({ filter: WEEKEND, left: [{ any: [ARTIST, { field: "codec", op: "eq", value: "flac" }] }] });
    expect(usableFilter(null, FIELDS)).toEqual({ filter: null, left: [] });
  });

  it("are said in words", () => {
    const say = (node: FilterNode) => nodeText(node, FIELDS, { a1: "Nils Frahm" });
    expect(say(WEEKEND)).toBe("Weekday is Saturday or Sunday");
    expect(say(ARTIST)).toBe("Artist is Nils Frahm");
    expect(say({ field: "artist", op: "eq", value: "gone" })).toBe("Artist is something no longer in your library");
    expect(say({ field: "month", op: "gte", value: "2026-03" })).toBe("Month is from March 2026");
    expect(say({ field: "length", op: "between", value: [60_000, 120_000] })).toBe("Length is between 1 min and 2 min");
    expect(say({ field: "title", op: "contains", value: "live" })).toBe("Title contains “live”");
    expect(say({ not: { any: [ARTIST, { field: "title", op: "empty" }] } })).toBe("not (Artist is Nils Frahm or Title isn’t known)");
    expect(say({ all: [WEEKEND, { any: [ARTIST, WEEKEND] }] })).toBe("Weekday is Saturday or Sunday and (Artist is Nils Frahm or Weekday is Saturday or Sunday)");
  });
});
