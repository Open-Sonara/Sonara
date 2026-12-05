import { beforeEach, describe, expect, it, vi } from "vitest";
import { collectionKeys } from "./api";
import {
  changedFields,
  cleanSettings,
  enrollmentProblems,
  exportFileName,
  limitedText,
  matchesPreset,
  monitoringApi,
  monitoringKeys,
  parseProfileJson,
  profileFieldErrors,
  profileProblems,
  profilesApi,
  profileSummary,
  releaseDateText,
  reviewLine,
  type CollectionServerSettings,
  SERVER_NUMBER_FIELDS,
  serverSettingsProblems,
  settingNote,
  sourceText,
  usageText,
  usedByText,
  eventsWithOff,
} from "./monitoring";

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
const LIMITS = { max_acquisitions_per_week: 40, max_storage_gb: 25, min_confidence: 0.9, refresh_interval_hours: 168, max_versions_per_composition: 3 };

describe("monitoring client", () => {
  it("calls the documented endpoints", async () => {
    await monitoringApi.artist(ID);
    await monitoringApi.monitorArtist(ID, { mode: "studio" });
    await monitoringApi.updateArtist(ID, { existing: null });
    await monitoringApi.unmonitorArtist(ID);
    await monitoringApi.refreshArtist(ID);
    await monitoringApi.album(ID);
    await monitoringApi.monitorAlbum(ID, { mode: "selected" });
    await monitoringApi.unmonitorAlbum(ID);
    await monitoringApi.monitoredArtists({ limit: 50, cursor: null });
    await monitoringApi.monitoredReleases({ cursor: "abc" });
    await monitoringApi.upcoming();
    await monitoringApi.preferences();
    await monitoringApi.savePreferences({ digest_frequency: null });
    await monitoringApi.serverSettings();
    expect(calls).toEqual([
      { method: "get", path: `/artists/${ID}/monitoring` },
      { method: "post", path: `/artists/${ID}/monitor`, body: { mode: "studio" } },
      { method: "patch", path: `/artists/${ID}/monitoring`, body: { existing: null } },
      { method: "delete", path: `/artists/${ID}/monitor` },
      { method: "post", path: `/artists/${ID}/refresh-discography`, body: undefined },
      { method: "get", path: `/albums/${ID}/monitoring` },
      { method: "post", path: `/albums/${ID}/monitor`, body: { mode: "selected" } },
      { method: "delete", path: `/albums/${ID}/monitor` },
      { method: "get", path: "/me/monitored-artists?limit=50" },
      { method: "get", path: "/me/monitored-releases?cursor=abc" },
      { method: "get", path: "/releases/upcoming" },
      { method: "get", path: "/me/collection-preferences" },
      { method: "put", path: "/me/collection-preferences", body: { digest_frequency: null } },
      { method: "get", path: "/settings/collections" },
    ]);
  });

  it("calls the profile endpoints", async () => {
    await profilesApi.list();
    await profilesApi.options();
    await profilesApi.create({ name: "Mine", settings: {} });
    await profilesApi.update(ID, { reviewed: true });
    await profilesApi.export(ID);
    await profilesApi.import({ format: "sonara-collection-profile" });
    await profilesApi.import({ format: "sonara-collection-profile" }, "Renamed");
    await profilesApi.apply(ID, { library: true });
    await profilesApi.remove(ID);
    expect(calls).toEqual([
      { method: "get", path: "/collection-profiles" },
      { method: "get", path: "/collection-profiles/options" },
      { method: "post", path: "/collection-profiles", body: { name: "Mine", settings: {} } },
      { method: "patch", path: `/collection-profiles/${ID}`, body: { reviewed: true } },
      { method: "get", path: `/collection-profiles/${ID}/export` },
      { method: "post", path: "/collection-profiles/import", body: { content: { format: "sonara-collection-profile" } } },
      { method: "post", path: "/collection-profiles/import", body: { content: { format: "sonara-collection-profile" }, name: "Renamed" } },
      { method: "post", path: `/collection-profiles/${ID}/apply`, body: { artist_ids: [], album_ids: [], collection_ids: [], library: true } },
      { method: "delete", path: `/collection-profiles/${ID}` },
    ]);
  });

  it("keys everything under the collections prefix", () => {
    for (const key of [monitoringKeys.all, monitoringKeys.artist(ID), monitoringKeys.preferences, monitoringKeys.profiles, monitoringKeys.upcoming]) expect(key[0]).toBe(collectionKeys.all[0]);
  });
});

describe("where settings come from", () => {
  it("names each level", () => {
    expect(sourceText("artist")).toBe("Set for this artist");
    expect(sourceText("release")).toBe("Set for this release");
    expect(sourceText("profile", "Album Collector")).toBe("From profile Album Collector");
    expect(sourceText("profile")).toBe("From its profile");
    expect(sourceText("library")).toBe("Your library default");
    expect(sourceText("server")).toBe("Server default");
    expect(sourceText("mode")).toBe("From the mode");
  });

  it("says why a setting was lowered", () => {
    expect(limitedText(null)).toBeNull();
    expect(limitedText("acquisition_permission")).toMatch(/can’t request downloads/);
    expect(limitedText("auto_acquire_disabled")).toMatch(/automatic acquisition is off/);
    expect(limitedText("manual_mode")).toMatch(/Suggest only/);
    expect(limitedText("something_new")).toBe("Lowered by a server limit.");
    expect(settingNote({ source: "library", limited: "auto_acquire_disabled" })).toBe("Your library default. Lowered to Ask for approval: automatic acquisition is off on this server.");
    expect(settingNote(undefined)).toBe("");
  });
});

describe("mode presets", () => {
  it("knows when toggles make a mode custom", () => {
    expect(matchesPreset("full", { existing: true, future: true, alternatives: false, videos: false })).toBe(true);
    expect(matchesPreset("full", { existing: true, future: true, alternatives: true, videos: false })).toBe(false);
    expect(matchesPreset("future", { existing: false, future: true, alternatives: false, videos: false })).toBe(true);
    expect(matchesPreset("studio", { existing: true, future: true, alternatives: false, videos: false }, ["album"])).toBe(true);
    expect(matchesPreset("studio", { existing: true, future: true, alternatives: false, videos: false }, ["album", "ep"])).toBe(false);
    expect(matchesPreset("custom", { existing: false, future: false, alternatives: true, videos: true })).toBe(true);
  });

  it("sends only what changed", () => {
    expect(changedFields({ a: 1, b: [1, 2], c: "x" }, { a: 1, b: [1, 2, 3], c: "y" })).toEqual({ b: [1, 2, 3], c: "y" });
  });
});

describe("words", () => {
  it("writes announced dates at their precision", () => {
    expect(releaseDateText("2027-03-12", "day")).toBe("12 March 2027");
    expect(releaseDateText("2027-03", "month")).toBe("March 2027");
    expect(releaseDateText("2027", "year")).toBe("2027");
    expect(releaseDateText("2027-03-12")).toBe("12 March 2027");
    expect(releaseDateText(null)).toBe("Date not announced");
  });

  it("counts usage and profile use", () => {
    expect(usageText(3, 50, "monitored artists")).toBe("3 of 50 monitored artists");
    expect(usageText(1200, 10000, "monitored releases")).toBe("1,200 of 10,000 monitored releases");
    expect(usedByText({ artists: 2, collections: 1 })).toBe("Used by 2 artists and 1 collection");
    expect(usedByText({ artists: 0, collections: 0 })).toBe("Not used yet");
  });

  it("summarizes profiles and names their files", () => {
    expect(profileSummary({})).toBe("Inherits everything");
    expect(profileSummary({ mode: "studio", acquisition_mode: "suggest", exclusions: { presets: ["karaoke", "live_albums"] } })).toBe("Studio albums · Acquisition: Suggest only · 2 exclusions");
    expect(exportFileName("Album Collector!")).toBe("album-collector.sonara-profile.json");
    expect(exportFileName("???")).toBe("profile.sonara-profile.json");
  });
});

describe("profile checks", () => {
  it("needs a name and stays within the server's limits", () => {
    expect(profileProblems("", {}, LIMITS)).toEqual({ name: "Enter a name." });
    expect(profileProblems("Fine", {}, LIMITS)).toEqual({});
    const problems = profileProblems(
      "Too much",
      { max_acquisitions_per_week: 100, max_storage_gb: 500, min_confidence: 0.6, refresh_interval_hours: 24, max_versions_per_composition: 9, quality: { min_bitrate_kbps: 8 }, preferred_language: "english" },
      LIMITS,
    );
    expect(Object.keys(problems).sort()).toEqual(["max_acquisitions_per_week", "max_storage_gb", "max_versions_per_composition", "min_bitrate_kbps", "min_confidence", "preferred_language", "refresh_interval_hours"]);
    expect(problems.max_acquisitions_per_week).toBe("The server allows at most 40 a week.");
    expect(problems.min_confidence).toBe("Enter a value from 0.9 to 1.");
    // 0 GB on the server means no extra limit
    expect(profileProblems("Big", { max_storage_gb: 5000 }, { ...LIMITS, max_storage_gb: 0 })).toEqual({});
    expect(profileProblems("Lang", { preferred_language: "pt-BR" }, LIMITS)).toEqual({});
  });

  it("maps server field errors onto the form", () => {
    expect(profileFieldErrors({ "settings.quality.min_bitrate_kbps": ["too low"], name: ["taken"] })).toEqual({ min_bitrate_kbps: "too low", name: "taken" });
  });

  it("drops unset values before sending", () => {
    expect(cleanSettings({ mode: "full", existing: undefined, quality: { lossless: undefined, min_bitrate_kbps: null }, storage: { replicate: true }, max_storage_gb: Number.NaN, versions: [] })).toEqual({
      mode: "full",
      storage: { replicate: true },
      versions: [],
    });
  });

  it("reads pasted profiles and review lines", () => {
    expect(parseProfileJson(' {"format": "sonara-collection-profile"} ')).toEqual({ format: "sonara-collection-profile" });
    expect(() => parseProfileJson("")).toThrow("Paste a profile or choose a file.");
    expect(() => parseProfileJson("{nope")).toThrow(/isn’t valid JSON/);
    expect(reviewLine("acquisition_mode lowered")).toBe("acquisition_mode lowered");
    expect(reviewLine({ field: "acquisition_mode", message: "auto became suggest" })).toBe("acquisition_mode: auto became suggest");
    expect(reviewLine({ key: "storage.location_id" })).toBe("storage.location_id");
  });
});

describe("preference and server checks", () => {
  it("checks enrollment ranges", () => {
    expect(enrollmentProblems({ min_plays: 50, min_albums: 3 })).toEqual({});
    expect(enrollmentProblems({ min_plays: 0, min_albums: 1, playlist_ids: Array.from({ length: 21 }, (_, i) => String(i)), genres: Array.from({ length: 21 }, () => "x") })).toEqual({
      min_plays: "Enter a whole number from 1 to 100,000.",
      min_albums: "Enter a whole number from 2 to 100.",
      playlist_ids: "Choose at most 20 playlists.",
      genres: "Enter at most 20 genres.",
    });
  });

  it("checks the server's ranges and that people's limits stay within the server's", () => {
    const ok = Object.fromEntries(SERVER_NUMBER_FIELDS.map((f) => [f.key, f.min])) as unknown as CollectionServerSettings;
    Object.assign(ok, { max_auto_acquisitions_per_day: 25, max_auto_acquisitions_per_week: 100, max_auto_acquisitions_per_user_day: 10, max_auto_acquisitions_per_user_week: 40 });
    expect(serverSettingsProblems(ok)).toEqual({});
    const bad = { ...ok, refresh_interval_hours: 2, max_auto_acquisitions_per_user_day: 30, min_match_confidence: 0.95 };
    const problems = serverSettingsProblems(bad);
    expect(Object.keys(problems).sort()).toEqual(["max_auto_acquisitions_per_user_day", "refresh_interval_hours"]);
    expect(serverSettingsProblems({ ...ok, max_auto_acquisitions_per_day: 200 }).max_auto_acquisitions_per_day).toBe("Can’t be more than the weekly limit.");
  });
});

describe("a profile's notification kinds", () => {
  it("changes one group of kinds and keeps the other's (Collections' and Sonara Watch's share `events`)", () => {
    const collections = ["new_release", "album_completed"];
    const watch = ["release_announced", "music_video"];
    const stored = { music_video: false, album_completed: false };
    // Turning a Collections kind back on keeps Watch's choice.
    expect(eventsWithOff(stored, collections, ["new_release", "album_completed"])).toEqual({ music_video: false });
    // Turning a Watch kind off keeps Collections' choice.
    expect(eventsWithOff(stored, watch, [])).toEqual({ album_completed: false, release_announced: false, music_video: false });
    expect(eventsWithOff({ music_video: false }, watch, watch)).toBeUndefined();
    expect(eventsWithOff(undefined, collections, ["album_completed"])).toEqual({ new_release: false });
  });
});
