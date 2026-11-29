import { describe, expect, it } from "vitest";
import type { ApiTrack, DiscoveryCandidate, DiscoverySourceInfo, WishlistSourceCandidate } from "@/lib/api/types";
import {
  authorizedSources,
  candidateActions,
  candidateGenres,
  confidenceWords,
  DEFAULT_DISCOVERY_PREFERENCES,
  discoverySourceGroups,
  feedbackMessage,
  interestSupport,
  matchWords,
  missingSections,
  originalModeText,
  preferenceProblems,
  ruleResultText,
  sectionHeading,
  wishlistActions,
  wishlistBusy,
  WISHLIST_STATUS,
} from "./external";

const candidate = (over: Partial<DiscoveryCandidate> = {}, rec: Partial<DiscoveryCandidate["recording"]> = {}) =>
  ({
    id: "c1",
    section: "because",
    seed: "Nova Lines",
    score: 0.8,
    confidence: null,
    reasons: [],
    providers: ["deezer"],
    status: "new",
    related_track_id: null,
    local_track: null,
    wishlisted: false,
    recording: { id: "r1", title: "Song", artists: ["Band"], album: null, duration_ms: 1, release_year: 2024, explicit: false, artwork_url: null, preview_url: "https://cdn/p.mp3", genres: [], links: [{ provider: "deezer", name: "Deezer", url: "https://deezer.com/x" }], local_track_id: null, ...rec },
    ...over,
  }) as DiscoveryCandidate;

describe("sections", () => {
  it("uses the server's title (with its seed) and falls back by type", () => {
    expect(sectionHeading({ title: "Because you play Nova Lines", section: "because", seed: "Nova Lines" })).toBe("Because you play Nova Lines");
    expect(sectionHeading({ title: "", section: "because", seed: "Kestrel" })).toBe("Because you play Kestrel");
    expect(sectionHeading({ title: "", section: "trending_genres", seed: "Synthwave" })).toBe("Trending in Synthwave");
    expect(sectionHeading({ title: "", section: "something_new", seed: null })).toBe("something new");
    expect(sectionHeading({ title: "", section: "favorite_era", seed: "1980s" })).toBe("Rediscover your favorite era: the 1980s");
    expect(sectionHeading({ title: "", section: "unheard_albums", seed: null })).toBe("Albums you haven’t heard");
  });

  it("says which sections need a source this server lacks", () => {
    const none = { languages: false, eras: false, similar_songs: false, moods: false, periods: true };
    expect(missingSections(none)).toEqual(["“Similar to your favorite songs”", "“Rediscover your favorite era”", "music in your languages"]);
    expect(missingSections({ languages: true, eras: true, similar_songs: true, moods: true, periods: true })).toEqual([]);
    expect(missingSections(undefined)).toEqual([]);
  });
});

describe("what a suggestion offers", () => {
  it("offers getting music only for remote recordings, and acquiring only with permission", () => {
    const remote = candidateActions(candidate(), { canAcquire: false });
    expect(remote).toEqual(["preview", "open_service", "wishlist", "find_source", "add_to_playlist", "heard", "own", "like", "dislike", "more", "less", "not_interested", "hide_artist"]);
    expect(candidateActions(candidate(), { canAcquire: true })).toContain("acquire");
    expect(candidateActions(candidate({ wishlisted: true }), { canAcquire: true })).not.toContain("wishlist");
  });

  it("links a local recording and offers its video only when it has one", () => {
    const local = { id: "t1", has_video: true } as unknown as ApiTrack;
    const actions = candidateActions(candidate({ local_track: local }, { preview_url: null }), { canAcquire: true });
    expect(actions).toEqual(["open_local", "open_service", "video", "add_to_playlist", "like", "dislike", "more", "less", "not_interested", "hide_artist"]);
    expect(candidateActions(candidate({ local_track: { ...local, has_video: false } }), { canAcquire: true })).not.toContain("video");
    expect(candidateActions(candidate({ section: "artists_like" }), { canAcquire: false })).toContain("follow_artist");
  });

  it("offers a remote recording's video only when MusicBrainz can be asked for it", () => {
    expect(candidateActions(candidate({}, { can_find_video: true }), { canAcquire: false })).toContain("video");
    expect(candidateActions(candidate({}, { can_find_video: false }), { canAcquire: false })).not.toContain("video");
  });

  it("offers hiding the genres a suggestion is known to be in", () => {
    const genreSection = candidate({ section: "trending_genres", seed: "Synthwave" }, { genres: ["synthwave", "Darkwave"] });
    expect(candidateGenres(genreSection)).toEqual(["Synthwave", "Darkwave"]);
    expect(candidateActions(genreSection, { canAcquire: false })).toContain("hide_genre");
    expect(candidateGenres(candidate())).toEqual([]);
    expect(candidateActions(candidate(), { canAcquire: false })).not.toContain("hide_genre");
  });

  it("confirms feedback in words that match what it does", () => {
    expect(feedbackMessage("hide", "Synthwave", "genre")).toBe("Music in Synthwave won’t be suggested again.");
    expect(feedbackMessage("hide", "Band", "artist")).toBe("Band won’t be suggested again.");
    expect(feedbackMessage("more", "Song")).toContain("rank higher");
    expect(feedbackMessage("dislike", "Song")).toContain("won’t be suggested");
  });

  it("puts confidence in words", () => {
    expect(confidenceWords(0.9)).toBe("Likely match");
    expect(confidenceWords(0.6)).toBe("Possible match");
    expect(confidenceWords(0.2)).toBe("Unlikely match");
    expect(confidenceWords(null)).toBe("");
  });
});

describe("originals", () => {
  it("says what happens to originals of a version type", () => {
    expect(originalModeText("wishlist", "Nightcore")).toBe("Originals of nightcore: added to your wishlist automatically.");
    expect(originalModeText("suggest", null)).toBe("Originals: suggested here.");
    expect(originalModeText("auto", "Cover")).toContain("requested automatically");
    expect(originalModeText("disabled", "Cover")).toBe("Originals of cover: not looked for.");
  });
});

describe("the wishlist", () => {
  it("labels every state and allows what each state permits", () => {
    for (const s of ["interested", "searching", "source_available", "awaiting_approval", "queued", "processing", "added", "unavailable", "dismissed"]) expect(WISHLIST_STATUS[s]).toBeTruthy();
    expect(wishlistActions("interested", { canAcquire: true })).toEqual(["find_source", "acquire", "acquire_url", "note", "dismiss", "delete"]);
    expect(wishlistActions("interested", { canAcquire: false })).not.toContain("acquire");
    expect(wishlistActions("dismissed", { canAcquire: true })).toEqual(["restore", "delete"]);
    expect(wishlistActions("queued", { canAcquire: true })).toEqual(["note"]);
    expect(wishlistActions("unavailable", { canAcquire: true })).toEqual(["find_source", "acquire_url", "note", "dismiss", "delete"]);
    expect(wishlistBusy(["added", "queued"])).toBe(true);
    expect(wishlistBusy(["added", "unavailable"])).toBe(false);
  });
});

describe("discovery sources and signals", () => {
  const source = (id: string, discovery: boolean, enabled: boolean, reason: string | null = null): DiscoverySourceInfo => ({ id, name: id, discovery, enabled, offers: [], reason });

  it("lists only services that can suggest music, and says why the others aren't there", () => {
    const groups = discoverySourceGroups([source("deezer", true, true), source("lastfm", true, false, "Needs a key."), source("spotify", false, true, "Metadata only."), source("local", false, true, "Library.")]);
    expect(groups.usable.map((s) => s.id)).toEqual(["deezer"]);
    expect(groups.off.map((s) => s.id)).toEqual(["lastfm"]);
    expect(groups.unable.map((s) => s.id)).toEqual(["spotify"]);
  });

  it("disables languages honestly when no source can use them", () => {
    const off = { languages: false, eras: false, similar_songs: false, moods: false, periods: true };
    expect(interestSupport("languages", off)).toEqual({ enabled: false, note: expect.stringContaining("Not available") });
    expect(interestSupport("languages", { ...off, languages: true }).enabled).toBe(true);
    expect(interestSupport("periods", off).note).toContain("release year");
    expect(interestSupport("periods", { ...off, eras: true }).note).toContain("era section");
    expect(interestSupport("genres", off)).toEqual({ enabled: true, note: null });
  });
});

describe("found sources and rules", () => {
  const found = (url: string, authorized: boolean): WishlistSourceCandidate => ({ url, provider: "youtube", provider_name: "YouTube", title: "Song", artist: null, channel: null, duration_s: 200, score: 91.6, authorized, note: null });

  it("keeps only authorized sources as requestable", () => {
    expect(authorizedSources({ source_candidates: [found("a", true), found("b", false)] }).map((c) => c.url)).toEqual(["a"]);
    expect(authorizedSources({})).toEqual([]);
    expect(matchWords(91.6)).toBe("92% match");
  });

  it("explains a rule run, including a full quota", () => {
    expect(ruleResultText({ people: 1, requested: 2, skipped: 1 })).toBe("Ran: 2 requested for 1 person, 1 skipped.");
    expect(ruleResultText({ people: 0, requested: 0, skipped: 0, quota_full: 1 })).toContain("storage quota");
  });
});

describe("discovery preferences", () => {
  it("checks limits, the overrides table and interests", () => {
    expect(preferenceProblems(DEFAULT_DISCOVERY_PREFERENCES, ["nightcore"])).toEqual({});
    const bad = preferenceProblems(
      { ...DEFAULT_DISCOVERY_PREFERENCES, reverse_max_per_composition: 0, auto_per_day: 51, min_confidence: 0.4, original_overrides: { mystery: "auto" }, interests: { genres: Array.from({ length: 51 }, (_, i) => `g${i}`) } },
      ["nightcore"],
    );
    expect(bad).toEqual({ "interests.genres": "Up to 50.", reverse_max_per_composition: "From 1 to 20.", auto_per_day: "From 0 to 50.", min_confidence: "From 0.5 to 1.", reverse_types: "Unknown version type: mystery." });
  });
});
