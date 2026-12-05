import { beforeEach, describe, expect, it, vi } from "vitest";
import { ARTIST_WATCH_PARTS } from "@/components/watch/artist/artist-watch-panel";
import { sourceSettingsProblem, SOURCE_SETTINGS } from "@/components/watch/settings/sources";
import { WATCH_SETTINGS_PARTS } from "@/components/watch/settings/settings-page";
import { watchKeys } from "./api";
import { BUILT } from "./built/sources";
import { BUILT_PAGES, visibleWatchSections } from "./nav";
import {
  filtersText,
  keywordList,
  matchesText,
  moduleFilters,
  refreshText,
  searchFilters,
  searchProblem,
  sourcesApi,
  sourcesKeys,
  targetPage,
  usageText,
} from "./sources";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

describe("monitoring targets client", () => {
  it("calls the documented endpoints", async () => {
    await sourcesApi.kinds();
    await sourcesApi.list({ kind: "label", limit: 50, cursor: null });
    await sourcesApi.create({ kind: "feed", subject: { url: "https://label.example/feed" }, filters: {} });
    await sourcesApi.update(ID, { filters: { roles: ["producer"] } });
    await sourcesApi.pause(ID);
    await sourcesApi.resume(ID);
    await sourcesApi.refresh(ID);
    await sourcesApi.archive(ID);
    await sourcesApi.matches(ID, { limit: 20, cursor: "abc" });
    await sourcesApi.labels("night label");
    await sourcesApi.activity(ID);
    expect(calls).toEqual([
      { method: "get", path: "/watch/target-kinds" },
      { method: "get", path: "/watch/targets?kind=label&limit=50" },
      { method: "post", path: "/watch/targets", body: { kind: "feed", subject: { url: "https://label.example/feed" }, filters: {} } },
      { method: "patch", path: `/watch/targets/${ID}`, body: { filters: { roles: ["producer"] } } },
      { method: "post", path: `/watch/targets/${ID}/pause`, body: undefined },
      { method: "post", path: `/watch/targets/${ID}/resume`, body: undefined },
      { method: "post", path: `/watch/targets/${ID}/refresh`, body: undefined },
      { method: "delete", path: `/watch/targets/${ID}` },
      { method: "get", path: `/watch/targets/${ID}/matches?limit=20&cursor=abc` },
      { method: "get", path: "/watch/labels/search?q=night+label&limit=10" },
      { method: "get", path: `/watch/artist-activity?artist_id=${ID}` },
    ]);
  });

  it("keeps every key under the targets root, so a refetch after any change refreshes them all", () => {
    const keys: (readonly unknown[])[] = [sourcesKeys.kinds, sourcesKeys.list({ kind: "label" }), sourcesKeys.lists, sourcesKeys.matches(ID), sourcesKeys.labels("x"), sourcesKeys.activity(ID), sourcesKeys.server];
    for (const key of keys) expect(key.slice(0, 2)).toEqual([...watchKeys.targets]);
    expect(sourcesKeys.list({ kind: "label" })).not.toEqual(sourcesKeys.list({ kind: "feed" }));
  });
});

describe("building targets", () => {
  it("drops empty search filters, defaults the provider and checks what the server would refuse", () => {
    const filters = searchFilters({ provider: "", genre: " shoegaze ", tag: "", country: "de", date_from: "2026" });
    expect(filters).toEqual({ provider: "musicbrainz", genre: "shoegaze", country: "DE", date_from: "2026" });
    expect(searchProblem(filters)).toBeNull();
    expect(searchProblem(searchFilters({ date_from: "2026", country: "DE" }))).toMatch(/genre, tag, label or version type/);
    expect(searchProblem(searchFilters({ label: "Warp", version_type: "cover" }))).toMatch(/can’t be combined/);
    expect(searchProblem(searchFilters({ provider: "deezer", label: "Warp", genre: "jazz" }))).toMatch(/Deezer/);
    expect(searchProblem(searchFilters({ provider: "deezer", label: "Warp" }))).toBeNull();
  });

  it("types a module target's fields and requires the required ones", () => {
    const fields = {
      label: { type: "string" as const, title: "Label", required: true },
      pages: { type: "integer" as const, title: "Pages" },
      ratio: { type: "number" as const, title: "Ratio" },
      vinyl: { type: "boolean" as const, title: "Vinyl only" },
    };
    expect(moduleFilters(fields, { label: " Night ", pages: "3", ratio: "0.5", vinyl: true })).toEqual({ filters: { label: "Night", pages: 3, ratio: 0.5, vinyl: true }, errors: {} });
    expect(moduleFilters(fields, { pages: "2.5" }).errors).toEqual({ label: "Required.", pages: "A whole number." });
    expect(moduleFilters(fields, { label: "x", ratio: "much" }).errors).toEqual({ ratio: "A number." });
    expect(moduleFilters(fields, { label: "x", pages: "" }).filters).toEqual({ label: "x" });
  });

  it("reads feed keywords once each, whatever their case", () => {
    expect(keywordList(" vinyl, Tour ,, tour, pre-order ")).toEqual(["vinyl", "Tour", "pre-order"]);
    expect(keywordList("")).toEqual([]);
  });
});

describe("describing targets", () => {
  it("says what each kind's filters keep", () => {
    expect(filtersText({ kind: "label", filters: {} })).toBe("Every release");
    expect(filtersText({ kind: "label", filters: { primary_types: ["album", "ep"], date_from: "2026" } })).toBe("Albums, EPs · from 2026");
    expect(filtersText({ kind: "composition", filters: { types: ["cover", "sped_up"], min_confidence: 0.8 } })).toBe("Covers, Sped up · at least 80% sure");
    expect(filtersText({ kind: "credit_role", filters: { roles: ["producer", "featured"] } })).toBe("Producer, Featured");
    expect(filtersText({ kind: "feed", filters: { keywords: ["vinyl"] } })).toBe("Items mentioning vinyl");
    expect(filtersText({ kind: "search", filters: { provider: "deezer", version_type: "sped_up" } })).toBe("version type: sped up (Deezer)");
    expect(filtersText({ kind: "module", filters: { label: "Night" } })).toBe("label: Night");
  });

  it("counts, usage and refresh answers in words", () => {
    expect([matchesText(null), matchesText(0), matchesText(1), matchesText(4)]).toEqual([null, "Nothing found yet", "1 match", "4 matches"]);
    expect(usageText({ count: 3, maximum: 25 }, "labels")).toBe("3 of 25 labels");
    expect(refreshText({ job: { id: ID, state: "queued" } })).toMatch(/within the request budget/);
    expect(refreshText({ checked_at: new Date().toISOString() })).toMatch(/^Checked .*the next check comes on schedule\.$/);
    expect([targetPage("composition"), targetPage("search"), targetPage("feed")]).toEqual(["/watch/compositions", "/watch/searches", "/watch/targets"]);
  });
});

describe("what WS adds to the Watch center", () => {
  it("lists its three pages for people who may monitor", () => {
    expect([...BUILT]).toEqual(["compositions", "searches", "targets"]);
    for (const key of BUILT) expect(BUILT_PAGES.has(key)).toBe(true);
    const keys = (permissions: string[]) => visibleWatchSections({ permissions } as never, new Set(BUILT)).map((s) => s.key);
    expect(keys(["library.stream", "collections.use"])).toEqual(["compositions", "searches", "targets"]);
    expect(keys(["library.stream"])).toEqual([]); // monitoring needs collections.use
  });

  it("makes its settings section and artist panel part available", () => {
    expect(WATCH_SETTINGS_PARTS.find((p) => p.heading === "Labels, credits, searches and feeds")?.available).toBe(true);
    expect(ARTIST_WATCH_PARTS.find((p) => p.heading === "Collaborations and credits")?.available).toBe(true);
  });

  it("checks the server limits before saving them", () => {
    const valid = Object.fromEntries(SOURCE_SETTINGS.map((s) => [s.key, String(s.min)]));
    expect(sourceSettingsProblem(valid)).toBeNull();
    expect(sourceSettingsProblem({ ...valid, search_min_interval_hours: "12" })).toMatch(/Hours between runs of a search/);
    expect(sourceSettingsProblem({ ...valid, max_labels_per_user: "" })).toMatch(/Labels per person/);
  });
});
