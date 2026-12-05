import { describe, expect, it } from "vitest";
import { HIDEABLE_CARDS } from "@/lib/rewind/rewind";
import {
  COLLECTION_QUALITY_FILTERS,
  coverageOf,
  coverageParts,
  coverageText,
  profileOf,
  profileSourceText,
  QUALITY_INSIGHTS,
  qualityInsightsOf,
  qualityInsightText,
  qualityShareLine,
  upgradeRequestText,
} from "./automation";

const coverage = { applicable: 10, preferred: 6, acceptable: 2, temporary: 1, below_quality: 1, not_assessable: 0, not_applicable: 0 };
const profile = { applicable: true, id: "qp", name: "Flexible Audiophile", source: "official" as const, legacy: null };

describe("collection quality", () => {
  it("reads the coverage and profile only from statistics counted with Quality's states", () => {
    expect(coverageOf({ extra: {} })).toBeNull();
    expect(profileOf({ extra: {} })).toBeNull();
    expect(coverageOf({ extra: { quality: { applicable: 3, preferred: 1 } } })).toEqual({ applicable: 3, preferred: 1, acceptable: 0, temporary: 0, below_quality: 0, not_assessable: 0, not_applicable: 0 });
    expect(profileOf({ extra: { quality_profile: { applicable: false } } })).toEqual({ applicable: false, id: null, name: null, source: null, legacy: null });
  });

  it("says Not applicable without a profile, never 100 %", () => {
    expect(coverageText(null, null)).toBe("Not counted yet");
    expect(coverageText({ ...coverage, applicable: 0, preferred: 0, not_applicable: 4 }, { ...profile, applicable: false })).toBe("Not applicable");
    expect(coverageText(coverage, profile)).toBe("6 of 10 at the preferred quality");
    expect(profileSourceText({ ...profile, applicable: false })).toMatch(/No quality profile/);
    expect(profileSourceText({ ...profile, source: "legacy", name: null, id: null })).toMatch(/own rules/);
  });

  it("lists acceptable and temporary apart, in order, with words", () => {
    expect(coverageParts(coverage).map((p) => [p.state, p.count])).toEqual([
      ["preferred", 6],
      ["acceptable", 2],
      ["temporary", 1],
      ["below_quality", 1],
    ]);
    expect(coverageParts(coverage)[3].label).toBe("Below the quality wanted");
  });

  it("offers exactly the server's quality filters", () => {
    expect(COLLECTION_QUALITY_FILTERS).toEqual(["preferred", "acceptable", "temporary", "below_minimum", "unknown", "upgrade_available", "unavailable", "review"]);
  });

  it("summarizes upgrade requests honestly", () => {
    expect(upgradeRequestText({ requested: 0, items: [] })).toBe("No owned recordings are below the quality wanted.");
    expect(upgradeRequestText({ requested: 1, items: [{ track_id: "t", ok: true, watch_id: "w", request_only: false, reason: null }] })).toBe("Asked for better versions of 1 recording");
    expect(
      upgradeRequestText({
        requested: 1,
        items: [
          { track_id: "t", ok: true, watch_id: "w", request_only: false, reason: null },
          { track_id: "u", ok: false, watch_id: null, request_only: null, reason: "accepted_permanently" },
        ],
      }),
    ).toBe("Asked for better versions of 1 recording (1 couldn’t be asked for)");
  });
});

describe("Rewind quality insights", () => {
  it("reads quality_insights and ignores older reports", () => {
    expect(qualityInsightsOf({})).toBeNull();
    const insights = qualityInsightsOf({ quality_insights: { cards: [{ type: "quality_upgrades", count: 2 }, null, { nope: 1 }], library: { available: true, reason: null }, listening: { available: false, reason: "before 1.8.0", covered_plays: 0, total_plays: 4, since: null } } });
    expect(insights?.cards).toEqual([{ type: "quality_upgrades", count: 2 }]);
    expect(insights?.listening.reason).toBe("before 1.8.0");
  });

  it("puts each card in words and leaves unknown ones out", () => {
    expect(qualityInsightText({ type: "quality_upgrades", count: 3, lossless: 2, fallbacks_replaced: 1 })).toEqual({ title: "Verified quality upgrades", value: "3 recordings", detail: "2 brought lossless · 1 replaced a temporary fallback" });
    expect(qualityInsightText({ type: "quality_formats", formats: [{ codec: "flac", count: 3 }] })?.value).toBe("FLAC");
    expect(qualityInsightText({ type: "quality_formats", formats: [] })).toBeNull();
    expect(qualityInsightText({ type: "quality_listening", lossless_share: 62.5, hires_share: 10, transcoded_share: 20, fallback_plays: 0 })).toEqual({ title: "Lossless listening", value: "62.5%", detail: "10% hi-res · 20% converted" });
    expect(qualityInsightText({ type: "future_card" })).toBeNull();
  });

  it("adds a share line only from the listening card", () => {
    expect(qualityShareLine(null)).toBeNull();
    expect(qualityShareLine({ cards: [{ type: "quality_upgrades", count: 3 }], library: { available: true, reason: null }, listening: { available: false, reason: null, covered_plays: 0, total_plays: 0, since: null } })).toBeNull();
    expect(qualityShareLine({ cards: [{ type: "quality_listening", plays: 10, lossless_share: 80 }], library: { available: false, reason: null }, listening: { available: true, reason: null, covered_plays: 10, total_plays: 10, since: null } })).toBe("80% lossless listening");
  });

  it("lets every quality card be hidden", () => {
    for (const insight of QUALITY_INSIGHTS) expect(HIDEABLE_CARDS).toContain(insight.type);
  });
});
