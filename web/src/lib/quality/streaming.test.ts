import { describe, expect, it } from "vitest";
import type { QualityJob } from "./types";
import type { QualityPageKey } from "./nav";
import {
  DEFAULT_PLAYBACK_MODE,
  PLAYBACK_MODES,
  PLAYBACK_MODE_LABELS,
  alternatesApply,
  assetLabel,
  copyLabel,
  evidenceByPlace,
  evidenceValue,
  itemCountText,
  itemHref,
  playsText,
  previewResult,
  previewRunning,
  previewText,
  readPlaybackMode,
  runResult,
  runText,
  savingsText,
  variantLabel,
  withPlaybackMode,
  type StorageAsset,
  type TrackQualityStorage,
} from "./streaming";

const job = (over: Partial<QualityJob>): Pick<QualityJob, "state" | "result"> => ({ state: "ready", result: {}, ...over });

describe("playback modes", () => {
  it("are the spec's six, Custom last and the default (nobody's playback changes until they choose)", () => {
    expect(PLAYBACK_MODES.map((m) => m.value)).toEqual(["original", "highest_compatible", "balanced", "data_saver", "automatic", "custom"]);
    expect(DEFAULT_PLAYBACK_MODE).toEqual({ mode: "custom", alternate_assets: true });
    expect(PLAYBACK_MODE_LABELS.original).toBe("Original quality only");
  });

  it("reads the mode and the switch, with defaults for anything missing or unknown", () => {
    expect(readPlaybackMode(undefined)).toEqual(DEFAULT_PLAYBACK_MODE);
    expect(readPlaybackMode({ playback: { quality_mode: "balanced", alternate_assets: false } })).toEqual({ mode: "balanced", alternate_assets: false });
    expect(readPlaybackMode({ playback: { quality_mode: "adaptive_hls" } })).toEqual(DEFAULT_PLAYBACK_MODE);
    expect(readPlaybackMode({ playback: "nonsense" })).toEqual(DEFAULT_PLAYBACK_MODE);
  });

  it("saves the mode keeping the sound settings and every other preference", () => {
    const prefs = { theme_extra: 1, playback: { crossfade_s: 4, eq_preset: "rock" } };
    expect(withPlaybackMode(prefs, { mode: "automatic", alternate_assets: false })).toEqual({
      theme_extra: 1,
      playback: { crossfade_s: 4, eq_preset: "rock", quality_mode: "automatic", alternate_assets: false },
    });
    expect(prefs.playback).toEqual({ crossfade_s: 4, eq_preset: "rock" }); // not changed in place
    expect(withPlaybackMode(null, DEFAULT_PLAYBACK_MODE)).toEqual({ playback: { quality_mode: "custom", alternate_assets: true } });
  });

  it("never plays another version in Original quality only", () => {
    expect(alternatesApply({ mode: "original", alternate_assets: true })).toBe(false);
    expect(alternatesApply({ mode: "balanced", alternate_assets: true })).toBe(true);
    expect(alternatesApply({ mode: "balanced", alternate_assets: false })).toBe(false);
  });
});

describe("storage optimization", () => {
  it("labels savings as estimates and counts what each item covers", () => {
    expect(savingsText(1536 * 1024 * 1024)).toBe("About 1.5 GB");
    expect(savingsText(0)).toBe("Nothing to save");
    expect(savingsText(null)).toBe("No savings counted");
    expect(itemCountText({ kind: "obsolete_variants", count: 12, bytes: 1024 * 1024 })).toBe("12 stored variants · 1.0 MB");
    expect(itemCountText({ kind: "duplicate_encodings", count: 1, bytes: 2048, groups: 1 })).toBe("1 file in 1 group · 2.0 KB");
    expect(itemCountText({ kind: "idle_copies", count: 2, bytes: 2048 })).toBe("2 copies · 2.0 KB");
    expect(itemCountText({ kind: "popular_not_remote", count: 6, bytes: 2048 })).toBe("6 songs · 2.0 KB");
    expect(itemCountText({ kind: "nearly_full", count: 1, bytes: 2048 })).toBe("1 place · 2.0 KB free");
  });

  it("writes the evidence in its unit, by place", () => {
    const busy = [
      { label: "Requests in 30 days", value: 12000, unit: "count" as const, name: "Busy" },
      { label: "By background work", value: 75.5, unit: "percent" as const, name: "Busy" },
      { label: "Found in the cache", value: 20, unit: "percent" as const, name: "Other" },
    ];
    expect(evidenceByPlace(busy)).toEqual([
      { name: "Busy", entries: [busy[0], busy[1]] },
      { name: "Other", entries: [busy[2]] },
    ]);
    expect(busy.map(evidenceValue)).toEqual([(12000).toLocaleString(), "75.5%", "20%"]);
    expect(evidenceValue({ value: 200 * 1024 * 1024, unit: "bytes" })).toBe("200 MB");
    expect(evidenceValue({ value: 1, unit: "days" })).toBe("1 day");
    // a day stays the day it is, wherever the reader lives
    expect(evidenceValue({ value: "2027-01-18", unit: "date" })).toBe(new Date(Date.UTC(2027, 0, 18)).toLocaleDateString(undefined, { dateStyle: "long", timeZone: "UTC" }));
  });

  it("links only to pages on this build", () => {
    const none = new Set<QualityPageKey>();
    expect(itemHref({ action: { type: "link", href: "/library/duplicates" } }, none)).toBe("/library/duplicates");
    expect(itemHref({ action: { type: "link", href: "/quality/suspected-transcodes" } }, none)).toBeNull();
    expect(itemHref({ action: { type: "link", href: "/quality/suspected-transcodes" } }, new Set<QualityPageKey>(["suspected-transcodes"]))).toBe("/quality/suspected-transcodes");
    expect(itemHref({ action: { type: "preview", action: "remove_obsolete_variants" } }, none)).toBeNull();
    expect(itemHref({ action: null }, none)).toBeNull();
  });

  it("reads a preview and a confirmed run from their jobs", () => {
    expect(previewRunning({ state: "queued" })).toBe(true);
    expect(previewRunning({ state: "ready" })).toBe(false);
    expect(previewRunning(null)).toBe(false);
    const ready = previewResult(job({ result: { action: "remove_obsolete_variants", count: 3, bytes: 3 * 1024 * 1024, more: false, notice: "Estimates…" } }));
    expect(ready).toEqual({ action: "remove_obsolete_variants", count: 3, bytes: 3 * 1024 * 1024, more: false, notice: "Estimates…" });
    expect(previewText(ready!)).toBe("Removes 3 stored variants (about 3.0 MB). Originals are never touched.");
    expect(previewText({ ...ready!, count: 6000, more: true })).toMatch(/first 5,000/);
    expect(previewResult(job({ state: "running" }))).toBeNull();
    const done = runResult(job({ state: "completed", result: { removed: 2, kept: 1, freed_bytes: 2048 } }));
    expect(runText(done!)).toBe("Removed 2 stored variants and freed 2.0 KB; 1 variant kept because it’s in use again.");
    expect(runText({ removed: 1, kept: 0, freed_bytes: 1024 })).toBe("Removed 1 stored variant and freed 1.0 KB.");
    // A completed preview (confirmed, so its run is another job) isn't a run.
    expect(runResult(job({ state: "completed", result: { count: 3, bytes: 1 } }))).toBeNull();
  });
});

describe("a recording's storage and playback", () => {
  const flac: StorageAsset = {
    audio_file_id: "a1",
    status: "present",
    preferred: true,
    codec: "flac",
    lossless: true,
    bitrate_kbps: 2800,
    sample_rate_hz: 96_000,
    bit_depth: 24,
    size_bytes: 100,
    copies: [],
    variants: [],
  };
  const mp3: StorageAsset = { ...flac, audio_file_id: "a2", preferred: false, codec: "mp3", lossless: false, bitrate_kbps: 320, bit_depth: null, sample_rate_hz: 44_100 };

  it("describes assets, copies and variants", () => {
    expect(assetLabel(flac)).toBe("FLAC 24/96");
    expect(assetLabel(mp3)).toBe("MP3 320 kbps");
    expect(copyLabel({ role: "primary", state: "present", kind: "library", location: null, tier: null, playback_allowed: true, protected: false })).toBe("Library folder");
    expect(copyLabel({ role: "backup", state: "present", kind: "remote", location: "B2 backups", tier: "cold", playback_allowed: false, protected: true })).toBe(
      "Cloud location “B2 backups” · backup · protected backup, never streamed",
    );
    expect(copyLabel({ role: "replica", state: "pending", kind: "remote", location: null, tier: "hot", playback_allowed: false, protected: false })).toBe(
      "Cloud location · replica · backup-only location, never streamed · pending",
    );
    const variant = { profile_key: "opus160", label: "Opus 160", codec: "opus", bitrate_kbps: 160, state: "present", current: true, origin: "request", size_bytes: 10, stored: "server" as const, remote_copies: 1 };
    expect(variantLabel(variant)).toBe("Opus 160 · on this server and 1 cloud copy");
    expect(variantLabel({ ...variant, label: null, current: false, stored: "location", remote_copies: 2 })).toBe("OPUS 160 kbps · 2 cloud copies · outdated (not streamed)");
    expect(variantLabel({ ...variant, state: "generating", stored: "none", remote_copies: 0 })).toBe("Opus 160 · not stored · being made");
  });

  it("says what plays inside and outside the local network, and when it's another version", () => {
    const storage: Pick<TrackQualityStorage, "assets" | "plays"> = { assets: [flac, mp3], plays: { local: "a1", remote: "a2", local_fallback: false, remote_fallback: true } };
    expect(playsText(storage, "local")).toBe("FLAC 24/96 (the preferred version)");
    expect(playsText(storage, "remote")).toBe("MP3 320 kbps (another version: the preferred one can’t be reached)");
    expect(playsText({ ...storage, plays: { ...storage.plays, local: null } }, "local")).toBe("Nothing can be read right now");
  });
});
