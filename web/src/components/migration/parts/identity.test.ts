import { describe, expect, it } from "vitest";
import {
  Matching,
  readMatching,
  readMetadataPolicy,
  replacesMetadata,
  validateMatchingDraft,
  writeMatching,
  writeMetadataPolicy,
} from "./identity";

const DEFAULTS = { auto: 95, review: 80 };

describe("migration matching options", () => {
  it("reads a plan's matching like the server does, with its defaults", () => {
    expect(readMatching({})).toEqual({
      auto: null,
      review: null,
      methods: { path: true, checksum: true, identifiers: true, fingerprint: true, metadata: true },
      reviewCandidates: true,
      reviewUnmatched: false,
      referenceUnmatched: true,
    });
    const odd = readMatching({ auto_threshold: 120, review_threshold: 70.5, methods: { fingerprint: false, telepathy: true }, review_unmatched: "yes" });
    expect(odd.auto).toBeNull();
    expect(odd.review).toBeNull();
    expect(odd.methods.fingerprint).toBe(false);
    expect(odd.reviewUnmatched).toBe(false);
  });

  it("saves thresholds only when set, so the server's setting applies otherwise", () => {
    const draft = readMatching({ auto_threshold: 90 });
    expect(writeMatching(draft)).toEqual({
      auto_threshold: 90,
      methods: { path: true, checksum: true, identifiers: true, fingerprint: true, metadata: true },
      review_candidates: true,
      review_unmatched: false,
      reference_unmatched: true,
    });
    expect(readMatching(writeMatching(draft))).toEqual(draft);
  });

  it("validates like the server", () => {
    const draft = readMatching({});
    expect(validateMatchingDraft(draft, DEFAULTS)).toEqual({});
    expect(validateMatchingDraft({ ...draft, auto: 101 }, DEFAULTS)).toHaveProperty("matching.auto_threshold");
    expect(validateMatchingDraft({ ...draft, review: Number.NaN }, DEFAULTS)).toHaveProperty("matching.review_threshold");
    // the review score is compared with the server's automatic score when the plan doesn't set one
    expect(validateMatchingDraft({ ...draft, review: 96 }, DEFAULTS)["matching.review_threshold"]).toContain("95");
    const none = { path: false, checksum: false, identifiers: false, fingerprint: false, metadata: false };
    expect(validateMatchingDraft({ ...draft, methods: none }, DEFAULTS)).toHaveProperty("matching.methods");
  });
});

describe("migration metadata policy", () => {
  it("keeps only known modes and fields", () => {
    const draft = readMetadataPolicy({ mode: "overwrite", fields: { title: "ask", mood: "ask", year: "nonsense" }, override_locks: ["title", "mood"] });
    expect(draft).toEqual({ mode: "preserve", fields: { title: "ask" }, overrideLocks: ["title"] });
  });

  it("writes per-field rules only where they differ from the policy", () => {
    expect(writeMetadataPolicy({ mode: "fill_missing", fields: { title: "fill_missing", year: "prefer_source" }, overrideLocks: [] })).toEqual({
      mode: "fill_missing",
      fields: { year: "prefer_source" },
    });
    expect(writeMetadataPolicy({ mode: "preserve", fields: {}, overrideLocks: ["genres", "title"] })).toEqual({
      mode: "preserve",
      fields: {},
      override_locks: ["genres", "title"],
    });
  });

  it("says when a policy can change values Sonara has", () => {
    expect(replacesMetadata({ mode: "preserve", fields: {}, overrideLocks: [] })).toBe(false);
    expect(replacesMetadata({ mode: "fill_missing", fields: {}, overrideLocks: [] })).toBe(false);
    expect(replacesMetadata({ mode: "prefer_source", fields: {}, overrideLocks: [] })).toBe(true);
    expect(replacesMetadata({ mode: "preserve", fields: { year: "prefer_verified" }, overrideLocks: [] })).toBe(true);
    expect(replacesMetadata({ mode: "preserve", fields: {}, overrideLocks: ["title"] })).toBe(true);
  });

  it("is offered in the wizard", () => {
    expect(Matching.available).toBe(true);
    expect(Matching.owner).toBe("MI");
  });
});
