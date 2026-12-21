/**
 * A preset that runs: its layers and effects as instances, its own palette and clock, and everything that moves its
 * numbers. A compositor draws it. One broken layer is left out and reported; the others go on.
 */
import { createFrame } from "../analysis/frame";
import type { AnalysisNeeds } from "../analysis/sources/types";
import { glide } from "../analysis/features";
import type { EffectSpec } from "../scene/definitions";
import { GraphProgram } from "../scene/graph";
import { type LiveEffect, type LiveLayer, LiveScene, type Lookup, type Slot } from "../scene/live";
import { MappingRunner } from "../scene/mapping";
import { PaletteState, type ResolvedPalette } from "../scene/palette";
import { cleanValue, type ParamValue } from "../scene/schema";
import { addNeeds, mergeNeeds, sourceById } from "../scene/sources";
import { TimelineRunner, type ChoiceTarget, type TimelineSink } from "../scene/timeline";
import type { Backend, PresetDocument, Scene, TimelineDocument } from "../scene/types";
import type { GlContext } from "./gl/context";
import { Refusal, ShaderError } from "./gl/program";
import { ContextLost } from "./gl/programs";
import { type GlScope, ScopeClosed } from "./gl/scope";
import type { GlTexture } from "./gl/targets";
import { SceneUniforms } from "./gl/uniforms";
import type { CameraRig } from "./gl3d/camera";
import type { QualitySettings } from "./quality";
import type { EffectInstance, LayerInstance, Size, StageMedia, StageProblem, UpdateContext } from "./types";

/** A layer's own 2D canvas; under WebGL also its texture. */
export interface Surface {
  canvas: HTMLCanvasElement;
  ctx: CanvasRenderingContext2D;
  texture: GlTexture | null;
  drawn: boolean;
}

export interface RunLayer {
  live: LiveLayer;
  instance: LayerInstance;
  scope: GlScope | null;
  surface: Surface | null;
  effects: RunEffect[];
  /** Another layer uses it as a mask. */
  isMask: boolean;
  failed: boolean;
  size: Size;
}

export interface RunEffect {
  live: LiveEffect;
  instance: EffectInstance;
  scope: GlScope | null;
  failed: boolean;
  path: string;
}

export interface RunOptions {
  doc: PresetDocument;
  backend: Backend;
  gl: GlContext | null;
  size: Size;
  quality: QualitySettings;
  media: StageMedia;
  palette: ResolvedPalette;
  timeline: TimelineDocument | null;
  lookup: Lookup;
  onProblem(problem: StageProblem): void;
  onChoice(target: ChoiceTarget, value: string): void;
}

/** One frame for `step`: like `UpdateContext`, with real time. */
export interface StepInput extends Pick<UpdateContext, "frame" | "beat" | "onset" | "size" | "quality" | "media" | "pointer" | "motion"> {
  /** Real seconds. */
  dt: number;
  /** Visual seconds per second (the person's speed, reduced motion, a pause). */
  scale: number;
  /** Connections take at least this long (reduced flashing). */
  calmMs: number;
}

/** None of the preset's visible layers can be shown. */
export class NothingToShow extends Error {
  constructor(readonly problems: StageProblem[]) {
    super(problems[0]?.message ?? "Nothing in this preset can be shown here.");
    this.name = "NothingToShow";
  }
}

const seedOf = (text: string) => {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return (h >>> 0) / 4294967296;
};

/** Effects a quality level leaves out: none at 0, only cheap ones at 1. */
export function effectRuns(spec: EffectSpec, quality: QualitySettings): boolean {
  return quality.effects >= 2 || (quality.effects === 1 && spec.cost <= 10);
}

export class SceneRun {
  live!: LiveScene;
  layers: RunLayer[] = [];
  effects: RunEffect[] = [];
  scene: Scene;
  readonly palette = new PaletteState();
  /** Visual seconds. */
  time = 0;
  readonly uniforms: SceneUniforms | null;
  /** What its layers get; the same object every frame. */
  readonly ctx: UpdateContext;
  disposed = false;
  private readonly scope: GlScope | null;
  private mapper!: MappingRunner;
  private graph: GraphProgram | null = null;
  private timeline: TimelineRunner | null = null;
  private timelineTargets: Slot[] = [];
  private written: Slot[] = [];
  private readonly sink: TimelineSink;
  private readonly timelineSlots = new Map<string, Slot | null>();
  /** The camera for 3D layers: loaded with the first scene that has one. */
  private rig: CameraRig | null = null;
  private spatial = false;

  private constructor(
    private options: RunOptions,
    scene: Scene,
  ) {
    this.scene = scene;
    this.palette.set(options.palette, 0);
    this.scope = options.gl?.scope("scene") ?? null;
    this.uniforms = this.scope ? new SceneUniforms(this.scope, seedOf(options.doc.meta.name)) : null;
    this.ctx = {
      frame: createFrame(1024),
      dt: 0,
      wall: 0,
      time: 0,
      beat: false,
      onset: false,
      palette: this.palette,
      camera: null as unknown as UpdateContext["camera"],
      size: options.size,
      quality: options.quality,
      media: options.media,
      pointer: { x: 0, y: 0, pressed: false, active: false },
      motion: 1,
    };
    this.sink = {
      value: (target, value) => {
        const slot = this.timelineSlots.get(target);
        if (slot) slot.reader.write(slot.key, value);
      },
      choice: (target, value) => options.onChoice(target, value),
    };
  }

  /** Which of a document's scenes this backend draws; `software`: WebGL drawn by the processor. */
  static sceneFor(doc: PresetDocument, backend: Backend, lookup: Lookup, software = false): Scene {
    if ((backend === "webgl2" && !software) || !doc.fallback) return doc.scene;
    const fits = doc.scene.layers.every((l) => {
      const spec = lookup.layer(l.type)?.spec;
      return !l.visible || (spec?.backends.includes(backend) && !(software && spec.software === false));
    });
    return fits ? doc.scene : doc.fallback;
  }

  /** Loads and builds everything. Rejects with NothingToShow, ScopeClosed or ContextLost. */
  static async build(options: RunOptions): Promise<SceneRun> {
    const run = new SceneRun(options, SceneRun.sceneFor(options.doc, options.backend, options.lookup, options.gl?.caps.software));
    try {
      await run.assemble(run.scene, null);
      return run;
    } catch (error) {
      run.dispose();
      throw error;
    }
  }

  /** Another version of the same preset: layers that are the same type under the same name go on where they are. */
  async update(doc: PresetDocument, palette: ResolvedPalette): Promise<void> {
    const scene = SceneRun.sceneFor(doc, this.options.backend, this.options.lookup, this.options.gl?.caps.software);
    await this.assemble(scene, this.live);
    this.options = { ...this.options, doc };
    this.scene = scene;
    this.palette.set(palette, 0.4);
  }

  private async assemble(whole: Scene, before: LiveScene | null): Promise<void> {
    const { lookup, backend } = this.options;
    // The lightweight picture is its own: it takes the colors and leaves the rest.
    const scene = backend === "lite" ? { ...whole, layers: [], effects: [], mappings: [], graph: undefined } : whole;
    const live = new LiveScene(scene, this.palette, lookup, before);
    const problems: StageProblem[] = [];
    const say = (problem: StageProblem) => void problems.push(problem);
    const made: { dispose(): void }[] = [];
    const spatial = live.layers.some((l) => l.entry.spec.group === "3d");
    if (spatial && !this.rig) {
      const { CameraRig } = await import("./gl3d/camera");
      this.rig = new CameraRig(seedOf(this.options.doc.meta.name));
    }

    const keptLayers = new Map<RunLayer, RunLayer>();
    const layers = await Promise.all(
      live.layers.map(async (l): Promise<RunLayer | null> => {
        const path = `layers.${l.id}`;
        const old = this.layers.find((r) => r.live.params === l.params && !r.failed);
        if (old) {
          const next: RunLayer = { ...old, live: l, effects: [], isMask: false };
          keptLayers.set(old, next);
          return next;
        }
        if (!l.entry.spec.backends.includes(backend)) {
          say({ code: "layer_left_out", path, message: `“${l.doc.name ?? l.entry.spec.label}” needs WebGL 2 and was left out.` });
          return null;
        }
        const scope = this.options.gl?.scope(path) ?? null;
        try {
          const { create } = await l.entry.load();
          const size = this.options.size;
          const instance = await create({
            params: l.params,
            backend,
            gl: scope,
            size,
            quality: this.options.quality,
            media: this.options.media,
            palette: this.palette,
            seed: seedOf(`${this.options.doc.meta.name}/${l.id}`),
            report: (message) => this.options.onProblem({ code: "report", path, message }),
          });
          made.push({ dispose: () => (instance.dispose(), scope?.dispose()) });
          return { live: l, instance, scope, surface: null, effects: [], isMask: false, failed: false, size };
        } catch (error) {
          scope?.dispose();
          if (error instanceof ScopeClosed || error instanceof ContextLost) throw error;
          say(problemOf(error, path, l.doc.name ?? l.entry.spec.label));
          return null;
        }
      }),
    ).catch((error: unknown) => {
      for (const thing of made) thing.dispose();
      throw error;
    });

    const present = layers.filter((l): l is RunLayer => l !== null);
    const visible = scene.layers.some((l) => l.visible);
    if (visible && !present.some((l) => l.live.doc.visible)) {
      for (const thing of made) thing.dispose();
      throw new NothingToShow(problems);
    }

    const keptEffects = new Map<RunEffect, RunEffect>();
    const effectsOf = async (list: LiveEffect[], base: string, size: Size, onLayer: boolean): Promise<RunEffect[]> => {
      const out = await Promise.all(
        list.map(async (e, i): Promise<RunEffect | null> => {
          const path = `${base}effects.${i}`;
          const old = this.allEffects().find((r) => r.live.params === e.params && !r.failed);
          if (old) {
            const next: RunEffect = { ...old, live: e, path };
            keptEffects.set(old, next);
            return next;
          }
          if (!e.entry.spec.backends.includes(backend)) {
            say({ code: "effect_left_out", path, message: `The effect “${e.entry.spec.label}” needs WebGL 2 and was left out.` });
            return null;
          }
          const scope = this.options.gl?.scope(path) ?? null;
          try {
            const { create } = await e.entry.load();
            const instance = await create({ params: e.params, backend, gl: scope, size, quality: this.options.quality, onLayer });
            made.push({ dispose: () => (instance.dispose(), scope?.dispose()) });
            return { live: e, instance, scope, failed: false, path };
          } catch (error) {
            scope?.dispose();
            if (error instanceof ScopeClosed || error instanceof ContextLost) throw error;
            say({ ...problemOf(error, path, e.entry.spec.label), code: error instanceof ShaderError ? "shader" : "effect_failed" });
            return null;
          }
        }),
      );
      return out.filter((e): e is RunEffect => e !== null);
    };
    let effects: RunEffect[];
    try {
      effects = await effectsOf(live.effects, "", this.options.size, false);
      for (const layer of present) layer.effects = await effectsOf(layer.live.effects, `layers.${layer.live.id}.`, layer.size, true);
      if (this.disposed) throw new ScopeClosed();
    } catch (error) {
      for (const thing of made) thing.dispose();
      throw error;
    }

    // From here on nothing can fail: the new version takes over in one step. The old one was drawn until now.
    for (const layer of this.layers) {
      const next = keptLayers.get(layer);
      if (next) Object.assign(next, { surface: layer.surface, failed: layer.failed, size: layer.size });
      else if (!layer.failed) dropLayer(layer);
    }
    for (const effect of this.allEffects()) {
      const next = keptEffects.get(effect);
      if (next) next.failed = effect.failed;
      else if (!effect.failed) dropEffect(effect);
    }
    live.commit();
    this.live = live;
    this.spatial = spatial;
    this.layers = present;
    this.effects = effects;
    for (const layer of present) {
      const { mask } = layer.live.doc;
      const source = mask?.type === "layer" ? present.find((l) => l.live.id === mask.layer) : undefined;
      if (source) source.isMask = true;
    }
    this.mapper = new MappingRunner(scene.mappings, live);
    this.graph = scene.graph ? new GraphProgram(scene.graph, this.palette, live) : null;
    this.setTimeline(this.options.timeline);
    if (present.some((l) => l.size !== this.options.size)) this.resize(this.options.size);
    for (const problem of problems) this.options.onProblem(problem);
  }

  private allEffects(): RunEffect[] {
    return [...this.effects, ...this.layers.flatMap((l) => l.effects)];
  }

  setTimeline(timeline: TimelineDocument | null): void {
    this.options = { ...this.options, timeline };
    this.timeline = timeline ? new TimelineRunner(timeline) : null;
    this.timelineSlots.clear();
    for (const target of this.timeline?.targets ?? []) {
      const slot = this.live.slot(target);
      this.timelineSlots.set(target, slot?.spec.animatable ? slot : null);
    }
    this.timelineTargets = [...this.timelineSlots.values()].filter((s): s is Slot => s !== null);
    for (const slot of this.written) slot.reader.restore(slot.key);
    this.written = [...this.timelineTargets, ...this.mapper.slots, ...(this.graph?.slots ?? [])];
  }

  /** What this preset reads from the analysis. */
  get needs(): AnalysisNeeds {
    const needs: AnalysisNeeds = {};
    for (const layer of this.layers) mergeNeeds(needs, layer.live.entry.needs(layer.live.params.values()));
    for (const effect of this.allEffects()) if (effect.live.entry.needs) mergeNeeds(needs, effect.live.entry.needs(effect.live.params.values()));
    for (const m of this.scene.mappings) if (m.enabled) addNeeds(needs, sourceById(m.source)?.needs ?? []);
    if (this.graph) mergeNeeds(needs, this.graph.needs);
    if (this.scene.palette.behavior === "beat") needs.tempo = true;
    return needs;
  }

  /** An edit while it runs. False: the path leads nowhere, or the change needs `update`. */
  set(path: string, value: ParamValue): boolean {
    const slot = this.live.slot(path);
    if (!slot) return false;
    const id = path.startsWith("layers.") ? path.split(".")[1] : null;
    const rebuild = id !== null && path.split(".")[2] === "params" ? this.live.layer(id)?.entry.spec.rebuild : undefined;
    if (rebuild?.includes(slot.key)) return false;
    return slot.reader.edit(slot.key, cleanValue(slot.spec, value));
  }

  /** Moves everything on by a frame. */
  step(input: StepInput): void {
    const { ctx } = this;
    const { dt: real, scale, calmMs } = input;
    ctx.frame = input.frame;
    ctx.beat = input.beat;
    ctx.onset = input.onset;
    ctx.size = input.size;
    ctx.quality = input.quality;
    ctx.media = input.media;
    ctx.pointer = input.pointer;
    ctx.motion = input.motion;
    for (let i = 0; i < this.written.length; i += 1) this.written[i].reader.restore(this.written[i].key);
    this.timeline?.evaluate(ctx.frame.position, this.sink);
    // Connections follow the music in real time, also when the picture itself moves slowly.
    this.mapper.apply(ctx.frame, real, this.time, calmMs);
    this.graph?.run(ctx.frame, real, this.time);
    const dt = real * scale * this.live.scene.num("speed");
    this.time += dt;
    this.palette.update(real, this.scene.palette.behavior, this.live.colors.num("shift"), this.live.colors.num("speed") * Math.min(1, scale), ctx.beat);
    ctx.dt = dt;
    ctx.wall = real;
    ctx.time = this.time;
    ctx.camera = this.live.camera;
    ctx.space = this.spatial && this.rig ? this.rig.step(ctx) : undefined;
    for (let i = 0; i < this.layers.length; i += 1) {
      const layer = this.layers[i];
      if (!this.needed(layer)) continue;
      try {
        layer.instance.update(ctx);
        for (let k = 0; k < layer.effects.length; k += 1) this.updateEffect(layer.effects[k], ctx);
      } catch (error) {
        this.fail(layer, error);
      }
    }
    for (let i = 0; i < this.effects.length; i += 1) this.updateEffect(this.effects[i], ctx);
  }

  private updateEffect(effect: RunEffect, ctx: UpdateContext): void {
    if (effect.failed || !effect.live.doc.enabled) return;
    try {
      effect.instance.update?.(ctx);
    } catch (error) {
      this.failEffect(effect, error);
    }
  }

  /** On screen, or seen through another layer. */
  needed(layer: RunLayer): boolean {
    return !layer.failed && (layer.isMask || this.shown(layer));
  }
  shown(layer: RunLayer): boolean {
    return !layer.failed && layer.live.props.bool("visible") && layer.live.props.num("opacity") > 0.001;
  }
  effectShown(effect: RunEffect, quality: QualitySettings): boolean {
    return !effect.failed && effect.live.doc.enabled && effect.instance.active !== false && effectRuns(effect.live.entry.spec, quality);
  }

  /** A layer threw: it's taken out, the picture goes on without it. */
  fail(layer: RunLayer, error: unknown): void {
    if (layer.failed) return;
    layer.failed = true;
    this.options.onProblem(problemOf(error, `layers.${layer.live.id}`, layer.live.doc.name ?? layer.live.entry.spec.label));
    dropLayer(layer);
    for (const effect of layer.effects) if (!effect.failed) dropEffect(effect);
  }
  failEffect(effect: RunEffect, error: unknown): void {
    if (effect.failed) return;
    effect.failed = true;
    this.options.onProblem({ ...problemOf(error, effect.path, effect.live.entry.spec.label), code: "effect_failed" });
    dropEffect(effect);
  }
  /** Every layer that was there has failed. */
  get broken(): boolean {
    return this.layers.length > 0 && this.layers.every((l) => l.failed);
  }

  /** While nothing is drawn: does a layer show something that isn't true any more? */
  outdated(): boolean {
    return this.layers.some((layer) => {
      try {
        return this.needed(layer) && layer.instance.outdated?.() === true;
      } catch {
        return false;
      }
    });
  }

  resize(size: Size): void {
    this.options = { ...this.options, size };
    for (const layer of this.layers) {
      if (layer.failed) continue;
      layer.size = size;
      if (layer.surface) layer.surface.drawn = false;
      try {
        layer.instance.resize?.(size);
        for (const effect of layer.effects) if (!effect.failed) effect.instance.resize?.(size);
      } catch (error) {
        this.fail(layer, error);
      }
    }
    for (const effect of this.effects) {
      try {
        if (!effect.failed) effect.instance.resize?.(size);
      } catch (error) {
        this.failEffect(effect, error);
      }
    }
  }

  setQuality(quality: QualitySettings): void {
    this.options = { ...this.options, quality };
  }
  setMedia(media: StageMedia): void {
    this.options = { ...this.options, media };
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    for (const layer of this.layers) if (!layer.failed) dropLayer(layer);
    for (const effect of this.allEffects()) if (!effect.failed) dropEffect(effect);
    this.scope?.dispose();
  }
}

/** Follows the player: 1 while it plays, down to 0 after a pause; the picture slows to a halt instead of freezing. */
export function easeFlow(flow: number, playing: boolean, dt: number): number {
  const next = flow + ((playing ? 1 : 0) - flow) * glide(dt, playing ? 0.15 : 0.3);
  return !playing && next < 0.01 ? 0 : next;
}

function problemOf(error: unknown, path: string, label: string): StageProblem {
  if (error instanceof ShaderError) return { code: "shader", path, message: `The code of “${label}” has a mistake: ${error.message}`, lines: error.lines };
  if (error instanceof Refusal) return { code: "layer_failed", path, message: `“${label}” was left out: ${error.message}` };
  // What an exception says goes to nobody's screen as it is: only that it happened, and where.
  return { code: "layer_failed", path, message: `“${label}” stopped with an error and was left out.` };
}

function quietly(work: () => void): void {
  try {
    work();
  } catch {
    // It is on its way out; the scope frees what it held.
  }
}

function dropLayer(layer: RunLayer): void {
  quietly(() => layer.instance.dispose());
  layer.scope?.dispose();
  if (layer.surface) layer.surface.canvas.width = layer.surface.canvas.height = 0;
  layer.surface = null;
}

function dropEffect(effect: RunEffect): void {
  effect.failed = true;
  quietly(() => effect.instance.dispose());
  effect.scope?.dispose();
}
