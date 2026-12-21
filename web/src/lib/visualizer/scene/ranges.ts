/** Frequency ranges a layer works with, and connecting one of them to something: what editors offer next to a layer. */
import { LIMITS } from "./limits";
import { targetIn, type Lookup } from "./live";
import { round, type BandRange, type ParamList, type ParamValues } from "./schema";
import { sourceById } from "./sources";
import type { Layer, Mapping, Scene } from "./types";

export interface LayerRange {
  /** The parameter it comes from; null for the usual ranges below. */
  key: string | null;
  label: string;
  band: BandRange;
}

/** For layers that have no ranges of their own. */
export const USUAL_RANGES: readonly LayerRange[] = [
  { key: null, label: "Deepest bass", band: { from: 20, to: 60 } },
  { key: null, label: "Kick and bass", band: { from: 60, to: 150 } },
  { key: null, label: "Low middle", band: { from: 150, to: 500 } },
  { key: null, label: "Voices", band: { from: 500, to: 2000 } },
  { key: null, label: "Snare and consonants", band: { from: 2000, to: 6000 } },
  { key: null, label: "Cymbals", band: { from: 6000, to: 16_000 } },
];

const shown = (list: ParamList, values: ParamValues, rule: { key: string; values: (string | boolean)[] } | undefined): boolean =>
  !rule || rule.values.includes((values[rule.key] ?? list.find((s) => s.key === rule.key)?.default) as string | boolean);

/** The ranges a layer shows right now (a spectrum's whole range, and its colored ones when they are on), or the usual ones. */
export function rangesOf(layer: Pick<Layer, "type" | "params">, lookup: Lookup): readonly LayerRange[] {
  const list = lookup.layer(layer.type)?.spec.params ?? [];
  const own: LayerRange[] = [];
  for (const spec of list) {
    if (spec.type !== "band" || !shown(list, layer.params, spec.show_if)) continue;
    own.push({ key: spec.key, label: spec.label, band: { ...((layer.params[spec.key] as BandRange | undefined) ?? spec.default) } });
  }
  return own.length > 1 ? own : [...own, ...USUAL_RANGES];
}

/**
 * A connection from a source, or from one frequency range, to a number: from where the number is now, halfway towards
 * its far end. Null when the target can't be moved or the preset is full. What could flash is followed softly.
 */
export function connect(scene: Scene, source: string | BandRange, target: string, lookup: Lookup): Mapping | null {
  const found = targetIn(scene, target, lookup);
  const spec = found?.spec;
  if (!spec || (spec.type !== "number" && spec.type !== "integer") || spec.animatable === false || scene.mappings.length >= LIMITS.mappings) return null;
  if (typeof source === "string" && !sourceById(source)) return null;
  const now = typeof found.value === "number" ? found.value : spec.default;
  const end = spec.max - now >= now - spec.min ? spec.max : spec.min;
  const taken = new Set(scene.mappings.map((m) => m.id));
  let n = scene.mappings.length + 1;
  while (taken.has(`m${n}`)) n += 1;
  return {
    id: `m${n}`,
    enabled: true,
    ...(typeof source === "string" ? { source } : { source: "band", band: { from: source.from, to: source.to } }),
    target,
    mode: "set",
    min: now,
    max: round(now + (end - now) / 2),
    sensitivity: 1,
    threshold: 0,
    invert: false,
    curve: "linear",
    attack: spec.flash ? 100 : 30,
    release: 300,
  };
}
