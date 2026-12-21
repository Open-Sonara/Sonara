/**
 * Sonara Visualizer (Phase 44): a Rewind played as visuals ("Play as visuals"). The cards are the report's own, one after the
 * other over a picture, drawn with Rewind's `SlideContent` on a plate that keeps them readable. Nothing is asked of the server
 * that the Rewind page doesn't have, and no sound is started: the picture moves to what plays, or slowly when nothing does.
 *
 * Works for every report with Rewind's cards: Rewind, one artist's or genre's, Time Machine's saved ones, and a Blend's recap
 * (its own cards name their music in the same way).
 * Not desktop-synced; no `next/*` imports.
 */
import type { RewindReport, RewindScope } from "@/lib/api/types";
import { artworkSrc, plural, slideTitle, storySlides, type StorySlide } from "@/lib/rewind/rewind";

/** What opens when the person has nothing chosen for it: slow and even, so words stay readable on it. */
export const RECAP_PRESET = "builtin:aurora";
/** Seconds a card stays: long enough to read it, and never so long that it seems stuck. */
export const SCENE_SECONDS = { least: 6, most: 16, opening: 5 } as const;
/** About three words a second, slower than people read, because the picture behind draws the eye too. */
const WORDS_PER_SECOND = 3;

/** Whose cover gives the picture its colors: the query of `GET /visualizer/palette`. */
export type SceneColors = { track_id: string } | { album_id: string } | { artist_id: string };

export interface RecapScene {
  /** The same for the same report, for React keys. */
  id: string;
  /** For `SlideContent`; null: the opening, with `title` and `line`. */
  slide: StorySlide | null;
  /** Announced to screen readers when the scene begins. */
  title: string;
  line: string | null;
  /** The cover the scene is about (512 px), for the picture's `media`; null: keep the one before. */
  artwork: string | null;
  /** Null: the colors stay as they were. */
  colors: SceneColors | null;
  seconds: number;
}

type Subject = { artwork: string | null; colors: SceneColors };

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

function named(value: unknown, key: "track_id" | "album_id" | "artist_id"): Subject | null {
  if (!isObject(value) || typeof value.id !== "string") return null;
  const artwork = artworkSrc(typeof value.artwork_id === "string" ? value.artwork_id : null);
  return { artwork, colors: { [key]: value.id } as SceneColors };
}

/** The recording, album or artist a card is about: its own, else the first of its list. */
function subjectOf(card: unknown): Subject | null {
  if (!isObject(card)) return null;
  const own = named(card.track, "track_id") ?? named(card.album, "album_id") ?? named(card.artist, "artist_id");
  if (own) return own;
  for (const list of [card.recordings, card.tracks, card.artists])
    if (Array.isArray(list)) {
      const first = list.map((item) => subjectOf(item)).find((found) => found !== null);
      if (first) return first;
    }
  return null;
}

const NOT_READ = /^(?:type|code|basis|artwork_id|(?:.+_)?id)$/;

/** Words and numbers a card shows, roughly: what decides how long it stays. */
function words(value: unknown): number {
  if (typeof value === "string") return value.split(/\s+/).filter(Boolean).length;
  if (typeof value === "number") return 1;
  if (Array.isArray(value)) return value.reduce<number>((sum, item) => sum + words(item), 0);
  if (isObject(value)) return Object.entries(value).reduce((sum, [key, item]) => (NOT_READ.test(key) ? sum : sum + words(item)), 0);
  return 0;
}

function secondsFor(slide: StorySlide): number {
  if (slide.kind === "module") return SCENE_SECONDS.most; // the module's own content, loaded when it is shown
  const read = words(slide.kind === "card" ? slide.card : slide.personality) / WORDS_PER_SECOND;
  return Math.round(Math.min(SCENE_SECONDS.most, Math.max(SCENE_SECONDS.least, 3 + read)));
}

export interface RecapInput {
  /** "2026", "Night Coast, 2026", "Summer 2020 Rewind". */
  title: string;
  report: Pick<RewindReport, "available" | "cards" | "personality" | "totals"> & { scope?: RewindScope | null };
  /** The slides as the page shows them, with a module's cards; the report's own when left out. */
  slides?: StorySlide[];
}

/** The scenes of a report in order; none when there was too little listening to tell. */
export function recapScenes({ title, report, slides = storySlides(report) }: RecapInput): RecapScene[] {
  if (!report.available || slides.length === 0) return [];
  const scenes = slides.map((slide, index): RecapScene => {
    const subject = slide.kind === "card" ? subjectOf(slide.card) : null;
    const id = slide.kind === "card" ? slide.card.type : slide.kind === "module" ? `${slide.moduleId}:${slide.source}` : slide.kind;
    return { id: `${index}:${id}`, slide, title: slideTitle(slide), line: null, artwork: subject?.artwork ?? null, colors: subject?.colors ?? null, seconds: secondsFor(slide) };
  });
  const { scope } = report;
  const about: Subject | null = scope?.kind === "artist" ? named(scope, "artist_id") : null;
  const first = scenes.find((scene) => scene.artwork !== null) ?? null;
  return [
    {
      id: "opening",
      slide: null,
      title,
      line: `${plural(report.totals.plays, "play")} of ${plural(report.totals.tracks, "track")}`,
      artwork: about?.artwork ?? first?.artwork ?? null,
      colors: about?.artwork ? about.colors : (first?.colors ?? null),
      seconds: SCENE_SECONDS.opening,
    },
    ...scenes,
  ];
}

export const recapSeconds = (scenes: readonly RecapScene[]): number => scenes.reduce((sum, scene) => sum + scene.seconds, 0);

/** The scene shown after `seconds` of playing, and how far it is (0–1). After the end: the last one, finished. */
export function sceneAt(scenes: readonly RecapScene[], seconds: number): { index: number; progress: number } | null {
  if (scenes.length === 0) return null;
  let left = Math.max(0, seconds);
  for (let index = 0; index < scenes.length; index += 1) {
    if (left < scenes[index].seconds) return { index, progress: left / scenes[index].seconds };
    left -= scenes[index].seconds;
  }
  return { index: scenes.length - 1, progress: 1 };
}

/** The moment a scene begins, for "back" and "next". */
export const sceneStart = (scenes: readonly RecapScene[], index: number): number => recapSeconds(scenes.slice(0, Math.max(0, index)));
