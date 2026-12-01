import { describe, expect, it } from "vitest";
import type { LyricsCandidate } from "@/lib/api/types";
import { candidateSource, keepNote, replaceNote, retimedNote } from "./preview";
import { LYRICS_PROVIDERS, fullOrder, looksLikeEmail, lyricsSettingsProblems, moveProvider } from "./providers";

describe("lyrics provider order (Phase 33)", () => {
  it("keeps every source once, in the order given, missing ones last", () => {
    expect(fullOrder(undefined)).toEqual(LYRICS_PROVIDERS);
    expect(fullOrder(["lrclib", "lrclib", "nope", "sidecar"])).toEqual(["lrclib", "sidecar", "embedded", "lrcred", "retimed"]);
  });

  it("moves a source up or down, never past the ends", () => {
    const order = fullOrder(undefined);
    expect(moveProvider(order, 2, -1)).toEqual(["embedded", "lrclib", "sidecar", "lrcred", "retimed"]);
    expect(moveProvider(order, 0, -1)).toEqual(order);
    expect(moveProvider(order, 4, 1)).toEqual(order);
  });

  it("asks for a contact email address before lrc.red can be turned on", () => {
    expect(lyricsSettingsProblems({ lrcred_enabled: false, lrcred_contact: null })).toEqual({});
    expect(lyricsSettingsProblems({ lrcred_enabled: true, lrcred_contact: "" }).lrcred_contact).toMatch(/contact email/);
    expect(lyricsSettingsProblems({ lrcred_enabled: false, lrcred_contact: "admin" }).lrcred_contact).toMatch(/email address/);
    expect(lyricsSettingsProblems({ lrcred_enabled: true, lrcred_contact: "admin@example.org" })).toEqual({});
    expect(looksLikeEmail(" admin@example.org ")).toBe(true);
  });
});

describe("lyrics sources in the chooser (Phase 33)", () => {
  const candidate = (over: Partial<LyricsCandidate>) => ({ source: "retimed", current: false, ratio: null, ratio_basis: null, ...over }) as LyricsCandidate;

  it("names lrc.red and the retimed original", () => {
    expect(candidateSource(candidate({ source: "lrcred" }))).toBe("lrc.red");
    expect(candidateSource(candidate({ source: "retimed" }))).toBe("The original recording’s lyrics, retimed");
    expect(keepNote(candidate({ source: "lrcred" }))).toMatch(/credited to it/);
    expect(replaceNote({ status: "found", source: "lrcred" } as never, candidate({}))).toBe("Replaces the lyrics from lrc.red.");
  });

  it("explains how retimed lyrics were made", () => {
    expect(retimedNote(candidate({ ratio: 1.25, ratio_basis: "bpm" }))).toBe(
      "This version plays 1.25 times as fast as the original (by their measured tempo), so every timing was brought forward to match.",
    );
    expect(retimedNote(candidate({ ratio: 0.8, ratio_basis: "duration" }))).toBe(
      "This version plays 1.25 times as slow as the original (by their lengths), so every timing was pushed back to match.",
    );
    expect(retimedNote(candidate({ ratio: 1, ratio_basis: "duration" }))).toMatch(/original’s speed/);
    expect(retimedNote(candidate({}))).toBeNull();
  });
});
