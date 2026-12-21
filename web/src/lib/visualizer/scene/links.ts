/**
 * Ready-made connections ("Bass → size"): a layer's spec lists them, an editor shows each as one switch. Turned on,
 * a switch writes ordinary connections into the scene, so nothing about them is special afterwards; turned off, it
 * takes away the connections it wrote (same source, same target).
 */
import type { LayerLink, LinkMapping } from "./definitions";
import type { Lookup } from "./live";
import type { Mapping, Scene } from "./types";

const targetOf = (layerId: string, m: LinkMapping) => `layers.${layerId}.params.${m.param}`;
const isPart = (layerId: string, m: LinkMapping, mapping: Mapping) => mapping.source === m.source && mapping.target === targetOf(layerId, m);

/** The switches a layer type offers. */
export function linksOf(type: string, lookup: Lookup): readonly LayerLink[] {
  return lookup.layer(type)?.spec.links ?? [];
}

/** The connections one switch stands for, on one layer (without ids). */
export function linkMappings(layerId: string, link: LayerLink): Omit<Mapping, "id">[] {
  return link.mappings.map((m) => ({
    enabled: true,
    source: m.source,
    target: targetOf(layerId, m),
    mode: m.mode ?? "set",
    min: m.min,
    max: m.max,
    sensitivity: 1,
    threshold: m.threshold ?? 0,
    invert: false,
    curve: m.curve ?? "linear",
    attack: m.attack ?? 80,
    release: m.release ?? 300,
  }));
}

/** Whether every connection of the switch is in the scene and on. */
export function linkOn(scene: Scene, layerId: string, link: LayerLink): boolean {
  return link.mappings.every((m) => scene.mappings.some((mapping) => mapping.enabled && isPart(layerId, m, mapping)));
}

/** The scene with the switch on (its connections replace others of the same source and target) or off. */
export function withLink(scene: Scene, layerId: string, link: LayerLink, on: boolean): Scene {
  const kept = scene.mappings.filter((mapping) => !link.mappings.some((m) => isPart(layerId, m, mapping)));
  if (!on) return { ...scene, mappings: kept };
  const taken = new Set(kept.map((m) => m.id));
  let n = 0;
  const fresh = () => {
    let id: string;
    do id = `m${(n += 1)}`;
    while (taken.has(id));
    taken.add(id);
    return id;
  };
  return { ...scene, mappings: [...kept, ...linkMappings(layerId, link).map((m) => ({ id: fresh(), ...m }))] };
}
