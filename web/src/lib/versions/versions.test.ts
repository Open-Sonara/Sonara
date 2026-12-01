import { describe, expect, it } from "vitest";
import type { ApiTrack, TrackVersionType, VersionPreferences, VersionType } from "@/lib/api/types";
import { compareRows, evidenceWords, orderedBadges, preferenceProblems, spreadVersions } from "./versions";

const vt = (slug: string, status: string): TrackVersionType => ({ slug, status, origin: "auto", confidence: null, evidence: null });
const catalog = [
  { slug: "nightcore", category: "derivative" },
  { slug: "live", category: "performance" },
  { slug: "remastered", category: "release" },
] as VersionType[];

describe("version badges", () => {
  it("puts confirmed first, then suggestions, by category; hides rejected", () => {
    const out = orderedBadges([vt("remastered", "confirmed"), vt("nightcore", "suggested"), vt("live", "confirmed"), vt("cover", "rejected")], catalog);
    expect(out.map((t) => `${t.slug}:${t.status}`)).toEqual(["live:confirmed", "remastered:confirmed", "nightcore:suggested"]);
  });
});

describe("evidence in words", () => {
  it("explains each kind of evidence", () => {
    expect(evidenceWords({ same_artist: true, original_artist_named: ["Nova Lines"], tempo: { kind: "nightcore", bpm_ratio: 1.25 }, fingerprint: 0.91 }, "title")).toEqual([
      "Same artist",
      "The title names the original artist (Nova Lines)",
      "Tempo and pitch changed together (+25%), like a nightcore edit",
      "The audio fingerprints match (91%)",
    ]);
    expect(evidenceWords({ tempo: { kind: "slowed", bpm_ratio: 0.8 } }, "title")).toEqual(["The tempo changed (-20%), like a slowed edit"]);
    expect(evidenceWords({ title: "x" }, "title")).toEqual(["Only the title matches"]);
    expect(evidenceWords({ title: "afterglow", same_artist: true }, "title")).toEqual(["Same song title (“afterglow”)", "Same artist"]);
    expect(evidenceWords(null, "musicbrainz")).toEqual(["MusicBrainz links them"]);
    expect(evidenceWords(null, "user")).toEqual(["Linked by a person"]);
    expect(evidenceWords({ discovery: "acquired_original" }, "acquired_original")).toEqual(["Acquired as its original"]);
    expect(evidenceWords({ found_in_library: true }, "library_original")).toEqual(["Found in the library as its original"]);
  });
});

describe("compare view", () => {
  it("lines two recordings up and marks the differences", () => {
    const t = (over: Partial<ApiTrack>) => ({ title: "X", artists: [{ id: "a", name: "Nova" }], album: null, duration_ms: 200_000, year: 2020, genres: [], version_types: [], format: { codec: "mp3", bitrate_kbps: 320, lossless: false }, ...over }) as unknown as ApiTrack;
    const rows = compareRows(t({}), t({ version_types: ["nightcore"], duration_ms: 160_000 }), catalog);
    expect(rows.find((r) => r.label === "Version")).toMatchObject({ a: "Original", b: "Nightcore", differs: true });
    expect(rows.find((r) => r.label === "Duration")).toMatchObject({ a: "3:20", b: "2:40", differs: true });
    expect(rows.find((r) => r.label === "Artists")?.differs).toBe(false);
  });
});

describe("keeping versions apart when shuffling", () => {
  it("spreads recordings of a song by at least the gap when possible, never dropping any", () => {
    const items = ["a1", "a2", "a3", ...Array.from({ length: 20 }, (_, i) => `x${i}`)];
    const out = spreadVersions(items, (s) => (s.startsWith("a") ? "song-a" : s), 8);
    expect(out).toHaveLength(items.length);
    expect(new Set(out)).toEqual(new Set(items));
    const positions = out.map((s, i) => (s.startsWith("a") ? i : -1)).filter((i) => i >= 0);
    for (let i = 1; i < positions.length; i++) expect(positions[i] - positions[i - 1]).toBeGreaterThanOrEqual(8);
  });

  it("does its best when there isn't room, and keeps the first item in place", () => {
    const items = ["a1", "a2", "b1", "a3"];
    const out = spreadVersions(items, (s) => s[0], 8, 1);
    expect(out[0]).toBe("a1");
    expect(out).toHaveLength(4);
    expect(out.slice(1)).toEqual(["b1", "a2", "a3"]);
    expect(spreadVersions(["x", "y"], () => null)).toEqual(["x", "y"]);
  });
});

describe("version preferences", () => {
  const base: VersionPreferences = { mode: "include_all", preferred_types: [], excluded_types: [], explicit: "any", separate_versions: false, substitute_in_imports: false };
  it("needs a preferred type for prefer_types, and no type both preferred and excluded", () => {
    expect(preferenceProblems({ ...base })).toEqual({});
    expect(preferenceProblems({ ...base, mode: "prefer_types" })).toHaveProperty("preferred_types");
    expect(preferenceProblems({ ...base, mode: "prefer_types", preferred_types: ["live"], excluded_types: ["live"] })).toHaveProperty("excluded_types");
  });
});
