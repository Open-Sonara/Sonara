/**
 * A scene while it runs: the normalized document plus this frame's values. Paths ("layers.bars.params.gap") lead to
 * slots, and everything that moves numbers (mappings, graph, timeline, editors) writes through them.
 */
import type { EffectEntry, LayerEntry } from "./definitions";
import { BACKGROUND_PARAMS, CAMERA_PARAMS, LAYER_PARAMS, PALETTE_PARAMS, SCENE_PARAMS, TRANSFORM_PARAMS } from "./common";
import type { PaletteState } from "./palette";
import { ParamReader } from "./params";
import type { ParamSpec, ParamValue, ParamValues } from "./schema";
import type { Effect, Layer, Scene } from "./types";

/** One value that can be moved. */
export interface Slot {
  reader: ParamReader;
  key: string;
  spec: ParamSpec;
}

export interface LiveEffect {
  doc: Effect;
  entry: EffectEntry;
  params: ParamReader;
}

export interface LiveLayer {
  id: string;
  doc: Layer;
  entry: LayerEntry;
  params: ParamReader;
  props: ParamReader<typeof LAYER_PARAMS>;
  transform: ParamReader<typeof TRANSFORM_PARAMS>;
  effects: LiveEffect[];
}

export interface Lookup {
  layer(type: string): LayerEntry | null;
  effect(type: string): EffectEntry | null;
}

export class LiveScene {
  readonly layers: LiveLayer[] = [];
  readonly effects: LiveEffect[];
  readonly camera: ParamReader<typeof CAMERA_PARAMS>;
  readonly background: ParamReader<typeof BACKGROUND_PARAMS>;
  readonly scene: ParamReader<typeof SCENE_PARAMS>;
  readonly colors: ParamReader<typeof PALETTE_PARAMS>;
  /** Kept readers and their new values, until `commit`. */
  private readonly edits: [ParamReader, ParamValues][] = [];

  /**
   * `before`: an older version of the scene that runs. Layers and effects that are still the same keep their readers
   * (their instances hold on to them) and get the new values with `commit()`.
   */
  constructor(
    readonly doc: Scene,
    readonly palette: PaletteState,
    lookup: Lookup,
    before: LiveScene | null = null,
  ) {
    for (const layer of doc.layers) {
      const entry = lookup.layer(layer.type);
      if (!entry) continue;
      const old = before?.layer(layer.id);
      const same = old?.entry === entry && (entry.spec.rebuild ?? []).every((key) => alike(old.params.baseValue(key), layer.params[key]));
      this.layers.push({
        id: layer.id,
        doc: layer,
        entry,
        params: same ? this.keep(old.params, layer.params) : new ParamReader(entry.spec.params, layer.params, palette),
        props: new ParamReader(LAYER_PARAMS, { visible: layer.visible, opacity: layer.opacity }, palette),
        transform: new ParamReader(TRANSFORM_PARAMS, { ...layer.transform }, palette),
        effects: this.effectsOf(layer.effects ?? [], palette, lookup, same ? old.effects : []),
      });
    }
    this.effects = this.effectsOf(doc.effects, palette, lookup, before?.effects ?? []);
    this.camera = new ParamReader(CAMERA_PARAMS, doc.camera, palette);
    this.background = new ParamReader(BACKGROUND_PARAMS, { color: doc.background.color }, palette);
    this.scene = new ParamReader(SCENE_PARAMS, { speed: doc.speed }, palette);
    this.colors = new ParamReader(PALETTE_PARAMS, { shift: doc.palette.shift, speed: doc.palette.speed }, palette);
  }

  private keep(reader: ParamReader, values: ParamValues): ParamReader {
    this.edits.push([reader, values]);
    return reader;
  }

  private effectsOf(list: Effect[], palette: PaletteState, lookup: Lookup, before: LiveEffect[]): LiveEffect[] {
    const out: LiveEffect[] = [];
    const free = [...before];
    for (const doc of list) {
      const entry = lookup.effect(doc.type);
      if (!entry) continue;
      const at = free.findIndex((e) => e.entry === entry);
      const old = at < 0 ? null : free.splice(at, 1)[0];
      out.push({ doc, entry, params: old ? this.keep(old.params, doc.params) : new ParamReader(entry.spec.params, doc.params, palette) });
    }
    return out;
  }

  /** The new values of what was kept, once this version takes over. */
  commit(): void {
    for (const [reader, values] of this.edits) for (const key of Object.keys(values)) if (!alike(reader.baseValue(key), values[key])) reader.edit(key, values[key]);
    this.edits.length = 0;
  }

  layer(id: string): LiveLayer | null {
    return this.layers.find((l) => l.id === id) ?? null;
  }

  slot(path: string): Slot | null {
    const parts = path.split(".");
    const found = this.find(parts);
    if (!found) return null;
    const [reader, key] = found;
    const spec = reader.spec(key);
    return spec ? { reader, key, spec } : null;
  }

  private find(p: string[]): [ParamReader, string] | null {
    if (p[0] === "layers") {
      const layer = this.layer(p[1]);
      if (!layer) return null;
      if (p.length === 3) return [layer.props as unknown as ParamReader, p[2]];
      if (p.length === 4 && p[2] === "params") return [layer.params, p[3]];
      if (p.length === 4 && p[2] === "transform") return [layer.transform as unknown as ParamReader, p[3]];
      if (p.length === 5 && p[2] === "effects") return effectAt(layer.effects, layer.doc.effects ?? [], p[3], p[4]);
      return null;
    }
    if (p[0] === "effects") return p.length === 3 ? effectAt(this.effects, this.doc.effects, p[1], p[2]) : null;
    if (p.length !== 2) return null;
    const group = p[0] === "camera" ? this.camera : p[0] === "background" ? this.background : p[0] === "scene" ? this.scene : p[0] === "palette" ? this.colors : null;
    return group ? [group as unknown as ParamReader, p[1]] : null;
  }
}

function alike(a: ParamValue | undefined, b: ParamValue | undefined): boolean {
  return a === b || (typeof a === "object" && JSON.stringify(a) === JSON.stringify(b));
}

/** Effects are counted as in the document, whether or not this version knows all of them. */
function effectAt(live: LiveEffect[], docs: Effect[], index: string, key: string): [ParamReader, string] | null {
  if (!/^\d$/.test(index)) return null;
  const doc = docs[Number(index)];
  const found = live.find((e) => e.doc === doc);
  return found ? [found.params, key] : null;
}

// ---------------------------------------------------------------------------------------------------------------------
// The same paths on a document, without a running scene (checks, floor, editors).

/** The parameter a path leads to and the value it has in the document, or null. */
export function targetIn(scene: Scene, path: string, lookup: Lookup): { spec: ParamSpec; value: unknown; layer: Layer | null } | null {
  const p = path.split(".");
  const pick = (list: readonly ParamSpec[], values: Record<string, unknown> | undefined, key: string, layer: Layer | null) => {
    const spec = list.find((s) => s.key === key);
    return spec ? { spec, value: values && Object.hasOwn(values, key) ? values[key] : spec.default, layer } : null;
  };
  if (p[0] === "layers") {
    const layer = scene.layers.find((l) => l.id === p[1]);
    if (!layer) return null;
    if (p.length === 3) return pick(LAYER_PARAMS, { visible: layer.visible, opacity: layer.opacity }, p[2], layer);
    if (p.length === 4 && p[2] === "params") return pick(lookup.layer(layer.type)?.spec.params ?? [], layer.params, p[3], layer);
    if (p.length === 4 && p[2] === "transform") return pick(TRANSFORM_PARAMS, { ...layer.transform }, p[3], layer);
    if (p.length === 5 && p[2] === "effects" && /^\d$/.test(p[3])) {
      const effect = layer.effects?.[Number(p[3])];
      return effect ? pick(lookup.effect(effect.type)?.spec.params ?? [], effect.params, p[4], layer) : null;
    }
    return null;
  }
  if (p[0] === "effects") {
    const effect = p.length === 3 && /^\d$/.test(p[1]) ? scene.effects[Number(p[1])] : undefined;
    return effect ? pick(lookup.effect(effect.type)?.spec.params ?? [], effect.params, p[2], null) : null;
  }
  if (p.length !== 2) return null;
  if (p[0] === "camera") return pick(CAMERA_PARAMS, scene.camera, p[1], null);
  if (p[0] === "background") return pick(BACKGROUND_PARAMS, scene.background, p[1], null);
  if (p[0] === "scene") return pick(SCENE_PARAMS, { speed: scene.speed }, p[1], null);
  if (p[0] === "palette") return pick(PALETTE_PARAMS, { shift: scene.palette.shift, speed: scene.palette.speed }, p[1], null);
  return null;
}

/** A copy of the scene with one value set (already checked). Unknown paths return the scene as it is. */
export function withValue(scene: Scene, path: string, value: unknown): Scene {
  const p = path.split(".");
  const next = structuredClone(scene);
  if (p[0] === "layers") {
    const layer = next.layers.find((l) => l.id === p[1]);
    if (!layer) return scene;
    if (p.length === 3 && (p[2] === "opacity" || p[2] === "visible")) Object.assign(layer, { [p[2]]: value });
    else if (p.length === 4 && p[2] === "params") layer.params[p[3]] = value as never;
    else if (p.length === 4 && p[2] === "transform") Object.assign(layer.transform, { [p[3]]: value });
    else if (p.length === 5 && p[2] === "effects" && layer.effects?.[Number(p[3])]) layer.effects[Number(p[3])].params[p[4]] = value as never;
    else return scene;
  } else if (p[0] === "effects" && p.length === 3 && next.effects[Number(p[1])]) next.effects[Number(p[1])].params[p[2]] = value as never;
  else if (p.length === 2 && p[0] === "camera") next.camera = { ...next.camera, [p[1]]: value as never };
  else if (path === "background.color") next.background.color = value as string;
  else if (path === "scene.speed") next.speed = value as number;
  else if (path === "palette.shift" || path === "palette.speed") next.palette = { ...next.palette, [p[1]]: value as number };
  else return scene;
  return next;
}
