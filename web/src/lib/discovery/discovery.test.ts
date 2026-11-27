import { describe, expect, it } from "vitest";
import {
  excludeIds,
  mosaicUrls,
  newRadioTracks,
  parseRadioContext,
  parseRulesParam,
  queryWithoutChip,
  radioContext,
  remainingAfter,
  shouldExtendRadio,
  smartPlaylistHref,
  smartRulesFromSearch,
  tzOffsetMinutes,
} from "./discovery";

describe("time zone offset", () => {
  it("is minutes east of UTC", () => {
    const at = (offsetWest: number) => ({ getTimezoneOffset: () => offsetWest }) as Date;
    expect(tzOffsetMinutes(at(300))).toBe(-300); // UTC−5
    expect(tzOffsetMinutes(at(-540))).toBe(540); // UTC+9
    expect(Object.is(tzOffsetMinutes(at(0)), 0)).toBe(true);
  });
});

describe("mosaic", () => {
  it("uses four distinct covers or a single one", () => {
    expect(mosaicUrls(["a", "b", "c", "d", "e"])).toEqual(["a", "b", "c", "d"]);
    expect(mosaicUrls(["a", "a", "b", null, "c"])).toEqual(["a"]);
    expect(mosaicUrls(["a", "a", "b", "c", "a", "d"])).toEqual(["a", "b", "c", "d"]);
    expect(mosaicUrls([])).toEqual([]);
  });
});

describe("radio continuation", () => {
  const ctx = radioContext("track", "t1");
  it("encodes and parses the station", () => {
    expect(parseRadioContext(ctx)).toEqual({ kind: "track", seed: "t1" });
    expect(parseRadioContext({ type: "album", id: "x" })).toBeNull();
    expect(parseRadioContext({ type: "radio", id: "genre:x" })).toBeNull();
  });

  it("fetches more within five tracks of the end", () => {
    expect(remainingAfter(4, 10)).toBe(5);
    expect(shouldExtendRadio({ context: ctx, index: 4, length: 10, pending: false, exhausted: false })).toBe(true);
    expect(shouldExtendRadio({ context: ctx, index: 3, length: 10, pending: false, exhausted: false })).toBe(false);
    expect(shouldExtendRadio({ context: ctx, index: 9, length: 10, pending: true, exhausted: false })).toBe(false);
    expect(shouldExtendRadio({ context: ctx, index: 9, length: 10, pending: false, exhausted: true })).toBe(false);
    expect(shouldExtendRadio({ context: { type: "album", id: "a" }, index: 9, length: 10, pending: false, exhausted: false })).toBe(false);
  });

  it("keeps only new tracks and caps exclusions", () => {
    expect(newRadioTracks([{ id: "a" }, { id: "b" }, { id: "b" }, { id: "c" }], ["a"]).map((t) => t.id)).toEqual(["b", "c"]);
    expect(excludeIds(["a", "b", "a", "c"], 2)).toEqual(["b", "c"]);
  });
});

describe("phrase search", () => {
  const chips = [
    { label: "Electronic", words: "electronic", condition: { field: "genre", op: "eq", value: "g1" } },
    { label: "the 2010s", words: "2010s", condition: { field: "year", op: "between", value: 2010, value2: 2019 } },
    { label: "under 4 min", words: "under 4 minutes", condition: { field: "duration", op: "lt", value: 240 } },
  ];

  it("removes a chip's words from the query", () => {
    expect(queryWithoutChip("Electronic 2010s under 4 minutes", chips[1])).toBe("Electronic under 4 minutes");
    expect(queryWithoutChip("electronic 2010s UNDER 4  minutes", chips[2])).toBe("electronic 2010s");
    expect(queryWithoutChip("recently added", { words: "recently added" })).toBe("");
    // Whole words only: "rock" doesn't eat "rocket".
    expect(queryWithoutChip("rocket rock", { words: "rock" })).toBe("rocket");
  });

  it("turns the interpretation into smart playlist rules", () => {
    expect(smartRulesFromSearch({ chips, text: "" })).toEqual({ match: "all", rules: chips.map((c) => c.condition) });
    const withText = smartRulesFromSearch({ chips: [chips[0]], text: "nova" });
    expect(withText.rules[1]).toEqual({
      match: "any",
      rules: [
        { field: "title", op: "contains", value: "nova" },
        { field: "artist", op: "contains", value: "nova" },
        { field: "album", op: "contains", value: "nova" },
      ],
    });
    const href = smartPlaylistHref("electronic nova", { chips: [chips[0]], text: "nova" });
    const params = new URL(href, "http://x").searchParams;
    expect(params.get("name")).toBe("electronic nova");
    expect(parseRulesParam(params.get("rules"))).toEqual(withText);
    expect(parseRulesParam("{bad")).toBeNull();
    expect(parseRulesParam(JSON.stringify({ match: "some", rules: [] }))).toBeNull();
  });
});
