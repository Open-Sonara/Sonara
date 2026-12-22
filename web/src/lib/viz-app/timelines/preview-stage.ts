/**
 * Sonara Visualizer (Phase 44): the timeline editor's preview. A stage of its own (contracts-host.md: an editor that
 * previews a document being edited keeps its own stage and disposes it) that plays the document being edited at the
 * editor's position: the player's while the song plays here, else the playhead of the editor, so any moment can be looked
 * at without playing. It reads the song's stored analysis, so it never taps the player's sound a second time, and the
 * preview says so ("From stored analysis").
 *
 * Loaded only with `import()` when somebody opens the preview. It reads the player; it never touches playback.
 * Not desktop-synced; no `next/*` imports.
 */
import type { AnalysisHub, Backend, Clock, PaletteSpec, PresetDocument, SafetySettings, Stage, StageMedia, StageStatus, TimelineDocument } from "@/lib/visualizer";
import type { ChoiceTarget } from "@/lib/visualizer/scene/timeline";
import type { TransitionSpec } from "@/lib/visualizer/scene/types";
import { vizApi } from "../api";
import type { PresetRef } from "../types";

export interface PreviewClock {
  position(): number;
  playing(): boolean;
  rate(): number;
  duration(): number;
}

export interface PreviewOptions {
  trackId: string;
  clock: PreviewClock;
  timeline: TimelineDocument;
  /** What shows before the timeline names a preset. */
  startPreset: PresetRef;
  safety: Partial<SafetySettings> | null;
  /** How this device draws (its settings); "auto" lets the engine choose. */
  backend: Backend | "auto";
  media: Partial<StageMedia>;
  onStatus(status: StageStatus): void;
  /** The preset on screen changed (its name, or null when it couldn't be shown). */
  onPreset(ref: PresetRef, name: string | null, problem: string | null): void;
}

export interface TimelinePreview {
  readonly stage: Stage;
  readonly hub: AnalysisHub;
  /** The preset shown now and its document (for saving a picture). */
  readonly shown: { ref: PresetRef; doc: PresetDocument } | null;
  readonly palette: PaletteSpec | null;
  readonly safety: SafetySettings;
  readonly backend: Backend | "auto";
  setTimeline(doc: TimelineDocument): void;
  /** The stored analysis as `GET /visualizer/analysis` answers it; null with a reason while there is none. */
  setAnalysis(answer: unknown, reason?: string | null): void;
  setStartPreset(ref: PresetRef): void;
  dispose(): void;
}

const HEX = /^#[0-9a-f]{6}$/i;

/** A colors key ("artwork", "#112233,#445566") on top of the preset's palette. */
export function paletteFromKey(value: string, base: PaletteSpec): PaletteSpec {
  const colors = value
    .split(",")
    .map((c) => c.trim())
    .filter((c) => HEX.test(c));
  if (colors.length >= 2) return { ...base, source: "custom", colors: colors.slice(0, 6) };
  return { ...base, source: value };
}

const documents = new Map<string, Promise<PresetDocument | null>>();

async function presetDocument(ref: PresetRef): Promise<PresetDocument | null> {
  let found = documents.get(ref);
  if (!found) {
    found = (async () => {
      const engine = await import("@/lib/visualizer");
      if (ref.startsWith("builtin:")) return engine.loadBuiltin(ref.slice("builtin:".length));
      const detail = await vizApi.preset(ref);
      return engine.normalize(detail.document).doc ?? null;
    })().catch(() => null);
    documents.set(ref, found);
    // A preset that couldn't be read is asked for again next time.
    void found.then((doc) => doc ?? documents.delete(ref));
  }
  return found;
}

export async function openTimelinePreview(container: HTMLElement, options: PreviewOptions): Promise<TimelinePreview> {
  const [engine, codec] = await Promise.all([import("@/lib/visualizer"), import("@/lib/visualizer/analysis/codec")]);
  const stored = engine.createStoredSource();
  const clock: Clock = {
    position: () => options.clock.position(),
    duration: () => options.clock.duration(),
    playing: () => options.clock.playing(),
    rate: () => options.clock.rate(),
    trackId: () => options.trackId,
    audible: () => false,
  };
  const hub = new engine.AnalysisHub({ clock, sources: [stored] });
  const safety = engine.cleanSafety(options.safety);
  let start = options.startPreset;
  let shown: { ref: PresetRef; doc: PresetDocument } | null = null;
  let palette: PaletteSpec | null = null;
  let paletteKey: string | null = null;
  let transition: TransitionSpec | undefined;
  let wanted: PresetRef | null = null;
  let disposed = false;

  const show = async (ref: PresetRef) => {
    wanted = ref;
    const doc = await presetDocument(ref);
    if (disposed || wanted !== ref) return;
    if (!doc) {
      options.onPreset(ref, null, "This preset isn’t there any more, or isn’t shared with you.");
      return;
    }
    const result = await stage.show(doc, { ref, transition, deliberate: true });
    if (disposed || result.superseded) return;
    if (result.shown) {
      shown = { ref, doc };
      if (paletteKey) applyPalette(paletteKey);
      options.onPreset(ref, doc.meta.name, null);
    } else options.onPreset(ref, doc.meta.name, result.error?.message ?? "This preset can’t be shown here.");
  };

  const applyPalette = (value: string | null) => {
    paletteKey = value;
    const base = shown?.doc.scene.palette;
    palette = value && base ? paletteFromKey(value, base) : null;
    stage.setPalette(palette);
  };

  const stage = engine.createStage(container, {
    hub,
    safety,
    backend: options.backend,
    media: options.media,
    timeline: options.timeline,
    onStatus: options.onStatus,
    onChoice(target: ChoiceTarget, value: string) {
      if (target === "preset") void show(value);
      else if (target === "palette") applyPalette(value);
      else if (target === "transition") transition = { type: value, duration: 1.2 };
    },
  });

  /** The preset named at the position, or the start one: what shows after a jump back before the first key. */
  const presetAt = (doc: TimelineDocument, at: number): PresetRef => {
    const track = doc.tracks.find((t) => t.target === "preset" && t.enabled);
    let ref: PresetRef = start;
    for (const k of track?.keys ?? []) {
      if (k.time > at) break;
      if (typeof k.value === "string") ref = k.value;
    }
    return ref;
  };

  let timeline = options.timeline;
  void show(presetAt(timeline, options.clock.position()));

  // A jump back before the first key: the runner says nothing then, so the preview goes back to the start preset itself.
  let lastRef = presetAt(timeline, options.clock.position());
  const watch = window.setInterval(() => {
    const ref = presetAt(timeline, options.clock.position());
    if (ref !== lastRef) {
      lastRef = ref;
      if (ref !== wanted) void show(ref);
    }
  }, 250);

  return {
    stage,
    hub,
    safety,
    backend: options.backend,
    get shown() {
      return shown;
    },
    get palette() {
      return palette;
    },
    setTimeline(doc) {
      timeline = doc;
      stage.setTimeline(doc);
      if (!doc.tracks.some((t) => t.target === "palette" && t.enabled && t.keys.length)) applyPalette(null);
      const ref = presetAt(doc, options.clock.position());
      if (ref !== wanted) void show(ref);
    },
    setAnalysis(answer, reason = null) {
      const parsed = answer ? codec.parseStored(answer) : null;
      stored.setAnalysis(options.trackId, parsed, parsed ? null : reason);
    },
    setStartPreset(ref) {
      start = ref;
      const now = presetAt(timeline, options.clock.position());
      if (now !== wanted) void show(now);
    },
    dispose() {
      disposed = true;
      window.clearInterval(watch);
      stage.dispose();
    },
  };
}
