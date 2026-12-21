import { describe, expect, it } from "vitest";
import type { RewindCard, RewindReport } from "@/lib/api/types";
import { storySlides, withModuleSlides } from "@/lib/rewind/rewind";
import { recapScenes, recapSeconds, SCENE_SECONDS, sceneAt, sceneStart } from "./rewind";

const track = (id: string, artwork: string | null = `art-${id}`) => ({ id, title: `Song ${id}`, artists: ["Someone"], album: "Album", album_id: "al", artwork_id: artwork, year: 2020 });
const artist = (id: string) => ({ id, name: `Artist ${id}`, artwork_id: `art-${id}` });

const cards: RewindCard[] = [
  { type: "listening_time", minutes: 5230, hours: 87, previous_minutes: 4000 },
  { type: "top_track", track: track("t1"), plays: 40, runners_up: [{ track: track("t2"), plays: 30 }, { track: null, plays: 2 }] },
  { type: "top_artist", artist: artist("a1"), plays: 90, runners_up: [] },
  { type: "top_album", album: { id: "al1", title: "An album", artist: "Someone", artwork_id: null, year: 1999 }, plays: 12, runners_up: [] },
  { type: "new_favorites", artists: [{ artist: artist("a2"), plays: 9 }] },
  { type: "first_track", track: null, played_at: "2026-01-01T00:00:00Z" },
];

function report(over: Partial<RewindReport> = {}): RewindReport {
  return {
    available: true,
    cards,
    personality: { code: "explorer", name: "The Explorer", summary: "You played a lot of new music.", reasons: ["One.", "Two."], runner_up: null, note: "" },
    totals: { listening_ms: 1, plays: 1234, completed: 1, skips: 0, tracks: 310, artists: 80, albums: 60, active_days: 200 },
    scope: null,
    ...over,
  } as RewindReport;
}

describe("a Rewind as visuals", () => {
  it("opens with the period and shows the cards the page shows, in their order", () => {
    const scenes = recapScenes({ title: "2026", report: report() });
    expect(scenes.map((s) => s.title)).toEqual(["2026", "Listening time", "Top track", "Top artist", "Top album", "New favorites", "Listening personality"]);
    expect(scenes[0]).toMatchObject({ slide: null, line: "1,234 plays of 310 tracks", seconds: SCENE_SECONDS.opening });
    expect(scenes.slice(1).map((s) => s.slide)).toEqual(storySlides(report()));
    expect(new Set(scenes.map((s) => s.id)).size).toBe(scenes.length);
  });

  it("takes covers and colors from what a card is about, and keeps the ones before otherwise", () => {
    const [opening, time, song, person, album, favorites] = recapScenes({ title: "2026", report: report() });
    expect(song).toMatchObject({ artwork: "/api/v1/artwork/art-t1?size=512", colors: { track_id: "t1" } });
    expect(person.colors).toEqual({ artist_id: "a1" });
    expect(album).toMatchObject({ artwork: null, colors: { album_id: "al1" } });
    expect(favorites.colors).toEqual({ artist_id: "a2" });
    expect(time).toMatchObject({ artwork: null, colors: null });
    expect(opening).toMatchObject({ artwork: song.artwork, colors: song.colors });
  });

  it("is about the artist when the Rewind is", () => {
    const scope = { kind: "artist" as const, id: "a7", name: "Night Coast", artwork_id: "x7" };
    expect(recapScenes({ title: "Night Coast, 2026", report: report({ scope }) })[0]).toMatchObject({ artwork: "/api/v1/artwork/x7?size=512", colors: { artist_id: "a7" } });
    const genre = { kind: "genre" as const, id: "g1", name: "Ambient", artwork_id: null };
    expect(recapScenes({ title: "Ambient, 2026", report: report({ scope: genre }) })[0].colors).toEqual({ track_id: "t1" });
  });

  it("reads the cards of a Blend's recap", () => {
    const shared = { type: "blend_shared_tracks", tracks: [{ track: track("b1"), plays: 3, listeners: 2 }] } as unknown as RewindCard;
    const scenes = recapScenes({ title: "January", report: report(), slides: [{ kind: "card", card: shared }] });
    expect(scenes[1]).toMatchObject({ artwork: "/api/v1/artwork/art-b1?size=512", colors: { track_id: "b1" } });
  });

  it("gives longer cards more time, and a module's card the most", () => {
    const extra = { kind: "module" as const, moduleId: "m.x", moduleName: "X", title: "Concerts", source: "/rewind" };
    const scenes = recapScenes({ title: "2026", report: report(), slides: withModuleSlides(storySlides(report()), [extra]) });
    const by = (title: string) => scenes.find((s) => s.title === title)!.seconds;
    expect(by("Listening time")).toBe(SCENE_SECONDS.least);
    expect(by("Top track")).toBeGreaterThan(by("Listening time"));
    expect(by("Concerts")).toBe(SCENE_SECONDS.most);
    expect(scenes.every((s) => s.seconds <= SCENE_SECONDS.most)).toBe(true);
  });

  it("has nothing to show for too little listening", () => {
    expect(recapScenes({ title: "2026", report: report({ available: false, cards: [] }) })).toEqual([]);
    expect(recapScenes({ title: "2026", report: report({ cards: [], personality: null }) })).toEqual([]);
  });

  it("finds the scene of a moment and the moment of a scene", () => {
    const scenes = recapScenes({ title: "2026", report: report() });
    expect(sceneAt(scenes, 0)).toEqual({ index: 0, progress: 0 });
    expect(sceneAt(scenes, SCENE_SECONDS.opening / 2)).toEqual({ index: 0, progress: 0.5 });
    expect(sceneAt(scenes, sceneStart(scenes, 2))).toEqual({ index: 2, progress: 0 });
    expect(sceneAt(scenes, recapSeconds(scenes) + 60)).toEqual({ index: scenes.length - 1, progress: 1 });
    expect(sceneAt([], 3)).toBeNull();
    expect(sceneStart(scenes, -1)).toBe(0);
  });
});
