/**
 * Sonara Visualizer (Phase 44), editor: ready-made connections to the music for the layers a preset has, so somebody can make
 * a picture react without knowing what a source or a curve is. Built from the catalog (transform, opacity, the layer's first
 * parameter that moves), never from names of layers, so every layer gets them.
 * Editor pages only (catalog). Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { targetIn, type Lookup } from "@/lib/visualizer/scene/live";
import { connect } from "@/lib/visualizer/scene/ranges";
import { round } from "@/lib/visualizer/scene/schema";
import type { Mapping, Scene } from "@/lib/visualizer/scene/types";
import { mappingId } from "./edit";
import { layerName, shownWith } from "./targets";

export interface ReadyMade {
  /** Stable for a list: "<kind>:<target>". */
  key: string;
  /** A sentence: "The bass makes Bars bigger". */
  label: string;
  mapping: Mapping;
}

function make(scene: Scene, source: string, target: string, lookup: Lookup, shape: (now: number) => Partial<Mapping>): Mapping | null {
  const base = connect(scene, source, target, lookup);
  if (!base) return null;
  const found = targetIn(scene, target, lookup);
  const now = typeof found?.value === "number" ? found.value : 0;
  return { ...base, ...shape(now) };
}

/** Suggestions for this scene that aren't there yet, at most `most`. */
export function readyMade(scene: Scene, lookup: Lookup = CATALOG, most = 8): ReadyMade[] {
  if (scene.mappings.length >= LIMITS.mappings) return [];
  const have = new Set(scene.mappings.map((m) => `${m.source}>${m.target}`));
  const out: ReadyMade[] = [];
  const offer = (key: string, label: string, mapping: Mapping | null) => {
    if (!mapping || have.has(`${mapping.source}>${mapping.target}`) || out.some((o) => o.key === key)) return;
    out.push({ key, label, mapping });
  };
  for (const layer of [...scene.layers].reverse()) {
    if (!layer.visible) continue;
    const spec = lookup.layer(layer.type)?.spec;
    if (!spec) continue;
    const name = layerName(layer, lookup);
    const at = `layers.${layer.id}`;
    offer(`grow:${at}`, `The bass makes ${name} bigger`, make(scene, "bass", `${at}.transform.scale`, lookup, () => ({ mode: "multiply", min: 1, max: 1.18, attack: 90, release: 450 })));
    offer(`light:${at}`, `Loud parts make ${name} brighter, quiet parts fainter`, make(scene, "energy", `${at}.opacity`, lookup, (now) => ({ min: round(now * 0.55), max: now, attack: 250, release: 900 })));
    const main = spec.params.find((p) => p.type === "number" && p.animatable && !p.advanced && shownWith(p, spec.params, layer.params) && !targetIn(scene, `${at}.params.${p.key}`, lookup)?.spec.show_if);
    if (main) offer(`main:${at}`, `The bass moves ${name}: ${main.label}`, make(scene, "bass", `${at}.params.${main.key}`, lookup, () => ({ release: 500 })));
    offer(`beat:${at}`, `${name} grows a little on each beat`, make(scene, "beat", `${at}.transform.scale`, lookup, () => ({ mode: "multiply", min: 1, max: 1.06, attack: 30, release: 350 })));
    if (out.length >= most) break;
  }
  offer("turn:palette", "Bright sounds turn the colors a little", make(scene, "treble", "palette.shift", lookup, () => ({ min: 0, max: 0.2, attack: 600, release: 2500 })));
  offer("speed:scene", "Loud parts make everything move faster", make(scene, "loudness", "scene.speed", lookup, (now) => ({ min: now, max: round(Math.min(1.5, now * 1.4)), attack: 1500, release: 4000 })));
  // Ids that don't clash with the scene's or each other's.
  const taken = scene.mappings.map((m) => m.id);
  return out.slice(0, most).map((r) => {
    const id = mappingId(taken);
    taken.push(id);
    return { ...r, mapping: { ...r.mapping, id } };
  });
}
