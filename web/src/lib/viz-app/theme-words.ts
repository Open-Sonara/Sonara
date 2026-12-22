/**
 * Sonara Visualizer (Phase 44), U5: what a theme says about the visualizer (`components.now_playing.visualizer_…`), in
 * words for the theme pages. A module's visualizer component (`now_playing.visualizer`) is one of the theme's parts and listed
 * with them. Nothing of the engine: names of built-in presets come from the server when it can say them.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ThemeComponents } from "@/lib/api/types";

export type ThemeNowPlaying = Partial<ThemeComponents["now_playing"]> | undefined;

export interface ThemeVisualizer {
  /** A preset that comes with Sonara (`builtin:…`) to look up, or null. */
  preset: string | null;
  /** The id of a preset template the theme suggests (not a built-in one). */
  template: string | null;
  colors: string | null;
  transition: string | null;
}

const COLORS: Record<NonNullable<ThemeComponents["now_playing"]["visualizer_palette"]>, string> = {
  preset: "the preset’s own colors",
  artwork: "the colors of the cover",
  theme: "the theme’s colors",
};

/** "neon-city" → "Neon city": a stand-in while the server's name isn't known. */
export function readable(id: string): string {
  const words = id.replace(/^builtin:/, "").replace(/[-_]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : id;
}

/** What the theme sets for the visualizer; null when it sets nothing. */
export function themeVisualizer(nowPlaying: ThemeNowPlaying): ThemeVisualizer | null {
  if (!nowPlaying) return null;
  const preset = nowPlaying.visualizer_preset ?? null;
  const out: ThemeVisualizer = {
    preset: preset?.startsWith("builtin:") ? preset : null,
    template: preset && !preset.startsWith("builtin:") ? preset : null,
    colors: nowPlaying.visualizer_palette ? COLORS[nowPlaying.visualizer_palette] : null,
    transition: nowPlaying.visualizer_transition ? readable(nowPlaying.visualizer_transition).toLowerCase() : null,
  };
  return out.preset || out.template || out.colors || out.transition ? out : null;
}

/** The parts of the sentence, in order: "begins with Aurora", "the colors of the cover", "changes by a crossfade". */
export function themeVisualizerParts(v: ThemeVisualizer, presetName: string | null, templateName: string | null): string[] {
  const parts: string[] = [];
  if (v.preset) parts.push(`begins with ${presetName ?? readable(v.preset)}`);
  else if (v.template) parts.push(`suggests the preset ${templateName ?? v.template}, offered to people who use the theme`);
  if (v.colors) parts.push(`uses ${v.colors}`);
  if (v.transition) parts.push(`changes presets with “${v.transition}”`);
  return parts;
}
