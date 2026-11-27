import { describe, expect, it } from "vitest";
import type { AudioSettings, BackgroundSettings, LibrarySettings } from "@/lib/api/types";
import {
  describeInterval,
  linesToList,
  validateAudioSettings,
  validateBackgroundSettings,
  validateLibrarySettings,
} from "./settings-validation";

const audio = (overrides: Partial<AudioSettings> = {}): AudioSettings => ({
  preferred_formats: ["flac", "opus", "m4a", "mp3"],
  default_streaming_quality: "original",
  transcoding: { enabled: true, codec: "opus", high_kbps: 256, standard_kbps: 160, data_saver_kbps: 64 },
  storage_limit_gb: null,
  ...overrides,
});

const library = (overrides: Partial<LibrarySettings> = {}): LibrarySettings => ({
  organization_template: "{album_artist}/{album}/{disc_track} - {title}",
  excluded_patterns: ["**/.*"],
  enrichment: { enabled: true, providers: ["embedded"], fetch_artwork: true, prefer_embedded_artwork: true },
  ...overrides,
});

const background = (overrides: Partial<BackgroundSettings> = {}): BackgroundSettings => ({
  scan_enabled: true,
  scan_interval_minutes: 360,
  watch_filesystem: false,
  playlist_sync_default: "daily",
  download_concurrency: 2,
  metadata_refresh_days: 30,
  auto_categorize: true,
  maintenance_enabled: true,
  maintenance_hour: 4,
  ...overrides,
});

describe("validateAudioSettings", () => {
  it("accepts the documented defaults", () => {
    expect(validateAudioSettings(audio())).toEqual({});
  });

  it("requires at least one known, unique format", () => {
    expect(validateAudioSettings(audio({ preferred_formats: [] }))).toHaveProperty("preferred_formats");
    expect(validateAudioSettings(audio({ preferred_formats: ["flac", "flac"] }))).toHaveProperty("preferred_formats");
    // @ts-expect-error deliberately invalid format
    expect(validateAudioSettings(audio({ preferred_formats: ["wma"] }))).toHaveProperty("preferred_formats");
  });

  it("uses API field paths for nested errors", () => {
    const errors = validateAudioSettings(
      audio({ transcoding: { enabled: true, codec: "opus", high_kbps: 128, standard_kbps: 160, data_saver_kbps: 64 }, storage_limit_gb: -1 }),
    );
    expect(Object.keys(errors).sort()).toEqual(["storage_limit_gb", "transcoding.standard_kbps"]);
  });
});

describe("validateLibrarySettings", () => {
  it("validates the template, patterns and enrichment sources", () => {
    expect(validateLibrarySettings(library())).toEqual({});
    expect(validateLibrarySettings(library({ organization_template: "{album}" }))).toHaveProperty("organization_template");
    expect(validateLibrarySettings(library({ excluded_patterns: ["  "] }))).toHaveProperty("excluded_patterns");
    expect(
      validateLibrarySettings(library({ enrichment: { enabled: true, providers: [], fetch_artwork: true, prefer_embedded_artwork: true } })),
    ).toHaveProperty(["enrichment.providers"]);
    expect(
      validateLibrarySettings(library({ enrichment: { enabled: false, providers: [], fetch_artwork: true, prefer_embedded_artwork: true } })),
    ).toEqual({});
  });
});

describe("validateBackgroundSettings", () => {
  it("enforces the documented ranges", () => {
    expect(validateBackgroundSettings(background())).toEqual({});
    expect(validateBackgroundSettings(background({ scan_interval_minutes: 10 }))).toHaveProperty("scan_interval_minutes");
    expect(validateBackgroundSettings(background({ scan_interval_minutes: 10081 }))).toHaveProperty("scan_interval_minutes");
    expect(validateBackgroundSettings(background({ download_concurrency: 0 }))).toHaveProperty("download_concurrency");
    expect(validateBackgroundSettings(background({ maintenance_hour: 24 }))).toHaveProperty("maintenance_hour");
    expect(validateBackgroundSettings(background({ metadata_refresh_days: Number.NaN }))).toHaveProperty("metadata_refresh_days");
  });
});

describe("helpers", () => {
  it("describes intervals in words", () => {
    expect(describeInterval(360)).toBe("every 6 hours");
    expect(describeInterval(60)).toBe("every hour");
    expect(describeInterval(1440)).toBe("every day");
    expect(describeInterval(10080)).toBe("every 7 days");
    expect(describeInterval(90)).toBe("every 90 minutes");
    expect(describeInterval(0)).toBe("");
  });

  it("splits textarea lines", () => {
    expect(linesToList(" a \r\n\nb\n  ")).toEqual(["a", "b"]);
  });
});

describe("download concurrency limit", () => {
  it("uses the deployment ceiling from /settings/limits", () => {
    expect(validateBackgroundSettings(background({ download_concurrency: 4 }), 4)).toEqual({});
    expect(validateBackgroundSettings(background({ download_concurrency: 5 }), 4)).toHaveProperty("download_concurrency", "Use a whole number between 1 and 4.");
  });
});
