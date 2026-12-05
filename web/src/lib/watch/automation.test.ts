import { describe, expect, it } from "vitest";
import { type Profile, profileProblems, sourceText } from "@/lib/collections/monitoring";
import { BUILT } from "./built/automation";
import {
  actionTypeLabel,
  chainLines,
  deletedText,
  effectiveRows,
  type EffectiveExplain,
  levelText,
  limitText,
  parseOffsets,
  splitProfiles,
  WATCH_DATA_TEXT,
  WATCH_INSIGHTS,
  watchInsightSections,
  watchInsightText,
  watchSummary,
} from "./automation";

function profile(over: Partial<Profile>): Profile {
  return {
    id: "p", name: "P", description: null, scope: "personal", origin: "user", official_key: null, official: false, needs_review: false, reviewed_at: null, editable: true,
    settings: {}, used_by: { artists: 0, collections: 0 }, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", ...over,
  };
}

const explain: EffectiveExplain = {
  subject: null,
  profile_id: "d",
  limits: {},
  chain: [
    { level: "default_profile", profile_id: "d", name: "Release Day Collector", official_key: "release_day_collector", applied: true },
    { level: "library", profile_id: null, name: null, applied: true },
    { level: "server", profile_id: null, name: null, applied: true },
  ],
  settings: {
    acquisition_mode: { value: "wishlist", source: "default_profile", limited: "acquisition_permission" },
    actions: { value: { album: "wishlist", older_release: "notify" }, source: "default_profile", limited: "acquisition_permission" },
    reminder_offsets: { value: [1, 0], source: "default_profile" },
    video_policy: { value: "notify", source: "server" },
    max_acquisitions_per_week: { value: 10, source: "default_profile", limited: "server_limit" },
    preferred_language: { value: null, source: "server" },
  },
};

describe("effective settings", () => {
  it("say what applies, where it comes from and what lowered it", () => {
    const rows = Object.fromEntries(effectiveRows(explain).map((r) => [r.key, r]));
    expect(Object.keys(rows)).toEqual(["acquisition_mode", "actions", "reminder_offsets", "video_policy", "max_acquisitions_per_week"]);
    expect(rows.acquisition_mode).toMatchObject({ value: "Add to wishlist", source: "Your default monitoring profile (Release Day Collector)" });
    expect(rows.acquisition_mode.limited).toContain("can’t request downloads");
    expect(rows.actions.value).toBe("Albums: Add to wishlist · Older releases found later: Notify only");
    expect(rows.reminder_offsets.value).toBe("1 day before, on the day");
    expect(rows.video_policy).toMatchObject({ value: "Notify only", source: "Server default", limited: null });
    expect(rows.max_acquisitions_per_week.limited).toBe("Lowered to the server’s limit.");
  });

  it("explain each level and the ones skipped", () => {
    expect(levelText("follow_profile", "Albums only")).toBe("The artist’s profile (Albums only)");
    expect(levelText("target")).toBe("Set on this target");
    expect(chainLines([{ level: "follow_profile", profile_id: "x", name: "Imported", applied: false, skipped: "needs_review" }, { level: "library", profile_id: null, name: null, applied: false }]).map((l) => l.state)).toEqual(["skipped", "empty"]);
    expect(limitText("acquisition_mode")).toBe("Lowered to what the acquisition mode allows.");
    expect(limitText(null)).toBeNull();
    // Collections' own effective views name the new levels too
    expect(sourceText("default_profile")).toBe("Your default monitoring profile");
    expect(sourceText("follow_profile", "Mine")).toBe("From profile Mine");
  });
});

describe("profiles", () => {
  it("split official, yours and shared", () => {
    const items = [profile({ id: "o", official: true, scope: "system", editable: false }), profile({ id: "m" }), profile({ id: "s", scope: "system" })];
    const groups = splitProfiles(items);
    expect([groups.official, groups.yours, groups.shared].map((g) => g.map((p) => p.id))).toEqual([["o"], ["m"], ["s"]]);
  });

  it("parse reminder offsets", () => {
    expect(parseOffsets("0, 7 1")).toEqual({ values: [7, 1, 0], error: null });
    expect(parseOffsets("  ")).toEqual({ values: undefined, error: null });
    expect(parseOffsets("1, x").error).toMatch(/whole numbers/);
    expect(parseOffsets("400").error).toMatch(/0 to 365/);
    expect(parseOffsets("1,2,3,4,5,6").error).toBe("At most five reminders.");
  });

  it("check Watch keys before saving", () => {
    expect(profileProblems("Mine", { reminder_offsets: [Number.NaN], regions: ["gb"], refresh_priority: 500 }, null)).toMatchObject({
      reminder_offsets: expect.any(String),
      regions: expect.any(String),
      refresh_priority: expect.any(String),
    });
    expect(profileProblems("Mine", { reminder_offsets: [7, 0], regions: ["GB"], refresh_priority: -5 }, null)).toEqual({});
  });

  it("summarise Watch keys", () => {
    expect(watchSummary({ actions: { album: "auto" }, video_policy: "wishlist", reminder_offsets: [1, 0] })).toBe("Albums: Acquire automatically · Videos: Add to wishlist · Reminders 1, 0 days before");
    expect(watchSummary({ reminders: false })).toBe("No reminders");
    expect(watchSummary({})).toBeNull();
    expect(actionTypeLabel("sped_up")).toBe("Sped-up versions");
    expect(actionTypeLabel("broadcast")).toBe("Broadcast");
  });

  it("list the profiles page once it works", () => {
    expect(BUILT).toEqual(["profiles"]);
  });
});

describe("your Watch data", () => {
  it("say what deleting removes", () => {
    expect(WATCH_DATA_TEXT.history.description).toContain("What you follow and monitor stays");
    expect(WATCH_DATA_TEXT.all.description).toContain("never their music");
    expect(deletedText({ history: 3, reminders: 1, follows: 0, preferences: 0 })).toBe("Deleted 3 history entries, 1 reminder.");
    expect(deletedText({ history: 0 })).toBe("There was nothing to delete.");
    // every count the server returns (scope all)
    expect(deletedText({ history: 1, video_discoveries: 2, follows: 1, preferences: 1, generated_playlists: 2 })).toBe(
      "Deleted 1 history entry, 2 music videos found for you, 1 followed artist, your Watch preferences. 2 generated playlists are now ordinary smart playlists.",
    );
    expect(deletedText({ history: 0, preferences: 0, generated_playlists: 1 })).toBe("1 generated playlist is now an ordinary smart playlist.");
  });
});

describe("Rewind", () => {
  it("keep discovery, acquisition and playback apart", () => {
    const sections = watchInsightSections({
      discovery: [{ type: "watch_artists_followed", count: 2 }, { nope: true }],
      acquisition: "x",
      playback: [{ type: "watch_release_to_listen", releases: 2, median_days: 1, fastest: { title: "Neon Rain", days: 0 } }],
    });
    expect(sections.discovery).toHaveLength(1);
    expect(sections.acquisition).toEqual([]);
    expect(watchInsightText(sections.playback[0])).toEqual({ title: "From release to your first listen", value: "1 day", detail: "Fastest: Neon Rain (the same day)" });
    expect(watchInsightSections(null)).toEqual({ discovery: [], acquisition: [], playback: [] });
    expect(watchInsightText({ type: "watch_unknown" })).toBeNull();
  });

  it("offer every card to turn off", () => {
    for (const insight of WATCH_INSIGHTS) expect(watchInsightText({ type: insight.type })).not.toBeNull();
    expect(new Set(WATCH_INSIGHTS.map((i) => i.type)).size).toBe(10);
  });
});
