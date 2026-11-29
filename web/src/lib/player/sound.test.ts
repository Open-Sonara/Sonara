import { describe, expect, it } from "vitest";
import type { Lyrics } from "@/lib/api/types";
import { activeLineIndex, looksLikeLrc, lyricsView, nudgeOffset, offsetLabel, seekTimeForLine } from "./lyrics";
import {
  DEFAULT_PLAYBACK,
  EQ_PRESETS,
  crossfadeStartAt,
  isAlbumContinuation,
  matchPreset,
  normalizationGain,
  playableFormats,
  qualityBadge,
  readPlaybackPrefs,
  shouldCrossfade,
  sleepRemaining,
  streamUrlWith,
} from "./sound";

describe("playback preferences", () => {
  it("falls back to defaults and clamps values", () => {
    expect(readPlaybackPrefs(undefined)).toEqual(DEFAULT_PLAYBACK);
    expect(readPlaybackPrefs({ playback: { crossfade_s: 30, speed: 5, normalization: "album", preamp_db: -40, autoplay: false } })).toMatchObject({
      crossfade_s: 12,
      speed: 2,
      normalization: "album",
      preamp_db: -12,
      autoplay: false,
    });
    expect(readPlaybackPrefs({ playback: { eq_gains: [1, 2] } }).eq_gains).toEqual(EQ_PRESETS.flat.gains);
    expect(matchPreset(EQ_PRESETS.rock.gains)).toBe("rock");
    expect(matchPreset([1, 0, 0, 0, 0, 0, 0, 0, 0, 0])).toBe("custom");
  });
});

describe("normalization", () => {
  const loud = { track_gain_db: -6, album_gain_db: -8, peak: 0.9 };
  it("uses track or album gain and the preamp", () => {
    expect(normalizationGain(loud, "off", "album")).toBe(1);
    expect(normalizationGain(loud, "track", "album")).toBeCloseTo(10 ** (-6 / 20));
    expect(normalizationGain(loud, "album", "album")).toBeCloseTo(10 ** (-8 / 20));
    // Album mode outside an album context falls back to the track gain.
    expect(normalizationGain(loud, "album", "playlist")).toBeCloseTo(10 ** (-6 / 20));
    expect(normalizationGain(loud, "track", null, 3)).toBeCloseTo(10 ** (-3 / 20));
  });

  it("never clips past the peak and plays unknown loudness at unity", () => {
    expect(normalizationGain({ track_gain_db: 6, album_gain_db: null, peak: 0.8 }, "track", null)).toBeCloseTo(1.25);
    expect(normalizationGain(null, "track", null, 6)).toBe(1);
    expect(normalizationGain({ track_gain_db: null, album_gain_db: null, peak: null }, "album", "album")).toBe(1);
  });
});

describe("crossfade", () => {
  const a = (track_number: number | null, disc_number: number | null = 1, album = "al1") => ({ album: { id: album }, track_number, disc_number });
  it("keeps consecutive album tracks gapless", () => {
    expect(isAlbumContinuation(a(3), a(4))).toBe(true);
    expect(isAlbumContinuation(a(12, 1), a(1, 2))).toBe(true);
    expect(isAlbumContinuation(a(3), a(7))).toBe(false);
    expect(isAlbumContinuation(a(3), a(4, 1, "al2"))).toBe(false);
    expect(shouldCrossfade(6, a(3), a(4))).toBe(false);
    expect(shouldCrossfade(6, a(3), a(9))).toBe(true);
    expect(shouldCrossfade(0, a(3), a(9))).toBe(false);
    expect(shouldCrossfade(6, a(3), null)).toBe(false);
  });

  it("starts the fade before the end, never before the middle", () => {
    expect(crossfadeStartAt(200, 8)).toBe(192);
    expect(crossfadeStartAt(10, 8)).toBe(5);
    expect(crossfadeStartAt(200, 0)).toBeNull();
  });
});

describe("formats and quality", () => {
  it("detects codecs and adds them to stream URLs", () => {
    const can = (mime: string) => (mime.includes("flac") || mime.includes("mpeg") || mime.includes("opus") ? "maybe" : "");
    expect(playableFormats(can)).toEqual(["flac", "opus", "mp3"]);
    // WAV (PCM) and Vorbis are named too, so a browser that plays them gets the original instead of a transcode.
    const wav = (mime: string) => (mime.startsWith("audio/wav") || mime.includes("vorbis") ? "probably" : "");
    expect(playableFormats(wav)).toEqual(["vorbis", "pcm"]);
    expect(streamUrlWith("/api/v1/tracks/t/stream", { formats: ["opus", "mp3"] })).toBe("/api/v1/tracks/t/stream?formats=opus%2Cmp3");
    expect(streamUrlWith("/s?quality=high", { formats: ["mp3"] })).toBe("/s?quality=high&formats=mp3");
    expect(streamUrlWith("/s", {})).toBe("/s");
  });

  it("describes what is streamed", () => {
    expect(qualityBadge({ codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 96000, bitrate_kbps: 2800, bit_depth: 24 })).toBe("FLAC 24/96");
    expect(qualityBadge({ codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 44100, bitrate_kbps: 900 })).toBe("FLAC 44.1 kHz");
    expect(qualityBadge({ codec: "opus", lossless: false, transcoded: true, sample_rate_hz: 48000, bitrate_kbps: 160 })).toBe("Opus 160 kbps · transcoded");
    expect(qualityBadge({ codec: "mp3", lossless: false, transcoded: false, sample_rate_hz: 44100, bitrate_kbps: 128 })).toBe("MP3 128 kbps");
  });

  it("formats the sleep timer", () => {
    expect(sleepRemaining({ kind: "minutes", endsAt: 125_000, minutes: 5 }, 0)).toBe("2:05 left");
    expect(sleepRemaining({ kind: "track", uid: "x" }, 0)).toBeNull();
  });
});

describe("lyrics", () => {
  const lines = [
    { time_ms: 500, text: "a", words: [] },
    { time_ms: 2000, text: "b", words: [] },
    { time_ms: 4000, text: "c", words: [] },
  ];
  it("finds the current line with the offset", () => {
    expect(activeLineIndex(lines, 0)).toBe(-1);
    expect(activeLineIndex(lines, 600)).toBe(0);
    expect(activeLineIndex(lines, 2500)).toBe(1);
    expect(activeLineIndex(lines, 9000)).toBe(2);
    // +500 ms offset shows lines later.
    expect(activeLineIndex(lines, 2300, 500)).toBe(0);
    expect(activeLineIndex(lines, 2300, -500)).toBe(1);
    expect(seekTimeForLine(lines[1], 500)).toBeCloseTo(2.55);
    expect(nudgeOffset(59_950, 100)).toBe(60_000);
    expect(offsetLabel(-300)).toBe("Lines 0.3 s earlier");
    expect(offsetLabel(0)).toBe("In sync");
  });

  it("picks the panel state honestly", () => {
    const base = { status: "none", synced: false, lines: [], plain: null, lookup: "later" } as unknown as Lyrics;
    expect(lyricsView(undefined, false)).toBe("loading");
    expect(lyricsView({ ...base, status: "found", synced: true, lines }, false)).toBe("synced");
    expect(lyricsView({ ...base, status: "found", plain: "x" }, false)).toBe("plain");
    expect(lyricsView({ ...base, status: "unknown", lookup: "available" }, true)).toBe("looking");
    expect(lyricsView({ ...base, status: "instrumental" }, false)).toBe("instrumental");
    expect(lyricsView({ ...base, status: "error" }, false)).toBe("error");
    expect(lyricsView({ ...base, status: "unknown", lookup: "disabled" }, false)).toBe("disabled");
    expect(lyricsView(base, false)).toBe("none");
    expect(looksLikeLrc("[00:01.00]One\n[00:02.50]Two\n")).toBe(true);
    expect(looksLikeLrc("One\nTwo")).toBe(false);
  });
});
