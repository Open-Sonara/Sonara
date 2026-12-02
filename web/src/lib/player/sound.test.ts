import { describe, expect, it, vi } from "vitest";
import type { Lyrics } from "@/lib/api/types";
import { activeLineIndex, looksLikeLrc, lyricsView, nudgeOffset, offsetLabel, seekTimeForLine } from "./lyrics";
import { graphicBands } from "./eq";
import {
  DEFAULT_PLAYBACK,
  EQ_PRESETS,
  applyPlaybackPatch,
  chooseSoundProcessing,
  crossfadeStartAt,
  isAlbumContinuation,
  matchEqPreset,
  matchPreset,
  normalizationGain,
  playableFormats,
  preloadAllowed,
  presetChain,
  qualityBadge,
  readPlaybackPrefs,
  releaseMedia,
  shouldCrossfade,
  sleepRemaining,
  soundProcessingChosen,
  streamUrlWith,
  webAudioStopsInBackground,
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

  it("migrates the 10 graphic gains saved before Phase 32 into the parametric EQ", () => {
    const prefs = readPlaybackPrefs({ playback: { eq_preset: "rock", eq_gains: EQ_PRESETS.rock.gains } });
    expect(prefs.eq).toEqual({ enabled: true, auto_gain: false, preamp_db: 0, bands: graphicBands(EQ_PRESETS.rock.gains) });
    expect(prefs.eq_preset).toBe("rock");
    // A stored `eq` wins; the legacy gains follow it (zeros when it isn't the graphic layout).
    const eq = { enabled: false, auto_gain: true, preamp_db: -3, bands: [{ type: "notch", freq: 60, gain: 0, q: 10, enabled: true }] };
    const parametric = readPlaybackPrefs({ playback: { eq_gains: EQ_PRESETS.rock.gains, eq_preset: "saved:0193b0c2-0000-7000-8000-000000000001", eq } });
    expect(parametric.eq).toEqual(eq);
    expect(parametric.eq_gains).toEqual(EQ_PRESETS.flat.gains);
    expect(parametric.eq_preset).toBe("saved:0193b0c2-0000-7000-8000-000000000001");
    expect(readPlaybackPrefs({ playback: { eq_preset: "saved:not-an-id" } }).eq_preset).toBe("flat");
  });

  it("keeps the graphic gains and the EQ in step when either changes", () => {
    // Sonara Desktop's 10-band editor sends gains: they become the bands (a built-in preset resets the preamp).
    const withPreamp = { ...DEFAULT_PLAYBACK, eq: { ...DEFAULT_PLAYBACK.eq, preamp_db: -4 } };
    const fromGains = applyPlaybackPatch(withPreamp, { eq_gains: EQ_PRESETS.bass.gains, eq_preset: "bass" });
    expect(fromGains.eq.bands).toEqual(graphicBands(EQ_PRESETS.bass.gains));
    expect(fromGains.eq.preamp_db).toBe(0);
    expect(applyPlaybackPatch(withPreamp, { eq_gains: [1, 0, 0, 0, 0, 0, 0, 0, 0, 0], eq_preset: "custom" }).eq.preamp_db).toBe(-4);
    // A new EQ updates the gains older players read.
    const fromEq = applyPlaybackPatch(DEFAULT_PLAYBACK, { eq: { ...DEFAULT_PLAYBACK.eq, bands: graphicBands(EQ_PRESETS.vocal.gains) } });
    expect(fromEq.eq_gains).toEqual(EQ_PRESETS.vocal.gains);
    const parametric = applyPlaybackPatch(fromEq, { eq: { ...DEFAULT_PLAYBACK.eq, bands: [{ type: "peaking", freq: 900, gain: 2, q: 1, enabled: true }] } });
    expect(parametric.eq_gains).toEqual(EQ_PRESETS.flat.gains);
    expect(applyPlaybackPatch(DEFAULT_PLAYBACK, { speed: 1.5 }).eq).toBe(DEFAULT_PLAYBACK.eq);
  });

  it("names the preset a curve is", () => {
    expect(matchEqPreset(presetChain("rock")!)).toBe("rock");
    expect(matchEqPreset({ ...presetChain("rock")!, preamp_db: -2 })).toBe("custom");
    const mine = { id: "0193b0c2-0000-7000-8000-000000000001", bands: [{ type: "peaking" as const, freq: 900, gain: 2, q: 1, enabled: true }], preamp_db: -1 };
    expect(matchEqPreset({ bands: mine.bands, preamp_db: -1 }, [mine])).toBe(`saved:${mine.id}`);
    expect(matchEqPreset({ bands: mine.bands, preamp_db: 0 }, [mine])).toBe("custom");
    expect(presetChain("nope")).toBeNull();
  });
});

describe("buffering the next track (Phase 34)", () => {
  it("reads the setting, auto by default", () => {
    expect(DEFAULT_PLAYBACK.preload_next).toBe("auto");
    expect(readPlaybackPrefs({ playback: { preload_next: "off" } }).preload_next).toBe("off");
    expect(readPlaybackPrefs({ playback: { preload_next: "always" } }).preload_next).toBe("always");
    expect(readPlaybackPrefs({ playback: { preload_next: "sometimes" } }).preload_next).toBe("auto");
    expect(applyPlaybackPatch(DEFAULT_PLAYBACK, { preload_next: "off" }).preload_next).toBe("off");
  });

  it("holds back on metered connections in auto, only where the browser reports one", () => {
    // Safari and Firefox have no navigator.connection: auto buffers.
    expect(preloadAllowed("auto", null)).toBe(true);
    expect(preloadAllowed("auto", {})).toBe(true);
    expect(preloadAllowed("auto", { type: "wifi", saveData: false })).toBe(true);
    expect(preloadAllowed("auto", { type: "cellular" })).toBe(false);
    expect(preloadAllowed("auto", { saveData: true })).toBe(false);
    expect(preloadAllowed("always", { type: "cellular", saveData: true })).toBe(true);
    expect(preloadAllowed("off", null)).toBe(false);
    expect(preloadAllowed("off", { type: "wifi" })).toBe(false);
  });

  it("releases a media element's source so the browser stops downloading it", () => {
    const el = document.createElement("audio");
    el.setAttribute("src", "/api/v1/tracks/t/stream");
    const order: string[] = [];
    vi.spyOn(el, "pause").mockImplementation(() => void order.push("pause"));
    vi.spyOn(el, "load").mockImplementation(() => void order.push(`load:${el.getAttribute("src") ?? "none"}`));
    releaseMedia(el);
    expect(el.hasAttribute("src")).toBe(false);
    // Paused first, and loaded with no source (which aborts the transfer).
    expect(order).toEqual(["pause", "load:none"]);
  });
});

describe("background playback on iPhone and iPad", () => {
  const nav = (userAgent: string, platform = "", maxTouchPoints = 0) => ({ userAgent, platform, maxTouchPoints });
  it("knows the devices where Web Audio stops in the background (every browser on iOS)", () => {
    expect(webAudioStopsInBackground(nav("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0 Mobile/15E148 Safari/604.1"))).toBe(true);
    expect(webAudioStopsInBackground(nav("Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15"))).toBe(true);
    // an iPad asking for desktop sites reports a Mac with a touch screen
    expect(webAudioStopsInBackground(nav("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15", "MacIntel", 5))).toBe(true);
    expect(webAudioStopsInBackground(nav("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15", "MacIntel", 0))).toBe(false);
    expect(webAudioStopsInBackground(nav("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36", "Linux armv8l", 5))).toBe(false);
    expect(webAudioStopsInBackground(undefined)).toBe(false);
  });

  it("keeps the choice to process the sound on the device", () => {
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v), removeItem: (k: string) => void store.delete(k) };
    expect(soundProcessingChosen(storage)).toBe(false);
    chooseSoundProcessing(true, storage);
    expect(soundProcessingChosen(storage)).toBe(true);
    chooseSoundProcessing(false, storage);
    expect(soundProcessingChosen(storage)).toBe(false);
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

  it("marks buffering ahead with purpose=prefetch (Phase 34)", () => {
    expect(streamUrlWith("/s", { formats: ["opus"], purpose: "prefetch" })).toBe("/s?formats=opus&purpose=prefetch");
    expect(streamUrlWith("/s?proxy=1", { purpose: "prefetch" })).toBe("/s?proxy=1&purpose=prefetch");
    // `stream` is the default and isn't sent.
    expect(streamUrlWith("/s", { purpose: "stream" })).toBe("/s");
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
