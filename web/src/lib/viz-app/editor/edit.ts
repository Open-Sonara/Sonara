/**
 * Sonara Visualizer (Phase 44), editor: changes to a preset document. Each function returns a new document and never changes
 * the one it got (the engine keeps documents it checked by identity). Values go through the parameter's own check, so
 * nothing the editor writes is out of range; what refers to a layer or an effect follows it when it moves and goes with it.
 * Editor pages only (catalog). Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { LIMITS, ID } from "@/lib/visualizer/scene/limits";
import { targetIn, withValue, type Lookup } from "@/lib/visualizer/scene/live";
import { nodeByType } from "@/lib/visualizer/scene/nodes";
import { cleanValue, defaultsOf, type ParamValue } from "@/lib/visualizer/scene/schema";
import type { Control, Effect, Graph, Layer, Mapping, PaletteSpec, PresetDocument, PresetMeta, Scene, TransitionSpec } from "@/lib/visualizer/scene/types";

export type Doc = PresetDocument;

/** Where an effect list is: the whole picture's, or one layer's. */
export type EffectPlace = { layer: string } | "scene";

const clone = <T>(value: T): T => structuredClone(value);

// --- values -----------------------------------------------------------------------------------------------------------

/** One value by path, checked against its parameter; the replacement scene gets it too where it has the same path. */
export function setValue(doc: Doc, path: string, value: unknown, lookup: Lookup = CATALOG): Doc {
  const found = targetIn(doc.scene, path, lookup);
  if (!found) return doc;
  const clean = cleanValue(found.spec, value);
  const scene = withValue(doc.scene, path, clean);
  let fallback = doc.fallback;
  if (fallback && targetIn(fallback, path, lookup)) fallback = withValue(fallback, path, clean);
  return { ...doc, scene, ...(fallback ? { fallback } : {}) };
}

/** Several values at once (a control moves all its targets). */
export function setValues(doc: Doc, writes: readonly { path: string; value: ParamValue }[], lookup: Lookup = CATALOG): Doc {
  return writes.reduce((d, w) => setValue(d, w.path, w.value, lookup), doc);
}

export function setMeta(doc: Doc, changes: Partial<PresetMeta>): Doc {
  return { ...doc, meta: { ...doc.meta, ...changes } };
}

export function setAccessibility(doc: Doc, changes: Partial<Doc["accessibility"]>): Doc {
  return { ...doc, accessibility: { ...doc.accessibility, ...changes } };
}

/** The palette of the preset; the replacement scene's follows. */
export function setPalette(doc: Doc, changes: Partial<PaletteSpec>): Doc {
  const scene = { ...doc.scene, palette: { ...doc.scene.palette, ...changes } };
  return doc.fallback ? { ...doc, scene, fallback: { ...doc.fallback, palette: { ...doc.fallback.palette, ...changes } } } : { ...doc, scene };
}

export function setTransition(doc: Doc, transition: TransitionSpec | null): Doc {
  const scene: Scene = { ...doc.scene };
  if (transition) scene.transition = { ...transition };
  else delete scene.transition;
  return { ...doc, scene };
}

// --- what refers to paths ---------------------------------------------------------------------------------------------

/**
 * Every path in mappings, controls and the graph, changed by `move` (null: what it pointed at is gone, so it goes too). Masks
 * that take another layer follow `layers` (old id → new id or null).
 */
export function retarget(doc: Doc, move: (path: string) => string | null): Doc {
  const scene = clone(doc.scene);
  scene.mappings = scene.mappings.flatMap((m) => {
    const target = move(m.target);
    return target ? [{ ...m, target }] : [];
  });
  if (scene.graph) scene.graph = retargetGraph(scene.graph, move);
  const controls = doc.controls.flatMap((c) => {
    const targets = c.targets.flatMap((t) => {
      const path = move(t.path);
      return path ? [{ ...t, path }] : [];
    });
    return targets.length ? [{ ...c, targets }] : [];
  });
  return { ...doc, scene, controls };
}

function retargetGraph(graph: Graph, move: (path: string) => string | null): Graph {
  const gone = new Set<string>();
  const nodes = graph.nodes.flatMap((n) => {
    if (nodeByType(n.type)?.group !== "output" || !n.params.target) return [n];
    const target = move(n.params.target as string);
    if (target) return [{ ...n, params: { ...n.params, target } }];
    gone.add(n.id);
    return [];
  });
  const edges = graph.edges.filter((e) => !gone.has(e.to.split(".")[0]) && !gone.has(e.from.split(".")[0]));
  return { nodes, edges };
}

/** Paths of one effect list after its effects were reordered: `order[i]` is where effect i went (null: removed). */
function effectMove(place: EffectPlace, order: readonly (number | null)[]) {
  const prefix = place === "scene" ? "effects." : `layers.${place.layer}.effects.`;
  return (path: string): string | null => {
    if (!path.startsWith(prefix)) return path;
    const rest = path.slice(prefix.length);
    const dot = rest.indexOf(".");
    const at = Number(rest.slice(0, dot));
    const to = order[at];
    return to === null || to === undefined ? null : `${prefix}${to}${rest.slice(dot)}`;
  };
}

// --- layers -----------------------------------------------------------------------------------------------------------

/** An id for a new layer, node or control that isn't taken: "spectrum", "spectrum_2" … */
export function freeId(base: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  const stem = (base.toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^[^a-z]+/, "") || "layer").slice(0, 30);
  if (!used.has(stem) && ID.test(stem)) return stem;
  for (let n = 2; ; n += 1) if (!used.has(`${stem}_${n}`)) return `${stem}_${n}`;
}

/** "m1", "m2" …: the first mapping id that is free (the engine's `connect` names them so too). */
export function mappingId(taken: Iterable<string>): string {
  const used = new Set(taken);
  for (let n = 1; ; n += 1) if (!used.has(`m${n}`)) return `m${n}`;
}

export function layerOf(doc: Doc, id: string): Layer | null {
  return doc.scene.layers.find((l) => l.id === id) ?? null;
}

export function canAddLayer(doc: Doc): boolean {
  return doc.scene.layers.length < LIMITS.layers;
}

/** A layer of a kind with its own defaults, on top of the others. Null when the kind is unknown or the preset is full. */
export function addLayer(doc: Doc, type: string, lookup: Lookup = CATALOG): { doc: Doc; id: string } | null {
  const spec = lookup.layer(type)?.spec;
  if (!spec || !canAddLayer(doc)) return null;
  const id = freeId(type, doc.scene.layers.map((l) => l.id));
  const layer: Layer = {
    id,
    type,
    visible: true,
    opacity: 1,
    blend: "normal",
    transform: { x: 0, y: 0, scale: 1, stretch: 1, rotation: 0 },
    params: defaultsOf(spec.params),
  };
  return { doc: { ...doc, scene: { ...doc.scene, layers: [...doc.scene.layers, layer] } }, id };
}

/** A copy right above it, with a copy of what moves it (as far as the preset has room). */
export function duplicateLayer(doc: Doc, id: string): { doc: Doc; id: string } | null {
  const at = doc.scene.layers.findIndex((l) => l.id === id);
  if (at < 0 || !canAddLayer(doc)) return null;
  const source = doc.scene.layers[at];
  const copyId = freeId(source.id, doc.scene.layers.map((l) => l.id));
  const copy: Layer = { ...clone(source), id: copyId, ...(source.name ? { name: `${source.name} (copy)`.slice(0, LIMITS.label) } : {}) };
  const layers = [...doc.scene.layers];
  layers.splice(at + 1, 0, copy);
  const taken = new Set(doc.scene.mappings.map((m) => m.id));
  const prefix = `layers.${id}.`;
  const extra: Mapping[] = [];
  for (const m of doc.scene.mappings) {
    if (!m.target.startsWith(prefix) || doc.scene.mappings.length + extra.length >= LIMITS.mappings) continue;
    const mid = mappingId(taken);
    taken.add(mid);
    extra.push({ ...clone(m), id: mid, target: `layers.${copyId}.${m.target.slice(prefix.length)}` });
  }
  return { doc: { ...doc, scene: { ...doc.scene, layers, mappings: [...doc.scene.mappings, ...extra] } }, id: copyId };
}

export function updateLayer(doc: Doc, id: string, changes: Partial<Pick<Layer, "name" | "visible" | "opacity" | "blend">> & { mask?: Layer["mask"] | null }): Doc {
  const layers = doc.scene.layers.map((l) => {
    if (l.id !== id) return l;
    const next: Layer = { ...l, ...changes } as Layer;
    if (changes.name !== undefined && !changes.name.trim()) delete next.name;
    if (changes.mask === null) delete next.mask;
    return next;
  });
  return { ...doc, scene: { ...doc.scene, layers } };
}

/** Out of the preset, with everything that only made sense with it. */
export function removeLayer(doc: Doc, id: string): Doc {
  const prefix = `layers.${id}.`;
  const out = retarget(doc, (path) => (path.startsWith(prefix) ? null : path));
  const layers = out.scene.layers
    .filter((l) => l.id !== id)
    .map((l) => {
      if (l.mask?.type !== "layer" || l.mask.layer !== id) return l;
      const rest = { ...l };
      delete rest.mask;
      return rest;
    });
  return { ...out, scene: { ...out.scene, layers } };
}

/** To place `to` of the list from the bottom (0) up. */
export function moveLayer(doc: Doc, id: string, to: number): Doc {
  const layers = [...doc.scene.layers];
  const from = layers.findIndex((l) => l.id === id);
  const place = Math.max(0, Math.min(layers.length - 1, to));
  if (from < 0 || from === place) return doc;
  const [layer] = layers.splice(from, 1);
  layers.splice(place, 0, layer);
  return { ...doc, scene: { ...doc.scene, layers } };
}

/** Every parameter of a layer back to its kind's default; what moves it stays. */
export function resetLayer(doc: Doc, id: string, lookup: Lookup = CATALOG): Doc {
  const layer = layerOf(doc, id);
  const spec = layer && lookup.layer(layer.type)?.spec;
  if (!layer || !spec) return doc;
  const layers = doc.scene.layers.map((l) => (l.id === id ? { ...l, params: defaultsOf(spec.params) } : l));
  return { ...doc, scene: { ...doc.scene, layers } };
}

// --- effects ----------------------------------------------------------------------------------------------------------

export function effectsAt(doc: Doc, place: EffectPlace): Effect[] {
  return place === "scene" ? doc.scene.effects : (layerOf(doc, place.layer)?.effects ?? []);
}

export function effectLimit(place: EffectPlace): number {
  return place === "scene" ? LIMITS.effects : LIMITS.layer_effects;
}

function withEffects(doc: Doc, place: EffectPlace, effects: Effect[]): Doc {
  if (place === "scene") return { ...doc, scene: { ...doc.scene, effects } };
  const layers = doc.scene.layers.map((l) => {
    if (l.id !== place.layer) return l;
    if (effects.length) return { ...l, effects };
    const rest = { ...l };
    delete rest.effects;
    return rest;
  });
  return { ...doc, scene: { ...doc.scene, layers } };
}

export function addEffect(doc: Doc, place: EffectPlace, type: string, lookup: Lookup = CATALOG): Doc | null {
  const spec = lookup.effect(type)?.spec;
  const list = effectsAt(doc, place);
  if (!spec || list.length >= effectLimit(place)) return null;
  return withEffects(doc, place, [...list, { type, enabled: true, params: defaultsOf(spec.params) }]);
}

export function setEffectEnabled(doc: Doc, place: EffectPlace, index: number, enabled: boolean): Doc {
  return withEffects(doc, place, effectsAt(doc, place).map((e, i) => (i === index ? { ...e, enabled } : e)));
}

export function removeEffect(doc: Doc, place: EffectPlace, index: number): Doc {
  const list = effectsAt(doc, place);
  if (!list[index]) return doc;
  const order = list.map((_, i) => (i === index ? null : i < index ? i : i - 1));
  return withEffects(retarget(doc, effectMove(place, order)), place, list.filter((_, i) => i !== index));
}

export function moveEffect(doc: Doc, place: EffectPlace, from: number, to: number): Doc {
  const list = [...effectsAt(doc, place)];
  if (!list[from] || to < 0 || to >= list.length || from === to) return doc;
  const indices = list.map((_, i) => i);
  indices.splice(to, 0, indices.splice(from, 1)[0]);
  // indices[new] = old → order[old] = new
  const order = list.map((_, old) => indices.indexOf(old));
  return withEffects(retarget(doc, effectMove(place, order)), place, indices.map((i) => list[i]));
}

// --- mappings and controls --------------------------------------------------------------------------------------------

export function mappingsOf(doc: Doc, target: string): Mapping[] {
  return doc.scene.mappings.filter((m) => m.target === target);
}

export function putMapping(doc: Doc, mapping: Mapping): Doc {
  const there = doc.scene.mappings.some((m) => m.id === mapping.id);
  if (!there && doc.scene.mappings.length >= LIMITS.mappings) return doc;
  const mappings = there ? doc.scene.mappings.map((m) => (m.id === mapping.id ? mapping : m)) : [...doc.scene.mappings, mapping];
  return { ...doc, scene: { ...doc.scene, mappings } };
}

export function removeMapping(doc: Doc, id: string): Doc {
  return { ...doc, scene: { ...doc.scene, mappings: doc.scene.mappings.filter((m) => m.id !== id) } };
}

export function putControl(doc: Doc, control: Control): Doc {
  const there = doc.controls.some((c) => c.id === control.id);
  if (!there && doc.controls.length >= LIMITS.controls) return doc;
  return { ...doc, controls: there ? doc.controls.map((c) => (c.id === control.id ? control : c)) : [...doc.controls, control] };
}

export function removeControl(doc: Doc, id: string): Doc {
  return { ...doc, controls: doc.controls.filter((c) => c.id !== id) };
}

export function moveControl(doc: Doc, id: string, to: number): Doc {
  const controls = [...doc.controls];
  const from = controls.findIndex((c) => c.id === id);
  if (from < 0 || to < 0 || to >= controls.length || from === to) return doc;
  controls.splice(to, 0, controls.splice(from, 1)[0]);
  return { ...doc, controls };
}

// --- graph ------------------------------------------------------------------------------------------------------------

export function setGraph(doc: Doc, graph: Graph | null): Doc {
  const scene: Scene = { ...doc.scene };
  if (graph && graph.nodes.length) scene.graph = graph;
  else delete scene.graph;
  return { ...doc, scene };
}
