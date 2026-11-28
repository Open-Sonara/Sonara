import { describe, expect, it } from "vitest";
import type { ApiTrack, DiscoveryCandidate } from "@/lib/api/types";
import { candidateActions, confidenceWords, DEFAULT_DISCOVERY_PREFERENCES, originalModeText, preferenceProblems, sectionHeading, wishlistActions, wishlistBusy, WISHLIST_STATUS } from "./external";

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
  });
});

describe("what a suggestion offers", () => {
  it("offers getting music only for remote recordings, and acquiring only with permission", () => {
    const remote = candidateActions(candidate(), { canAcquire: false });
    expect(remote).toEqual(["preview", "open_service", "wishlist", "find_source", "heard", "own", "more", "less", "not_interested", "hide_artist"]);
    expect(candidateActions(candidate(), { canAcquire: true })).toContain("acquire");
    expect(candidateActions(candidate({ wishlisted: true }), { canAcquire: true })).not.toContain("wishlist");
  });

  it("links a local recording and offers its video only when it has one", () => {
    const local = { id: "t1", has_video: true } as unknown as ApiTrack;
    const actions = candidateActions(candidate({ local_track: local }, { preview_url: null }), { canAcquire: true });
    expect(actions).toEqual(["open_local", "open_service", "video", "more", "less", "not_interested", "hide_artist"]);
    expect(candidateActions(candidate({ local_track: { ...local, has_video: false } }), { canAcquire: true })).not.toContain("video");
    expect(candidateActions(candidate({ section: "artists_like" }), { canAcquire: false })).toContain("follow_artist");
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
