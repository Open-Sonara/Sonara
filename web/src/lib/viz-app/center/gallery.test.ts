import { describe, expect, it } from "vitest";
import { vizCapabilities, vizPreset } from "../fixtures";
import { filterCount, filtering, filterSearch, hiddenCategories, kinds, matches, NO_FILTERS, presetByline, presetMarks, readFilters, shelves, sorted, weightOf } from "./gallery";
import type { GalleryPreset } from "./types";

const preset = (over: Partial<GalleryPreset> = {}) => vizPreset(over as never) as GalleryPreset;
const marks = (over: Partial<GalleryPreset["marks"]>) => ({ ...vizPreset().marks, ...over });

describe("a card's marks", () => {
  it("always say how it moves, and only what's worth knowing besides", () => {
    expect(presetMarks(preset()).map((m) => m.label)).toEqual(["Calm"]);
    const busy = presetMarks(preset({ motion: "high", flashing: "strong", requirements: { backends: ["webgl2"], cost: 80 } }));
    expect(busy.map((m) => [m.label, m.tone])).toEqual([
      ["Fast", "neutral"],
      ["Flashes strongly", "bad"],
      ["Heavy", "neutral"],
      ["Needs WebGL", "neutral"],
    ]);
    expect(presetMarks(preset({ flashing: "mild" }))[1]).toMatchObject({ label: "May flash a little", tone: "warning" });
  });

  it("weigh presets by what they cost to draw", () => {
    expect(weightOf(preset({ requirements: { cost: 10 } }))).toBe("light");
    expect(weightOf(preset({ requirements: { cost: 45 } }))).toBe("medium");
    expect(weightOf(preset({ requirements: { cost: 60 } }))).toBe("heavy");
    expect(weightOf(preset({ requirements: {} }))).toBe("light");
  });

  it("say who it's by", () => {
    expect(presetByline(preset())).toBe("By Sonara");
    expect(presetByline(preset({ origin: "module", shared_by: "Lights kit" }))).toBe("From Lights kit");
    expect(presetByline(preset({ origin: "own", mine: false, shared_by: "Kim" }))).toBe("Shared by Kim");
    expect(presetByline(preset({ origin: "own", mine: true, author: "", visibility: "private" }))).toBe("Yours");
    expect(presetByline(preset({ origin: "import", mine: true, author: "Ana", visibility: "server" }))).toBe("By Ana · shared here");
  });
});

describe("filters", () => {
  it("come from the address and go back to it, leaving out defaults and odd values", () => {
    const params = new URLSearchParams("q=night&category=space&motion=low&flashing=none&light=1&shows=artwork,nope,text&show=favorites&sort=calm&preset=builtin%3Aaurora");
    const filters = readFilters(params);
    expect(filters).toEqual({ q: "night", category: "space", motion: "low", flashing: "none", light: true, shows: ["artwork", "text"], section: "favorites", sort: "calm" });
    expect(filterSearch(filters, params)).toBe("?preset=builtin%3Aaurora&q=night&category=space&motion=low&flashing=none&light=1&shows=artwork%2Ctext&show=favorites&sort=calm");
    expect(readFilters(new URLSearchParams("category=../x&motion=wild&sort=?"))).toEqual(NO_FILTERS);
    expect(filterSearch(NO_FILTERS)).toBe("");
    expect(filtering(NO_FILTERS)).toBe(false);
    expect(filterCount(filters)).toBe(6);
  });

  it("find words in names, makers, kinds and tags, whatever the accents", () => {
    const p = preset({ name: "Café lumière", author: "Zoë", tags: ["warm"], category: "space" });
    const label = (id: string) => (id === "space" ? "3D" : id);
    expect(matches(p, { ...NO_FILTERS, q: "cafe LUMIERE" }, label)).toBe(true);
    expect(matches(p, { ...NO_FILTERS, q: "zoe 3d warm" }, label)).toBe(true);
    expect(matches(p, { ...NO_FILTERS, q: "cold" }, label)).toBe(false);
  });

  it("keep what moves and flashes at most this much, is light, and shows what was asked", () => {
    const calm = preset({ motion: "low", flashing: "none", requirements: { cost: 10, groups: ["artwork"] } });
    const wild = preset({ ref: "builtin:wild", motion: "high", flashing: "mild", requirements: { cost: 90, groups: ["video"] } });
    const keep = (f: Partial<typeof NO_FILTERS>) => [calm, wild].filter((p) => matches(p, { ...NO_FILTERS, ...f })).map((p) => p.ref);
    expect(keep({ motion: "medium" })).toEqual([calm.ref]);
    expect(keep({ flashing: "none" })).toEqual([calm.ref]);
    expect(keep({ flashing: "mild" })).toEqual([calm.ref, wild.ref]);
    expect(keep({ light: true })).toEqual([calm.ref]);
    expect(keep({ shows: ["video"] })).toEqual([wild.ref]);
  });

  it("sort by name, use, calm, weight and age; Sonara's order is the server's", () => {
    const a = preset({ ref: "preset:a", name: "b", motion: "high", requirements: { cost: 5 }, created_at: "2026-01-01T00:00:00Z", marks: marks({ last_used_at: "2026-12-01T00:00:00Z" }) });
    const b = preset({ ref: "preset:b", name: "A", motion: "still", requirements: { cost: 50 }, created_at: "2026-06-01T00:00:00Z", marks: marks({ last_used_at: null }) });
    const refs = (sort: Parameters<typeof sorted>[1]) => sorted([a, b], sort).map((p) => p.ref);
    expect(refs("recommended")).toEqual(["preset:a", "preset:b"]);
    expect(refs("name")).toEqual(["preset:b", "preset:a"]);
    expect(refs("recent")).toEqual(["preset:a", "preset:b"]);
    expect(refs("calm")).toEqual(["preset:b", "preset:a"]);
    expect(refs("light")).toEqual(["preset:a", "preset:b"]);
    expect(refs("newest")).toEqual(["preset:b", "preset:a"]);
  });
});

describe("the first view", () => {
  it("has rows for what was used, favorites, one's own and what's shared, and the kinds there are", () => {
    const list = [
      preset({ ref: "builtin:aurora", category: "abstract", marks: marks({ last_used_at: "2026-12-01T00:00:00Z" }) }),
      preset({ ref: "builtin:minimal", category: "spectrum", marks: marks({ favorite: true }) }),
      preset({ ref: "preset:mine", origin: "own", mine: true, category: "spectrum" }),
      preset({ ref: "preset:theirs", origin: "own", mine: false, shared_by: "Kim", category: "newkind" }),
    ];
    const rows = shelves(list);
    expect(rows.map((r) => [r.key, r.presets.map((p) => p.ref)])).toEqual([
      ["recent", ["builtin:aurora"]],
      ["favorites", ["builtin:minimal"]],
      ["mine", ["preset:mine"]],
      ["shared", ["preset:theirs"]],
    ]);
    expect(rows[0]).toMatchObject({ title: "Continue with", all: { section: "recent", sort: "recent" } });
    expect(shelves([preset({})])).toEqual([]);
    expect(kinds(list, vizCapabilities().categories).map((k) => [k.id, k.label, k.count])).toEqual([
      ["spectrum", "Spectrum", 2],
      ["abstract", "Abstract", 1],
      ["newkind", "newkind", 1],
    ]);
  });

  it("names the kinds switched off", () => {
    expect(hiddenCategories(["abstract"], vizCapabilities().categories)).toEqual(["Abstract"]);
  });
});
