import { describe, expect, it } from "vitest";
import { tmItem, tmReference } from "@/components/timemachine/shared/test-fixtures";
import { busiestMonth, erasOfArtist, quietPeriods, releaseText, timelineHeights, yearTicks } from "./journeys";
import { isRecord, pointTrackIds, recordAlbum, recordArtists, yearsAgo } from "./library";
import { actionHref, offeredActions, reasonOptions, requirementItem, type MissingItem } from "./missing";
import { chronological, stepText, vaultRevisionsHref, versionLabel, versionSpan, versionValueText, type PlaylistVersion } from "./playlists";
import { changeWords, compareHeadlines, headline, isJobAnswer, jobReport, jobReportId, regenerateSpec, rewindOwnKey, sourcesText } from "./rewind";

describe("artist journeys", () => {
  const timeline = [
    { month: "2017-11", plays: 4 },
    { month: "2017-12", plays: 0 },
    { month: "2018-01", plays: 10 },
    { month: "2018-02", plays: 0 },
    { month: "2018-03", plays: 0 },
    { month: "2018-04", plays: 0 },
    { month: "2018-05", plays: 0 },
    { month: "2018-06", plays: 2 },
    { month: "2018-07", plays: 0 },
  ];

  it("finds quiet stretches of at least three months and the month you came back", () => {
    expect(quietPeriods(timeline)).toEqual([{ start: "2018-02", end: "2018-05", months: 4, back: "2018-06" }]);
    expect(quietPeriods(timeline, 1).map((q) => q.start)).toEqual(["2017-12", "2018-02"]);
    expect(quietPeriods([{ month: "2020-01", plays: 0 }, { month: "2020-02", plays: 3 }])).toEqual([]);
  });

  it("scales bars to the busiest month and marks years", () => {
    expect(busiestMonth(timeline)).toEqual({ month: "2018-01", plays: 10 });
    expect(busiestMonth([{ month: "2018-01", plays: 0 }])).toBeNull();
    expect(timelineHeights([{ plays: 5 }, { plays: 10 }, { plays: 0 }])).toEqual([0.5, 1, 0]);
    expect(timelineHeights([{ plays: 0 }])).toEqual([0]);
    expect(yearTicks(timeline)).toEqual([
      { index: 0, year: "2017" },
      { index: 2, year: "2018" },
    ]);
  });

  it("words release dates", () => {
    expect(releaseText("1997")).toBe("1997");
    expect(releaseText("1997-05")).toBe("May 1997");
    expect(releaseText(null)).toBe("Release date unknown");
    expect(releaseText("1997-05-12")).toContain("1997");
  });

  it("finds the eras where an artist mattered", () => {
    const era = (id: string, key: string, plays: number) => ({ id, spec: `era:${id}`, title: id, start_day: "2019-01-01", end_day: "2019-06-30", status: "accepted", signals: { top_artists: { items: [{ key, label: "X", plays, share: 0.25 }] } } });
    expect(erasOfArtist([era("e1", "a1", 30), era("e2", "a2", 5), era("e3", "a1", 0)], "a1").map((e) => e.era.id)).toEqual(["e1"]);
  });
});

describe("missing recordings", () => {
  const missing = (over: Partial<MissingItem> = {}): MissingItem => ({
    ...tmReference(0, "deleted"),
    missing: { reason: "deleted", reason_label: "Deleted from your library", plays: 12, listened_ms: 0, first_played_on: null, last_played_on: null, alternatives: [] },
    actions: [],
    ...over,
  });

  it("maps the server's actions to the pages that take them", () => {
    const item = missing();
    expect(actionHref({ action: "search", method: "GET", path: "/search", query: { q: "Song A Artist" } }, item)).toBe("/search?q=Song%20A%20Artist");
    expect(actionHref({ action: "storage", method: "GET", path: "/tracks/abc/quality/storage" }, item)).toBe("/tracks/abc");
    expect(actionHref({ action: "resolve_identity", method: "GET", path: "/migration/reviews" }, item)).toBe("/migration/reviews?kind=unmatched_recording");
    expect(actionHref({ action: "recycle_bin", method: "POST", path: "/vault/recycle-bin/e/restore" }, item)).toBe("/vault/recycle-bin");
    expect(actionHref({ action: "acquire", method: "POST", path: "/me/wishlist/w/acquire" }, item)).toBe("/wishlist");
    expect(actionHref({ action: "wishlist", method: "POST", path: "/timemachine/missing-recordings/k/wishlist" }, item)).toBeNull();
  });

  it("adds a collection requirement only as the server names it", () => {
    const requirement = (items: unknown[]): MissingItem["actions"][number] => ({ action: "collection_requirement", method: "POST", path: "/collections/{collection_id}/requirements", needs: ["collection_id"], body: { items } });
    const external = missing({ actions: [requirement([{ external_recording_id: "x1", title: "Gone", artist: "Someone" }])] });
    expect(requirementItem(external)).toEqual({ external_recording_id: "x1", title: "Gone", artist: "Someone" });
    expect(requirementItem(missing({ actions: [requirement([{ track_id: "abc" }])] }))).toEqual({ track_id: "abc" });
    expect(offeredActions(missing({ actions: [requirement([{ track_id: "abc" }])] })).map((a) => a.action)).toEqual(["collection_requirement"]);
    expect(requirementItem(missing({ actions: [requirement([{ title: "Gone" }])] }))).toBeNull();
    expect(requirementItem(missing())).toBeNull();
    const offered = offeredActions(
      missing({
        actions: [
          { action: "search", method: "GET", path: "/search", query: { q: "x" } },
          { action: "collection_requirement", method: "POST", path: "/collections/{collection_id}/requirements", needs: ["collection_id"] },
          { action: "approve_alternative", method: "POST", path: "/timemachine/substitutions" },
          { action: "something_new", method: "POST", path: "/x" },
          { action: "ignore", method: "POST", path: "/timemachine/missing-recordings/k/ignore" },
        ],
      }),
    );
    expect(offered.map((a) => a.action)).toEqual(["search", "ignore"]);
  });

  it("offers every reason with its count", () => {
    const options = reasonOptions({ deleted: 3 });
    expect(options).toHaveLength(6);
    expect(options[0]).toEqual({ value: "deleted", label: "Deleted", count: 3 });
    expect(options[1].count).toBe(0);
  });
});

describe("historical playlists", () => {
  const v = (over: Partial<PlaylistVersion>): PlaylistVersion => ({ id: "r1", kind: "revision", number: 1, name: "Mix", entries: 3, valid_from: null, valid_until: "2026-06-09T10:00:00Z", from_known: false, source: "user", summary: null, significant: false, ...over });

  it("orders versions oldest first and words them", () => {
    const now = v({ id: null, kind: "current", number: null, valid_from: "2026-06-09T10:00:00Z", valid_until: null });
    expect(chronological([now, v({})]).map((x) => x.kind)).toEqual(["revision", "current"]);
    expect(versionSpan(v({}))).toMatch(/^Until .* \(when it began isn’t known\)$/);
    expect(versionSpan(v({ valid_from: "2026-06-01T10:00:00Z" }))).toMatch(/^From .* until /);
    expect(versionSpan(now)).toMatch(/\(as it is now\)$/);
    expect(versionSpan(v({ id: null, kind: "deleted", valid_until: null }))).toBe("As it was when deleted");
    expect(versionValueText(v({ entries: 1 }), 0, 3)).toMatch(/^Version 1 of 3: Until .*, 1 entry$/);
    expect(versionLabel(now)).toBe("The playlist now");
  });

  it("links Vault's restore for the right kind of playlist", () => {
    expect(vaultRevisionsHref({ id: "p1", smart: false })).toBe("/vault/revisions?entity_type=playlist&entity_id=p1");
    expect(vaultRevisionsHref({ id: "p1", smart: true })).toBe("/vault/revisions?entity_type=smart_playlist&entity_id=p1");
  });

  it("says what a change did", () => {
    expect(stepText({ at: "x", added: 3, removed: 1, moved: 0, fields: ["name"] })).toBe("3 added, 1 removed, name changed");
    expect(stepText({ at: "x", added: 0, removed: 0, moved: 0, fields: [] })).toBe("No change to its entries");
  });
});

describe("historical library", () => {
  it("reads catalog records and track ids", () => {
    expect(pointTrackIds([tmItem(0), tmReference(1)])).toEqual(["t0"]);
    expect(recordArtists({ artists: ["A", { id: "x", name: "B" }, "0b9e5c40-1111-4222-8333-944455556666"] })).toBe("A, B");
    expect(recordArtists({ artists: null })).toBeNull();
    expect(recordAlbum({ album: { title: "Album" } })).toBe("Album");
    expect(recordAlbum({ album: "0b9e5c40-1111-4222-8333-944455556666" })).toBeNull();
    expect(isRecord({ id: "a", name: "A", kind: "albums", exists_now: true })).toBe(true);
    expect(isRecord(tmItem(0))).toBe(false);
    expect(yearsAgo(1, new Date(2026, 11, 13))).toBe("2025-12-13");
  });
});

describe("historical Rewind", () => {
  it("finds Rewind's own report for years, months and weeks only", () => {
    expect(rewindOwnKey("year:2019")).toBe("2019");
    expect(rewindOwnKey("month:2019-05")).toBe("2019-05");
    expect(rewindOwnKey("week:2019-W07")).toBe("2019-W07");
    expect(rewindOwnKey("season:2019-summer")).toBeNull();
    expect(rewindOwnKey("range:2019-01-01..2019-02-01")).toBeNull();
    expect(rewindOwnKey(null)).toBeNull();
  });

  it("builds a saved report again over the same days", () => {
    const period = (kind: string, spec: string) => ({ spec, kind, start_day: "2021-11-28", end_day: "2021-12-27", days: 30, label: "x", precision: "day", partial: false, partial_reasons: [], subject_id: null });
    const report = (kind: string, spec: string) => ({ period: { key: "custom", start: null, end: null, first_day: "2021-11-28", last_day: "2021-12-27", days: 30, tz: "UTC" }, historical: { period: period(kind, spec), title: "t", tz: "UTC", coverage: { state: "sufficient", warnings: [], counts: {}, covered_days: 30, days: 30 }, sources: [] } });
    expect(regenerateSpec(report("year", "year:2021"))).toBe("year:2021");
    expect(regenerateSpec(report("ago", "ago:5y"))).toBe("range:2021-11-28..2021-12-27");
  });

  it("compares headline numbers", () => {
    const totals = (plays: number) => ({ totals: { listening_ms: plays * 60_000, plays, completed: 0, skips: 0, tracks: 1, artists: 1, albums: 1, active_days: 1 } });
    const rows = compareHeadlines(headline(totals(10)), headline(totals(15)));
    expect(rows.find((r) => r.key === "plays")).toMatchObject({ before: 10, after: 15, change: 5 });
    expect(rows.find((r) => r.key === "minutes")?.after).toBe(15);
    expect(changeWords(5)).toBe("+5");
    expect(changeWords(-3)).toBe("−3");
    expect(changeWords(0)).toBe("No change");
  });

  it("reads jobs and sources", () => {
    expect(isJobAnswer({ job: { id: "j", status: "queued" } })).toBe(true);
    expect(isJobAnswer({ available: true })).toBe(false);
    expect(jobReport({ report: { available: true } })).toEqual({ available: true });
    expect(jobReport({})).toBeNull();
    expect(jobReportId({ report_id: "r" })).toBe("r");
    expect(sourcesText([{ key: "native", kind: "native", name: "Played in Sonara", plays: 10 }, { key: "s", kind: "imported", name: "Spotify", plays: 1 }])).toBe("Sonara: 10 plays · Spotify: 1 play");
    expect(sourcesText([])).toBeNull();
  });
});
