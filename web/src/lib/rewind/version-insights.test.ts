import { describe, expect, it } from "vitest";
import type { RewindCard, RewindReport } from "@/lib/api/types";
import { CARD_TYPES, SLIDE_TITLES, VERSION_INSIGHTS, rewindPreferences, storySlides, toggleHiddenCard } from "./rewind";

const track = { id: "t1", title: "Shooting Stars (Remix)", artists: ["Other Band"], album: null, album_id: null, artwork_id: null, year: null };

function report(cards: RewindCard[]): Pick<RewindReport, "available" | "cards" | "personality"> {
  return { available: true, cards, personality: null };
}

describe("Phase 33 version insights", () => {
  it("draws the new cards and leaves out empty ones", () => {
    const cards: RewindCard[] = [
      { type: "favorite_cover_artist", artist: { id: "a1", name: "Jane Doe", artwork_id: null }, plays: 3, covers: 2 },
      { type: "favorite_remix", track, plays: 2, remixers: ["DJ Test"] },
      { type: "favorite_remix", track: null, plays: 2, remixers: [] },
      { type: "most_versions", title: "Shooting Stars", original_artist: "Bag Raiders", count: 5, played: 4, liked: 1 },
    ];
    const slides = storySlides(report(cards));
    expect(slides.map((s) => (s.kind === "card" ? s.card.type : s.kind))).toEqual(["favorite_cover_artist", "favorite_remix", "most_versions"]);
    expect(SLIDE_TITLES.favorite_cover_artist).toBe("Favorite cover artist");
    expect(SLIDE_TITLES.favorite_remix).toBe("Favorite remix");
  });

  it("lists every version insight, all of them cards this client draws", () => {
    const known = new Set<string>(CARD_TYPES);
    expect(VERSION_INSIGHTS.map((v) => v.type)).toEqual([
      "top_composition",
      "version_mix",
      "top_original",
      "top_cover",
      "favorite_cover_artist",
      "favorite_remix",
      "favorite_remixer",
      "most_versions",
    ]);
    expect(VERSION_INSIGHTS.every((v) => known.has(v.type) && v.label && v.description)).toBe(true);
  });

  it("reads and toggles the insights a listener turned off", () => {
    expect(rewindPreferences(null).hiddenCards).toEqual([]);
    const prefs = { preferences: { rewind: { show_personality: false, hidden_cards: ["favorite_remix", "top_track", 3] } } };
    // only version insights can be hidden; anything else is ignored
    expect(rewindPreferences(prefs)).toEqual({ showPersonality: false, hiddenCards: ["favorite_remix"] });
    expect(toggleHiddenCard(["favorite_remix"], "top_cover", false)).toEqual(["top_cover", "favorite_remix"]);
    expect(toggleHiddenCard(["top_cover", "favorite_remix"], "top_cover", true)).toEqual(["favorite_remix"]);
    expect(toggleHiddenCard([], "most_versions", true)).toEqual([]);
  });
});
