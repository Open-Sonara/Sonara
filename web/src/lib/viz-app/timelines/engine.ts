/**
 * Sonara Visualizer (Phase 44): the parts of the engine the timeline editor needs for its lists (what a track can move,
 * marker kinds, eases, transitions, colors) and for the preview, loaded with `import()` when the editor opens. Nothing
 * here is in a page's first load.
 * Not desktop-synced; no `next/*` imports.
 */
import type { TargetLists, TargetLookup } from "./targets";

export interface Named {
  id: string;
  label: string;
}

export interface TimelineEngine {
  lookup: TargetLookup;
  lists: TargetLists;
  markerKinds: readonly Named[];
  eases: readonly Named[];
  transitions: readonly Named[];
  /** Where colors can come from, as a key of a "Colors" track says it (without "custom": that's a list of colors). */
  paletteSources: readonly Named[];
  builtinIds: readonly string[];
  defaultPreset: string;
  normalizeTimeline: typeof import("@/lib/visualizer/scene/normalize").normalizeTimeline;
  /** A number track's value at a time, as the engine plays it. */
  valueAt: typeof import("@/lib/visualizer/scene/timeline").valueAt;
}

/** How a key gets there from the one before, said plainly. */
const EASE_LABELS: Record<string, string> = {
  linear: "Evenly",
  hold: "Jumps when it’s reached",
  ease: "Soft start and end",
  square: "Slow, then fast",
  sqrt: "Fast, then slow",
  exp: "Late and sudden",
  smoothstep: "Soft",
};

let loading: Promise<TimelineEngine> | null = null;

export function loadTimelineEngine(): Promise<TimelineEngine> {
  loading ??= Promise.all([
    import("@/lib/visualizer/scene/catalog"),
    import("@/lib/visualizer/scene/common"),
    import("@/lib/visualizer/scene/timeline"),
    import("@/lib/visualizer/scene/palette"),
    import("@/lib/visualizer/scene/normalize"),
    import("@/lib/visualizer/transitions/index"),
    import("@/lib/visualizer/presets/index"),
  ]).then(
    ([catalog, common, timeline, palette, normalize, transitions, presets]) => ({
      lookup: catalog.CATALOG,
      lists: { layer: common.LAYER_PARAMS, transform: common.TRANSFORM_PARAMS, camera: common.CAMERA_PARAMS, scene: common.SCENE_PARAMS, palette: common.PALETTE_PARAMS },
      markerKinds: timeline.MARKER_KINDS,
      eases: timeline.TIMELINE_EASES.map((id) => ({ id, label: EASE_LABELS[id] ?? id })),
      transitions: transitions.TRANSITIONS.map((t) => ({ id: t.spec.id, label: t.spec.label })),
      paletteSources: palette.PALETTE_SOURCES.filter((s) => s.id !== "custom"),
      builtinIds: presets.BUILTIN.map((b) => b.id),
      defaultPreset: `builtin:${presets.DEFAULT_PRESET}`,
      normalizeTimeline: normalize.normalizeTimeline,
      valueAt: timeline.valueAt,
    }),
    (error: unknown) => {
      loading = null; // the files didn't load: the next one who asks tries again
      throw error;
    },
  );
  return loading;
}
