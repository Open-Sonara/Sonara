import { describe, expect, it } from "vitest";
import type { AnalysisFeatures, ApiTrack, ReviewEnrichmentItem, ReviewMoodItem } from "@/lib/api/types";
import { candidateExplanation } from "@/lib/imports/find";
import { analysisRows, analyzeErrorMessage, formatBpm, formatEstimate, formatKey, formatLufs, formatSilence, notIncludedLabel } from "./analysis";
import { locksFromFields, trackEditBody, trackFormFromMetadata, validateTrackForm } from "./edit";
import { candidateDetails, enrichmentStatusLabel, enrichmentSummary, lookupErrorMessage, nextLookupText, sortCandidates } from "./enrichment";
import { isLanguageCode, languageHasFilter, languageLabel, languageOrigin, normalizeLanguageCode } from "./languages";
import { confidenceLabel, decrementCount, totalToReview, withoutEnrichment, withoutSuggestion } from "./review";

describe("languages", () => {
  it("labels codes with Intl names and the special codes", () => {
    expect(languageLabel("ja")).toBe("Japanese");
    expect(languageLabel("pt-br")).toBe("Brazilian Portuguese");
    expect(languageLabel("zxx")).toBe("Instrumental");
    expect(languageLabel("und")).toBe("Unknown");
    expect(languageLabel("mul")).toBe("Mixed languages");
    expect(languageLabel("qaa")).toBe("qaa");
  });

  it("normalizes and validates codes", () => {
    expect(normalizeLanguageCode(" PT_br ")).toBe("pt-BR");
    expect(normalizeLanguageCode("zh-hant")).toBe("zh-Hant");
    expect(normalizeLanguageCode("english")).toBeNull();
    expect(isLanguageCode("en")).toBe(true);
    expect(isLanguageCode("e")).toBe(false);
    expect(languageHasFilter("und")).toBe(false);
    expect(languageHasFilter("fr")).toBe(true);
  });

  it("explains where a language came from", () => {
    expect(languageOrigin({ status: "known", source: "embedded" })).toBe("From tags");
    expect(languageOrigin({ status: "inferred", source: "musicbrainz" })).toBe("Inferred from MusicBrainz");
    expect(languageOrigin({ status: "known", source: "user" })).toBe("Edited");
  });
});

describe("track form: moods, activities and languages", () => {
  const meta = {
    fields: {
      title: { value: "Opening", source: "embedded", locked: false },
      artists: { value: ["Nova Lines"], source: "embedded", locked: false },
      moods: { value: [{ id: "m1", name: "Happy" }], source: "embedded", locked: false },
      activities: { value: [], source: null, locked: false },
      languages: { value: [{ code: "en", status: "known", source: "embedded" }], source: "embedded", locked: false },
    },
  };
  it("reads and diffs them with their own locks", () => {
    const initial = trackFormFromMetadata(meta);
    const locks = locksFromFields(meta.fields);
    expect(initial).toMatchObject({ mood_ids: ["m1"], activity_ids: [], languages: ["en"] });
    expect(trackEditBody(initial, { ...initial, activity_ids: ["a1"], languages: ["en", "pt-br"] }, locks, locks)).toEqual({ activity_ids: ["a1"], languages: ["en", "pt-BR"] });
    expect(trackEditBody(initial, initial, locks, { ...locks, moods: true })).toEqual({ lock: ["moods"] });
    expect(validateTrackForm({ ...initial, languages: ["english"] })).toHaveProperty("languages");
  });
});

describe("MusicBrainz enrichment text", () => {
  it("describes status and method", () => {
    expect(enrichmentStatusLabel("pending")).toBe("Not looked up yet");
    expect(enrichmentStatusLabel("review")).toBe("Needs review");
    expect(enrichmentSummary({ status: "matched", method: "isrc", score: 97 })).toBe("ISRC from your tags · score 97");
    expect(enrichmentSummary({ status: "pending", method: null, score: null })).toBeNull();
    expect(lookupErrorMessage(503, "x")).toMatch(/busy/);
    expect(lookupErrorMessage(500, "Boom")).toBe("Boom");
  });

  it("describes candidates and explains their factors with the import wording", () => {
    const c = { album: "Random Access Memories", date: "2013-05-17", country: "GB", track_number: 8, disc_number: 1, release_type: "Album", length_ms: 369_000 };
    expect(candidateDetails(c)).toBe("Random Access Memories · 2013-05-17 · GB · track 8 · Album · 6:09");
    expect(candidateDetails({ ...c, album: null, track_number: null, release_type: null, date: null, country: null, length_ms: null })).toBe("No release");
    expect(sortCandidates([{ score: 70 }, { score: 91 }]).map((x) => x.score)).toEqual([91, 70]);
    expect(candidateExplanation({ title: 1, artist: 0.9, duration_delta_s: -2 }, { hasAlbum: false, hasDuration: true })).toBe("Title exact match · Artist 90% similar · Duration 2 s shorter");
  });

  it("phrases the next lookup", () => {
    const now = new Date("2026-11-27T12:00:00Z");
    expect(nextLookupText(null, now)).toBeNull();
    expect(nextLookupText("2026-11-27T11:00:00Z", now)).toBe("Due for another lookup");
    expect(nextLookupText("2026-11-27T15:00:00Z", now)).toBe("Next lookup in 3 hours");
    expect(nextLookupText("2026-12-27T12:00:00Z", now)).toBe("Next lookup in 30 days");
  });
});

describe("analysis formatting", () => {
  it("formats measurements and estimates", () => {
    expect(formatLufs(-9.234)).toBe("-9.2 LUFS");
    expect(formatLufs(null)).toBe("—");
    expect(formatBpm(127.6, 0.9)).toBe("128 BPM (steady beat)");
    expect(formatBpm(90, null)).toBe("90 BPM");
    expect(formatKey("A", "minor", "8A")).toBe("A minor · 8A");
    expect(formatSilence(20)).toBe("None");
    expect(formatSilence(450)).toBe("450 ms");
    expect(formatSilence(2300)).toBe("2.3 s");
    expect(formatEstimate(0.724)).toBe("72%");
    expect(notIncludedLabel("vocal_presence")).toBe("Vocal presence");
    expect(notIncludedLabel("new_thing")).toBe("New thing");
    expect(analyzeErrorMessage(503, "")).toMatch(/FFmpeg/);
  });

  const features: AnalysisFeatures = {
    status: "ok", error: null, analyzer_version: 1, duration_ms: 1, loudness_lufs: -10, loudness_range_lu: 6, peak_dbfs: -0.3, bpm: 120, bpm_confidence: 0.8,
    key: "C", mode: "major", camelot: "8B", key_confidence: 0.6, energy_estimate: 0.5, danceability_estimate: 0.4, leading_silence_ms: 0, trailing_silence_ms: 1200,
    analyzed_at: null, stale: false, not_included: [],
  };

  it("marks energy and danceability as estimates", () => {
    expect(analysisRows(features).filter((r) => r.estimate).map((r) => r.label)).toEqual(["Energy", "Danceability"]);
  });

  it("doesn't take the place where the analysis of a long song stopped for its end", () => {
    const end = (f: AnalysisFeatures) => analysisRows(f).find((r) => r.label === "Silence at end")!.value;
    expect(end({ ...features, duration_ms: 900_000, covers_ms: 900_000 })).not.toBe("—");
    expect(end({ ...features, duration_ms: 2_400_000, covers_ms: 900_000 })).toBe("—");
  });
});

describe("review reducers", () => {
  const track = (id: string) => ({ id, title: id }) as ApiTrack;
  const moods: { items: ReviewMoodItem[]; total: number } = {
    items: [
      { track: track("t1"), suggestions: [{ id: "m1", name: "Happy", kind: "mood", source: "analysis", confidence: 0.4 }, { id: "m2", name: "Dreamy", kind: "mood", source: "rules", confidence: 0.45 }] },
      { track: track("t2"), suggestions: [{ id: "m1", name: "Happy", kind: "mood", source: "analysis", confidence: 0.4 }] },
    ],
    total: 2,
  };
  it("removes suggestions and tracks", () => {
    const one = withoutSuggestion(moods, "t1", "m1")!;
    expect(one.items[0].suggestions.map((s) => s.id)).toEqual(["m2"]);
    expect(one.total).toBe(2);
    const two = withoutSuggestion(moods, "t2", "m1")!;
    expect(two.items.map((i) => i.track.id)).toEqual(["t1"]);
    expect(two.total).toBe(1);
    expect(withoutSuggestion(undefined, "t1", "m1")).toBeUndefined();
  });

  it("removes enrichment items and lowers counts", () => {
    const page = { items: [{ track: track("t1") }, { track: track("t2") }] as ReviewEnrichmentItem[], total: 7 };
    expect(withoutEnrichment(page, "t1")).toMatchObject({ total: 6 });
    expect(withoutEnrichment(page, "zz")).toMatchObject({ total: 7 });
    expect(decrementCount({ enrichment: 1, genres: 0, moods: 3, unknown_language: 5 }, "genres")).toMatchObject({ genres: 0 });
    expect(totalToReview({ enrichment: 1, genres: 2, moods: 3 })).toBe(6);
    expect(confidenceLabel(0.42)).toBe("low confidence");
  });
});

describe("Last.fm state", () => {
  it("needs the key (from Settings → Integrations → API keys) and the provider ticked", async () => {
    const { lastfmState, LASTFM_STATE_TEXT } = await import("./enrichment");
    const { sourceName, sourceBadge } = await import("./sources");
    expect(lastfmState({ lastfm_key_configured: false, lastfm_enabled: false })).toBe("not_configured");
    expect(lastfmState({ lastfm_key_configured: true, lastfm_enabled: false })).toBe("not_selected");
    expect(lastfmState({ lastfm_key_configured: true, lastfm_enabled: true })).toBe("enabled");
    expect(LASTFM_STATE_TEXT.not_configured).toContain("Settings → Integrations → API keys");
    expect(LASTFM_STATE_TEXT.not_configured).not.toContain("SONARA_");
    const { LASTFM_KEY_MISSING } = await import("./enrichment");
    expect(LASTFM_KEY_MISSING).toBe("Needs a Last.fm API key first: an administrator adds it in Settings → Integrations → API keys.");
    expect(sourceName("lastfm")).toBe("Last.fm tags");
    expect(sourceBadge({ source: "lastfm" })?.label).toBe("From Last.fm tags");
  });
});
