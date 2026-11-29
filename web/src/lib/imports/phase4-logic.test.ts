import { describe, expect, it } from "vitest";
import {
  canCancel,
  canRetry,
  downloadsPollInterval,
  failureExplanation,
  formatEta,
  formatSpeed,
  jobTitle,
  progressPercent,
  retryCountdown,
  sizeLabel,
} from "@/lib/downloads/format";
import { validateAcquisitionSettings, validateMatchingSettings } from "@/lib/utils/settings-validation";
import { decisionLabel, explainFactors, importPollInterval, isImportActive, scoreTone, sourceLabel } from "./match-explain";

const ctx = { hasAlbum: true, hasDuration: true };

describe("match factor explanations", () => {
  it("explains an exact match", () => {
    expect(explainFactors({ title: 1, artist: 1, album: 1, duration: 1, duration_delta_s: 0.4 }, ctx)).toEqual([
      { id: "title", label: "Title", detail: "Exact match", tone: "good" },
      { id: "artist", label: "Artist", detail: "Exact match", tone: "good" },
      { id: "album", label: "Album", detail: "Exact match", tone: "good" },
      { id: "duration", label: "Duration", detail: "Same length", tone: "good" },
    ]);
  });

  it("doesn't present neutral fill-ins as comparisons", () => {
    const out = explainFactors({ title: 1, artist: 1, album: 0.6, duration: 0.6, duration_delta_s: null }, { hasAlbum: false, hasDuration: false });
    expect(out.find((f) => f.id === "album")).toMatchObject({ tone: "neutral", detail: "Not compared: the import has no album." });
    expect(out.find((f) => f.id === "duration")).toMatchObject({ tone: "neutral" });
  });

  it("explains fuzzy titles, durations and version/edition/explicit mismatches", () => {
    const out = explainFactors(
      {
        title: 0.889,
        fuzzy_title: true,
        artist: 0.5,
        duration_delta_s: -14,
        version_mismatch: ["live", "sped_up", "nightcore"],
        edition_mismatch: ["remaster"],
        explicit_mismatch: true,
      },
      ctx,
    );
    const byId = (id: string) => out.filter((f) => f.id === id);
    expect(byId("title")[0]).toMatchObject({ detail: "89% similar", tone: "warn" });
    expect(byId("fuzzy_title")[0].tone).toBe("warn");
    expect(byId("artist")[0].tone).toBe("bad");
    expect(byId("duration")[0]).toMatchObject({ detail: "14 s shorter", tone: "bad" });
    expect(byId("version_mismatch").map((f) => f.detail)).toEqual([
      "Live vs. studio recording. Never linked automatically.",
      "Sped up vs. original speed. Never linked automatically.",
      "Nightcore vs. the other version. Never linked automatically.",
    ]);
    expect(byId("edition_mismatch")[0].detail).toBe("Remastered vs. original edition.");
    expect(byId("explicit_mismatch")[0].label).toBe("Clean vs. explicit");
  });

  it("recognises identifier matches", () => {
    expect(explainFactors({ isrc: true }, ctx)[0]).toEqual({ id: "identifier", label: "Identifier match", detail: "Both share the same ISRC.", tone: "good" });
    expect(explainFactors({ identifier: "isrc" }, ctx)[0].detail).toBe("Both share the same ISRC.");
    expect(explainFactors({ identifier: "musicbrainz" }, ctx)[0].detail).toBe("Both share the same MusicBrainz recording ID.");
    expect(explainFactors({ identifier: "file_path" }, ctx)[0].label).toBe("Linked by file path");
    expect(explainFactors({}, ctx)).toEqual([]);
  });

  it("grades scores against the thresholds", () => {
    expect(scoreTone(100)).toBe("high");
    expect(scoreTone(93)).toBe("medium");
    expect(scoreTone(70)).toBe("low");
    expect(scoreTone(null)).toBe("none");
    expect(scoreTone(85, { auto: 90, review: 86 })).toBe("low");
  });

  it("labels decisions and sources", () => {
    expect(decisionLabel("auto")).toBe("Matched automatically");
    expect(decisionLabel("user")).toBe("Chosen by you");
    expect(decisionLabel("file")).toBe("Linked by file path");
    expect(decisionLabel("acquired")).toBe("Downloaded");
    expect(decisionLabel(null)).toBeNull();
    expect(sourceLabel("text")).toBe("Pasted list");
    expect(sourceLabel("jamendo")).toBe("Jamendo");
    expect(sourceLabel("internet_archive")).toBe("Internet Archive");
    expect(sourceLabel("feed")).toBe("Feed");
    expect(sourceLabel("spotify_export")).toBe("Spotify export");
    expect(sourceLabel("apple_music")).toBe("Apple Music");
    expect(sourceLabel("xspf")).toBe("XSPF");
  });

  it("polls imports only while they are matching", () => {
    expect(importPollInterval("queued")).toBe(2000);
    expect(importPollInterval("matching")).toBe(2000);
    for (const state of ["ready", "applied", "failed", "cancelled", undefined] as const) {
      expect(importPollInterval(state)).toBe(false);
      expect(isImportActive(state)).toBe(false);
    }
  });
});

describe("download formatting", () => {
  it("explains failure kinds in plain words", () => {
    expect(failureExplanation("unavailable")).toMatchObject({ retriesAutomatically: false });
    expect(failureExplanation("unavailable")!.detail).toMatch(/never retries/i);
    expect(failureExplanation("transient")).toMatchObject({ retriesAutomatically: true });
    expect(failureExplanation("disk_full")!.title).toBe("Waiting for disk space");
    expect(failureExplanation("policy")!.detail).toMatch(/authorized/);
    expect(failureExplanation(null)).toBeNull();
  });

  it("formats speed, ETA, progress and size", () => {
    expect(formatSpeed(1_468_006)).toBe("1.4 MB/s");
    expect(formatSpeed(0)).toBeNull();
    expect(formatEta(45)).toBe("45 s");
    expect(formatEta(200)).toBe("3 min 20 s");
    expect(formatEta(180)).toBe("3 min");
    expect(formatEta(3900)).toBe("1 h 5 min");
    expect(formatEta(null)).toBeNull();
    expect(progressPercent(0.4249)).toBe(42);
    expect(progressPercent(1.2)).toBe(100);
    expect(progressPercent(null)).toBeNull();
    expect(sizeLabel(3 * 1024 ** 2, 8 * 1024 ** 2)).toBe("3.0 MB of 8.0 MB");
    expect(sizeLabel(2048, null)).toBe("2.0 KB");
    expect(sizeLabel(null, null)).toBeNull();
  });

  it("counts down to the next retry", () => {
    const now = Date.parse("2026-11-27T20:00:00Z");
    expect(retryCountdown("2026-11-27T20:03:00Z", now)).toBe("retrying in 3 min");
    expect(retryCountdown("2026-11-27T20:00:40Z", now)).toBe("retrying in 40 s");
    expect(retryCountdown("2026-11-27T19:59:00Z", now)).toBe("retrying now");
    expect(retryCountdown(null, now)).toBeNull();
  });

  it("polls fast only while jobs are moving", () => {
    expect(downloadsPollInterval([{ state: "downloading" }, { state: "completed" }])).toBe(2000);
    expect(downloadsPollInterval([{ state: "awaiting_approval" }, { state: "failed" }])).toBe(15_000);
    expect(downloadsPollInterval([])).toBe(15_000);
  });

  it("knows which actions apply", () => {
    expect(canCancel("downloading")).toBe(true);
    expect(canCancel("awaiting_approval")).toBe(true);
    expect(canCancel("completed")).toBe(false);
    expect(canRetry("failed")).toBe(true);
    expect(canRetry("queued")).toBe(false);
    expect(jobTitle({ title: null, source_id: "dQw4w9WgXcQ", source_url: "https://youtu.be/x" })).toBe("dQw4w9WgXcQ");
  });
});

describe("Phase 4 settings validation", () => {
  it("requires review ≤ auto within 0–100", () => {
    expect(validateMatchingSettings({ auto_threshold: 95, review_threshold: 80 })).toEqual({});
    expect(validateMatchingSettings({ auto_threshold: 80, review_threshold: 90 })).toHaveProperty("review_threshold");
    expect(validateMatchingSettings({ auto_threshold: 101, review_threshold: 80 })).toHaveProperty("auto_threshold");
  });

  it("validates acquisition limits", () => {
    const base = { enabled: true, paused: false, require_approval: true, destination_root_id: null, max_file_size_mb: 500, min_duration_s: 30, max_duration_s: 1800, min_free_space_gb: 5, archive_open_license_only: true };
    expect(validateAcquisitionSettings(base)).toEqual({});
    expect(validateAcquisitionSettings({ ...base, min_duration_s: 2000 })).toHaveProperty("max_duration_s");
    expect(validateAcquisitionSettings({ ...base, max_file_size_mb: 0 })).toHaveProperty("max_file_size_mb");
    expect(validateAcquisitionSettings({ ...base, min_free_space_gb: Number.NaN })).toHaveProperty("min_free_space_gb");
  });
});
