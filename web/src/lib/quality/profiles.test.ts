import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  blankRule,
  blankTier,
  cleanSettings,
  type CodecOption,
  desiredTier,
  dropIndex,
  moveItem,
  newlyDestructive,
  previewLines,
  profileFieldErrors,
  profileSummary,
  QUALITY_SETTING_GROUPS,
  qualityProfileKeys,
  qualityProfilesApi,
  qualitySettingsApi,
  qualitySettingsProblems,
  type QualityProfileSettings,
  type QualitySettings,
  ruleSummary,
  settingsProblems,
  sourceSentence,
  type Tier,
  tierKey,
} from "./profiles";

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
const TRACK = "0193a2b4-0000-7000-8000-0000000000t1";

const CODECS: CodecOption[] = [
  { key: "flac", label: "FLAC", lossless: true, guideline_kbps: null },
  { key: "alac", label: "ALAC", lossless: true, guideline_kbps: null },
  { key: "opus", label: "Opus", lossless: false, guideline_kbps: 128 },
  { key: "mp3", label: "MP3", lossless: false, guideline_kbps: 256 },
];

function tier(key: string, kind: Tier["kind"], rule: Partial<Tier["rules"][number]> = {}): Tier {
  return { key, label: key[0].toUpperCase() + key.slice(1), kind, rules: [{ ...blankRule(), ...rule }] };
}

function settings(tiers: Tier[], over: Partial<QualityProfileSettings> = {}): QualityProfileSettings {
  return {
    tiers,
    fallback: { mode: "temporary", minimum_tier: null },
    monitoring: { enabled: false, policy: "until_preferred", target_tier: null, max_attempts: null },
    improvement: { min_tier_steps: 1, bitrate_step_pct: 50, integrity: true, compatibility: true, require_approval: false },
    mastering: { preference: "keep_current", cross_mastering: "ask" },
    integrity_min: "not_failed",
    authenticity_min: "not_suspected",
    replacement: null,
    retention: { policy: null, days: null, keep_versions: null, protection: null },
    ...over,
  };
}

const LADDER = [tier("lossless", "preferred", { codecs: ["flac", "alac"], lossless: true }), tier("high", "acceptable", { codecs: ["opus", "mp3"], min_bitrate_kbps: { opus: 128, mp3: 256 } }), tier("fallback", "temporary", { codecs: ["opus", "mp3"] })];

describe("the client", () => {
  it("calls the profile, assignment and track endpoints", async () => {
    await qualityProfilesApi.list();
    await qualityProfilesApi.get(ID);
    await qualityProfilesApi.create({ name: "Mine", settings: settings(LADDER) });
    await qualityProfilesApi.update(ID, { name: "Renamed" });
    await qualityProfilesApi.remove(ID);
    await qualityProfilesApi.copy(ID, { scope: "system" });
    await qualityProfilesApi.review(ID);
    await qualityProfilesApi.exportFile(ID);
    await qualityProfilesApi.importFile({ format: "sonara.quality_profile" }, "");
    await qualityProfilesApi.preview(settings(LADDER), 100);
    await qualityProfilesApi.personal();
    await qualityProfilesApi.setPersonal(null);
    await qualityProfilesApi.assignments({ target_kind: "genre" });
    await qualityProfilesApi.assign({ target_kind: "server", profile_id: ID });
    await qualityProfilesApi.unassign(ID);
    await qualityProfilesApi.effective([ID, TRACK]);
    await qualityProfilesApi.track(TRACK);
    await qualityProfilesApi.setTrackProfile(TRACK, null);
    await qualityProfilesApi.acceptFallback(TRACK, false);
    await qualityProfilesApi.approveFallback(TRACK);
    await qualitySettingsApi.get();
    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "get /quality/profiles",
      `get /quality/profiles/${ID}`,
      "post /quality/profiles",
      `patch /quality/profiles/${ID}`,
      `delete /quality/profiles/${ID}`,
      `post /quality/profiles/${ID}/copy`,
      `post /quality/profiles/${ID}/review`,
      `get /quality/profiles/${ID}/export`,
      "post /quality/profiles/import",
      "post /quality/profiles/preview",
      "get /quality/personal-profile",
      "put /quality/personal-profile",
      "get /quality/assignments?target_kind=genre",
      "put /quality/assignments",
      `delete /quality/assignments/${ID}`,
      `get /quality/effective?track_id=${ID}&track_id=${TRACK}`,
      `get /tracks/${TRACK}/quality`,
      `put /tracks/${TRACK}/quality/profile`,
      `post /tracks/${TRACK}/quality/accept-fallback`,
      `post /tracks/${TRACK}/quality/approve-fallback`,
      "get /settings/quality",
    ]);
    expect(calls[8].body).toEqual({ content: { format: "sonara.quality_profile" }, name: undefined });
    expect(calls[11].body).toEqual({ profile_id: null });
    expect(calls[18].body).toEqual({ permanent: false });
  });

  it("keeps its keys under the Quality root (the Flow picker's list is beside them)", () => {
    expect(qualityProfileKeys.list.slice(0, 2)).toEqual(["quality", "profiles"]);
    expect(qualityProfileKeys.list).not.toEqual(["quality", "profiles", "options"]);
  });
});

describe("the tier editor's moves", () => {
  it("moves an item and clamps at the ends", () => {
    expect(moveItem(["a", "b", "c"], 2, -1)).toEqual(["a", "c", "b"]);
    expect(moveItem(["a", "b", "c"], 0, 1)).toEqual(["b", "a", "c"]);
    expect(moveItem(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
    expect(moveItem(["a", "b", "c"], 1, 10)).toEqual(["a", "c", "b"]);
  });

  it("drops a dragged item where the pointer is", () => {
    const mids = [50, 150, 250];
    expect(dropIndex(10, mids, 2)).toBe(0);
    expect(dropIndex(160, mids, 0)).toBe(1);
    expect(dropIndex(400, mids, 0)).toBe(2);
    expect(dropIndex(100, mids, 1)).toBe(1);
  });

  it("derives unique keys from labels", () => {
    expect(tierKey("Hi-Res Lossless!", [])).toBe("hi-res-lossless");
    expect(tierKey("Lossless", LADDER)).toBe("lossless-2");
    expect(tierKey("Lossless", LADDER, "lossless")).toBe("lossless");
    expect(tierKey("   ", [])).toBe("tier");
    expect(blankTier([]).kind).toBe("preferred");
    expect(blankTier(LADDER).kind).toBe("acceptable");
  });
});

describe("rules in words", () => {
  it("summarizes formats, floors and properties", () => {
    expect(ruleSummary(LADDER[0].rules[0], CODECS)).toBe("FLAC or ALAC, lossless");
    expect(ruleSummary(LADDER[1].rules[0], CODECS)).toBe("Opus ≥ 128 kbps or MP3 ≥ 256 kbps");
    expect(ruleSummary(blankRule(), CODECS)).toBe("Anything");
    expect(ruleSummary({ ...blankRule(), verified: true, lossless: true, min_bit_depth: 24, min_sample_rate_hz: 88_200 }, CODECS)).toBe("verified lossless, ≥ 88.2 kHz, ≥ 24-bit");
  });

  it("names the source of a profile", () => {
    expect(sourceSentence({ name: "Lossless", source: "genre" })).toBe("“Lossless”, from its genre.");
    expect(sourceSentence(null)).toBe("No quality profile applies to this recording.");
    expect(profileSummary({ settings: settings([...LADDER, tier("bad", "rejected")]) })).toBe("Lossless → High → Fallback · Temporary fallbacks");
    expect(desiredTier(settings(LADDER, { monitoring: { enabled: false, policy: "until_preferred", target_tier: "high", max_attempts: null } }))?.key).toBe("high");
    expect(desiredTier(settings(LADDER))?.key).toBe("lossless");
  });
});

describe("checks before saving", () => {
  it("cleans unfinished numbers and floors of formats no longer chosen", () => {
    const messy = settings([tier("t", "preferred", { codecs: ["opus"], min_bitrate_kbps: { opus: 128, mp3: 256 }, min_bit_depth: Number.NaN })], {
      improvement: { min_tier_steps: Number.NaN, bitrate_step_pct: Number.NaN, integrity: true, compatibility: true, require_approval: false },
    });
    const clean = cleanSettings(messy);
    expect(clean.tiers[0].rules[0].min_bitrate_kbps).toEqual({ opus: 128 });
    expect(clean.tiers[0].rules[0].min_bit_depth).toBeNull();
    expect(clean.improvement.min_tier_steps).toBe(1);
    expect(clean.improvement.bitrate_step_pct).toBeNull();
  });

  it("finds what the server would refuse", () => {
    expect(settingsProblems(settings(LADDER), CODECS)).toEqual({});
    const bad = settings([tier("a", "rejected", { codecs: ["flac"], lossless: false }), tier("a", "rejected", { min_channels: 6, max_channels: 2 }), { ...tier("Bad Key", "rejected"), key: "Bad Key" }], {
      fallback: { mode: "temporary", minimum_tier: "a" },
    });
    const problems = settingsProblems(bad, CODECS);
    expect(problems["tiers.0.rules.0.lossless"]).toBeTruthy();
    expect(problems["tiers.1.key"]).toBe("Another tier has this key.");
    expect(problems["tiers.1.rules.0.min_channels"]).toBeTruthy();
    expect(problems["tiers.2.key"]).toBeTruthy();
    expect(problems.tiers).toMatch(/accept audio/);
    expect(problems["fallback.minimum_tier"]).toBeTruthy();
    const order = settings(LADDER, { fallback: { mode: "temporary", minimum_tier: "high" }, monitoring: { enabled: false, policy: "until_preferred", target_tier: "fallback", max_attempts: null } });
    expect(settingsProblems(order, CODECS)["monitoring.target_tier"]).toMatch(/at or above/);
  });

  it("maps the server's field names onto the editor", () => {
    expect(profileFieldErrors({ "settings.tiers.0.key": ["another tier has this key"], name: ["too long"] })).toEqual({ "tiers.0.key": "another tier has this key", name: "too long" });
  });
});

describe("the preview", () => {
  it("shows every count with its share of the sample, not assessable apart", () => {
    const lines = previewLines({ counts: { preferred: 5, acceptable: 3, temporary: 1, below_minimum: 0, not_assessable: 1, unavailable: 0 }, tiers: [], not_assessable: 1, not_assessable_reasons: [], sampled: 10, total: 40 });
    expect(lines.map((l) => [l.key, l.count, l.percent])).toEqual([
      ["preferred", 5, 50],
      ["acceptable", 3, 30],
      ["temporary", 1, 10],
      ["below_minimum", 0, 0],
      ["not_assessable", 1, 10],
      ["unavailable", 0, 0],
    ]);
  });
});

const QUALITY_KEYS = [
  "probe_on_import", "analysis_scan_enabled", "verification_scan_enabled", "analyze_non_primary", "window_start", "window_end", "timezone", "max_concurrency",
  "max_minutes_per_run", "max_files_per_run", "max_temp_gb", "low_priority", "verification", "spectrogram_cache_mb", "monitoring_enabled", "searches_per_run",
  "searches_per_day", "search_backoff_hours", "max_backoff_days", "max_search_attempts", "auto_upgrade_enabled", "inbox_candidates_to_review", "replacement_default",
  "replace_without_backup_allowed", "backup_maintenance_enabled", "backup_retention", "backup_retention_days", "backup_keep_versions", "backup_protection", "backup_quota_gb",
  "backup_verify_interval_days", "backup_expiring_notice_days", "automatic_cleanup", "cleanup_confirm_over", "alternate_asset_fallback", "digest_frequency",
  "notification_min_severity", "history_days",
];

function defaults(over: Partial<QualitySettings> = {}): QualitySettings {
  return {
    probe_on_import: true, analysis_scan_enabled: false, verification_scan_enabled: false, analyze_non_primary: true, window_start: "01:00", window_end: "06:00",
    timezone: "UTC", max_concurrency: 1, max_minutes_per_run: 60, max_files_per_run: 500, max_temp_gb: 5, low_priority: true,
    verification: { acquisition: "container", upgrade_candidate: "full_decode", library_scan: "partial_decode", restore: "full_decode" },
    spectrogram_cache_mb: 512, monitoring_enabled: false, searches_per_run: 20, searches_per_day: 200, search_backoff_hours: 24, max_backoff_days: 30,
    max_search_attempts: 10, auto_upgrade_enabled: false, inbox_candidates_to_review: false, replacement_default: "replace_with_backup", replace_without_backup_allowed: false,
    backup_maintenance_enabled: false, backup_retention: "90d", backup_retention_days: 90, backup_keep_versions: 1, backup_protection: "protected", backup_quota_gb: 0,
    backup_verify_interval_days: 30, backup_expiring_notice_days: 7, automatic_cleanup: false, cleanup_confirm_over: 20, alternate_asset_fallback: true,
    digest_frequency: "off", notification_min_severity: "info", history_days: 0, ...over,
  };
}

describe("the quality settings page", () => {
  it("covers every key of the settings group", () => {
    const shown = [...QUALITY_SETTING_GROUPS.flatMap((g) => g.fields.map((f) => f.key as string)), "verification"];
    expect(new Set(shown)).toEqual(new Set(QUALITY_KEYS));
    expect(Object.keys(defaults()).sort()).toEqual([...QUALITY_KEYS].sort());
  });

  it("explains every setting that acts on its own or removes something", () => {
    const destructive = QUALITY_SETTING_GROUPS.flatMap((g) => g.fields).filter((f) => f.destructive).map((f) => f.key);
    expect(destructive.sort()).toEqual(["auto_upgrade_enabled", "automatic_cleanup", "backup_maintenance_enabled", "monitoring_enabled", "replace_without_backup_allowed"]);
    expect(newlyDestructive(defaults(), defaults({ automatic_cleanup: true, probe_on_import: false })).map((f) => f.key)).toEqual(["automatic_cleanup"]);
    expect(newlyDestructive(defaults({ automatic_cleanup: true }), defaults({ automatic_cleanup: true }))).toEqual([]);
  });

  it("checks what the server checks", () => {
    expect(qualitySettingsProblems(defaults())).toEqual({});
    expect(qualitySettingsProblems(defaults({ window_start: null, window_end: null }))).toEqual({});
    expect(qualitySettingsProblems(defaults({ window_end: null })).window_end).toMatch(/both/);
    expect(qualitySettingsProblems(defaults({ window_start: "25:00" })).window_start).toBeTruthy();
    expect(qualitySettingsProblems(defaults({ replacement_default: "replace_without_backup" })).replacement_default).toBeTruthy();
    expect(qualitySettingsProblems(defaults({ replacement_default: "replace_without_backup", replace_without_backup_allowed: true }))).toEqual({});
    expect(qualitySettingsProblems(defaults({ history_days: 10 })).history_days).toBeTruthy();
    expect(qualitySettingsProblems(defaults({ max_concurrency: 9 })).max_concurrency).toBe("From 1 to 8.");
    expect(qualitySettingsProblems(defaults({ max_temp_gb: Number.NaN })).max_temp_gb).toBe("Enter a whole number.");
  });
});
