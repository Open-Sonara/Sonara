import { describe, expect, it, vi } from "vitest";
import { tmItem, tmReference } from "@/components/timemachine/shared/test-fixtures";
import { boostTexts, forgottenApi, forgottenLine, lastPlayedText, peakText, recentText, stateText, uncertainText, type ForgottenItem } from "./forgotten";
import { agoText, monthLabel, monthSpan, nextOffset, playsText, precisionNote, renumber, timesText } from "./lists";
import { byYear, firstKnownText, milestoneDetail, milestoneHeading, milestoneHref, milestoneSource, milestoneWhen } from "./milestones";

describe("W2 list helpers", () => {
  it("renumbers pages from 0 in the order shown", () => {
    const out = renumber([[tmItem(0), tmItem(1)], [tmItem(0)]]);
    expect(out.map((i) => i.position)).toEqual([0, 1, 2]);
  });

  it("finds the next page's offset, or none when everything is loaded", () => {
    expect(nextOffset({ offset: 0, limit: 50, total: 120, items: new Array(50) })).toBe(50);
    expect(nextOffset({ offset: 100, limit: 50, total: 120, items: new Array(20) })).toBeUndefined();
    expect(nextOffset({ offset: 0, limit: 50, total: 10, items: [] })).toBeUndefined();
  });

  it("says months, spans and ages in words", () => {
    expect(monthLabel("2017-03")).toBe("March 2017");
    expect(monthLabel("2017-03", "short")).toBe("Mar 2017");
    expect(monthLabel("nonsense")).toBe("nonsense");
    expect(monthSpan("2017-03", "2018-02")).toBe("March 2017 to February 2018");
    expect(monthSpan("2017-03", "2017-03")).toBe("March 2017");
    expect(agoText(0)).toBe("today");
    expect(agoText(1)).toBe("1 day ago");
    expect(agoText(21)).toBe("3 weeks ago");
    expect(agoText(200)).toBe("6 months ago");
    expect(agoText(400)).toBe("about a year ago");
    expect(agoText(2000)).toBe("about 5 years ago");
    expect(agoText(null)).toBeNull();
    expect(precisionNote("day")).toBe("known only to the day");
    expect(precisionNote("second")).toBeNull();
    expect(playsText(1)).toBe("1 play");
    expect(playsText(1234)).toBe("1,234 plays");
    expect(timesText(1)).toBe("once");
    expect(timesText(2)).toBe("twice");
    expect(timesText(42)).toBe("42 times");
  });
});

describe("forgotten favorites", () => {
  const evidence = { kinds: ["played"], plays: 80, peak: { start: "2017-03", end: "2018-02", plays: 80 }, last_played_on: "2019-05-03", days_since: 2000, recent_plays: 0 };
  const item = (over: Partial<ForgottenItem["forgotten"]> = {}): ForgottenItem => ({
    ...tmItem(0, { evidence }),
    forgotten: { id: "f", state: "candidate", score: 1, uncertain: false, uncertain_reason: null, uncertain_message: null, surfaced_at: null, rediscovered_at: null, dismissed_at: null, computed_at: null, ...over },
  });

  it("says then and now from the evidence, never that you forgot", () => {
    expect(peakText(evidence)).toBe("Played 80 times from March 2017 to February 2018");
    expect(lastPlayedText(evidence)).toMatch(/^Last played .*2019, about 5 years ago$/);
    expect(recentText({ recent_plays: 0 }, 180)).toBe("No plays in the last 180 days");
    expect(recentText({ recent_plays: 2 }, null)).toBe("2 plays recently");
    const line = forgottenLine(item(), 180) ?? "";
    expect(line).toContain("Played 80 times");
    expect(line).toContain("No plays in the last 180 days");
    expect(line.toLowerCase()).not.toContain("forgot");
  });

  it("lists what else makes it a favorite", () => {
    expect(boostTexts({ rating: 5, rating_label: "Your rating today", playlists: 2 })).toEqual(["Your rating today: 5 of 5", "In 2 of your playlists"]);
    expect(boostTexts({ playlists: 1 })).toEqual(["In 1 of your playlists"]);
    expect(boostTexts({ favorite_since: "2018-01-02T10:00:00Z" })[0]).toMatch(/^A favorite since /);
  });

  it("gives the uncertainty message and the state's words", () => {
    expect(uncertainText(item())).toBeNull();
    expect(uncertainText(item({ uncertain: true, uncertain_message: "Listening history is turned off, so recent plays aren't recorded." }))).toContain("turned off");
    expect(uncertainText(item({ uncertain: true }))).toBe("Your recent listening may not all be in Sonara.");
    expect(stateText(item({ state: "dismissed", dismissed_at: "2026-01-02T00:00:00Z" }).forgotten)).toMatch(/^Dismissed on /);
    expect(stateText(item().forgotten)).toBeNull();
  });

  it("leaves the default state out of the query", async () => {
    const calls: unknown[] = [];
    const { api } = await import("@/lib/api/client");
    const spy = vi.spyOn(api, "get").mockImplementation(async (path, options) => {
      calls.push([path, options]);
      return {} as never;
    });
    await forgottenApi.list({ state: "active", period: "", limit: 50, offset: 0 });
    await forgottenApi.list({ state: "dismissed", uncertain: false });
    expect(calls[0]).toEqual(["/timemachine/forgotten-favorites", { query: { period: undefined, state: undefined, uncertain: undefined, limit: 50, offset: 0 } }]);
    expect((calls[1] as [string, { query: Record<string, unknown> }])[1].query).toMatchObject({ state: "dismissed", uncertain: false });
    spy.mockRestore();
  });
});

describe("milestones", () => {
  const base = { id: "m", kind: "plays_100", title: "100th play", label: "100th play", subject_kind: "track", subject_id: "t1", day: "2019-05-03", occurred_at: "2019-05-03T10:00:00Z", precision: "second", first_known: false, source_key: "native", imported: false, evidence: {}, item: null, notified_at: null };

  it("names, dates and sources a milestone", () => {
    expect(milestoneHeading(base)).toBe("100th play");
    expect(milestoneHeading({ title: "First known listen of an artist", label: "Björk" })).toBe("First known listen of an artist: Björk");
    expect(milestoneWhen({ day: "2019-05-03", precision: "day" })).toMatch(/2019 \(known only to the day\)$/);
    expect(milestoneSource(base)).toBe("From plays in Sonara");
    expect(milestoneSource({ ...base, imported: true })).toBe("Includes imported listening history");
    expect(milestoneSource({ ...base, kind: "first_playlist" })).toBeNull();
  });

  it("says what a milestone rests on", () => {
    expect(milestoneDetail({ kind: "top_day", evidence: { day: "2019-05-03", plays: 87 } })).toBe("87 plays that day");
    expect(milestoneDetail({ kind: "longest_session", evidence: { minutes: 185.5, plays: 41 } })).toBe("3 h 6 min, 41 plays");
    expect(milestoneDetail({ kind: "longest_session", evidence: { minutes: 45, plays: 9 } })).toBe("45 min, 9 plays");
    expect(milestoneDetail({ kind: "first_favorite", evidence: { entity_type: "album" } })).toBe("An album");
    expect(milestoneDetail({ kind: "plays_100", evidence: {} })).toBeNull();
  });

  it("links a milestone's subject", () => {
    expect(milestoneHref({ ...base, kind: "first_artist", subject_id: "a1", artist_id: "a1" }, true)).toBe("/time-machine/artists/a1");
    expect(milestoneHref({ ...base, kind: "first_artist", subject_id: "a1", artist_id: "a1" }, false)).toBe("/artists/a1");
    expect(milestoneHref({ ...base, kind: "first_artist", subject_id: "a1" }, true)).toBeNull(); // not in the library
    expect(milestoneHref({ ...base, kind: "first_playlist", subject_id: "p1" }, true)).toBe("/playlists/p1");
    expect(milestoneHref({ ...base, kind: "first_favorite", subject_id: "x", album_id: "x", evidence: { entity_type: "album" } }, true)).toBe("/albums/x");
    expect(milestoneHref({ ...base, kind: "first_favorite", subject_id: "t", track_id: "t", evidence: { entity_type: "track" } }, true)).toBe("/tracks/t");
    expect(milestoneHref({ ...base, kind: "first_favorite", subject_id: "a", artist_id: "a", evidence: { entity_type: "artist" } }, true)).toBe("/artists/a");
    expect(milestoneHref({ ...base, kind: "plays_100" }, true)).toBeNull();
  });

  it("groups by year and words first known listens", () => {
    const groups = byYear([{ day: "2018-01-01" }, { day: "2018-05-01" }, { day: "2019-02-02" }]);
    expect(groups.map((g) => [g.year, g.items.length])).toEqual([["2018", 2], ["2019", 1]]);
    expect(firstKnownText({ day: "2019-05-03", precision: "second" })).toMatch(/^First known listen: .*2019$/);
    expect(firstKnownText(null)).toBeNull();
  });
});

describe("fixtures", () => {
  it("keeps references unplayable", () => {
    expect(tmReference(1).playable).toBe(false);
  });
});

describe("W2 pages in the center's nav", () => {
  it("lists every W2 page once it's built, the historical library too (its recovery points need vault.use)", async () => {
    const { visibleTimeMachineSections } = await import("./nav");
    const w2 = ["forgotten", "firstListens", "artists", "missing", "library", "rewind"];
    const listener = visibleTimeMachineSections({ permissions: ["library.stream"] }).map((s) => s.key as string);
    expect(listener).toEqual(expect.arrayContaining(w2));
    // playlist versions are Sonara Vault's: the server refuses them without vault.use, so the entry is hidden too
    expect(listener).not.toContain("playlists");
    const withVault = visibleTimeMachineSections({ permissions: ["library.stream", "vault.use"] }).map((s) => s.key as string);
    expect(withVault).toEqual(expect.arrayContaining([...w2, "playlists"]));
  });
});
