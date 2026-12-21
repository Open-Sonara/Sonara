/**
 * Sonara Visualizer (Phase 44): what the person wants on every picture, put on top of a preset that knows nothing of it.
 * "Title and artists when a song starts", "lyrics over the picture, one line at the bottom", "covers stand still".
 * Pure, types only from the engine (nothing of it is loaded); the stage checks the result like any document.
 * Keep the undressed document for editors, saving and exporting. Not desktop-synced; no `next/*` imports.
 */
import type { Layer, PresetDocument, Scene } from "@/lib/visualizer/scene/types";
import type { VizLyrics, VizSettings } from "./types";

export interface Wishes {
  trackInfo?: VizSettings["track_info"];
  lyrics?: VizLyrics | null;
  /** False: covers stand still and backgrounds don't drift. */
  artworkMotion?: boolean;
}

/** As many layers as a scene may have (the engine's `LIMITS.layers`). */
const MOST_LAYERS = 16;
const TRANSFORM = { x: 0, y: 0, scale: 1, stretch: 1, rotation: 0 };
const STYLES = { line: "subtitle", words: "lines", scroll: "scroll" } as const;
const SIZES = { line: 0.075, words: 0.06, scroll: 0.05 } as const;
const PLACES = { top: "top", middle: "center", bottom: "bottom" } as const;

/** Wishes that change nothing. */
export const NO_WISHES: Wishes = {};

/** The settings' wishes. */
export function wishesOf(settings: Pick<VizSettings, "track_info" | "lyrics" | "artwork_motion">): Wishes {
  return { trackInfo: settings.track_info, lyrics: settings.lyrics, artworkMotion: settings.artwork_motion };
}

/**
 * The document with the person's wishes: a title layer or a lyrics layer on top where the preset has none of its own (a
 * preset's own stay as it made them), titles hidden with "off", covers stilled. The same document when nothing changes.
 */
export function dress(doc: PresetDocument, wishes: Wishes): PresetDocument {
  const scene = dressScene(doc.scene, wishes);
  const fallback = doc.fallback ? dressScene(doc.fallback, wishes) : undefined;
  if (scene === doc.scene && fallback === doc.fallback) return doc;
  return { ...doc, scene, ...(fallback ? { fallback } : {}) };
}

function dressScene(scene: Scene, wishes: Wishes): Scene {
  let changed = false;
  const layers = scene.layers.map((layer) => {
    const next = dressLayer(layer, wishes);
    if (next !== layer) changed = true;
    return next;
  });
  const has = (type: string) => layers.some((l) => l.type === type);
  const take = (wanted: string) => {
    let id = wanted;
    for (let i = 2; layers.some((l) => l.id === id); i += 1) id = `${wanted}-${i}`;
    return id;
  };
  const { lyrics, trackInfo } = wishes;
  if (lyrics?.on && !has("lyrics") && layers.length < MOST_LAYERS) {
    const style = STYLES[lyrics.style] ?? "subtitle";
    const size = Math.round(Math.min(0.25, Math.max(0.03, (SIZES[lyrics.style] ?? 0.07) * lyrics.size)) * 1000) / 1000;
    layers.push(added(take("your-lyrics"), "lyrics", {
      style,
      place: PLACES[lyrics.position] ?? "bottom",
      size,
      plate: lyrics.background ? 0.55 : 0,
      shadow: lyrics.background ? 0.2 : 0.6,
      without: "nothing",
    }));
    changed = true;
  }
  if ((trackInfo === "always" || trackInfo === "change") && !has("track-info") && layers.length < MOST_LAYERS) {
    layers.push(added(take("your-song"), "track-info", { place: "top_left", size: 0.05, when: trackInfo, stay: 8, album: false }));
    changed = true;
  }
  return changed ? { ...scene, layers } : scene;
}

function dressLayer(layer: Layer, wishes: Wishes): Layer {
  if (layer.type === "track-info" && wishes.trackInfo === "off" && layer.visible) return { ...layer, visible: false };
  if (wishes.artworkMotion === false) {
    if (layer.type === "artwork" && layer.params.still !== true) return { ...layer, params: { ...layer.params, still: true } };
    if (layer.type === "backdrop" && layer.params.drift !== 0) return { ...layer, params: { ...layer.params, drift: 0 } };
  }
  return layer;
}

function added(id: string, type: string, params: Layer["params"]): Layer {
  return { id, type, visible: true, opacity: 1, blend: "normal", transform: { ...TRANSFORM }, params };
}
