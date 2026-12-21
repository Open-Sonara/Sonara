/**
 * The least a preset has to say about itself: how much it may flash and move, worked out from what is in it. The server
 * computes the same (services/visualizer), and both are tested against server/tests/data/visualizer_floor.json: change
 * the rule there, here and there together.
 *
 * Flashing: the highest value of the visible layers and switched-on effects; and every quick connection from the music
 * to something that changes the brightness adds how much of the picture's brightness it can move:
 *     share × flash × opacity     (share = the part of the parameter's range it moves through, 0–1)
 * 0.25 together makes it "mild", 0.6 "strong". Quick = a beat or onset, or an attack under 80 ms.
 * Motion: the highest of the visible layers and switched-on effects, one step more above 1.5 × speed or when the
 * camera's shake is connected.
 */
import { type Lookup, targetIn } from "./live";
import { nodeByType } from "./nodes";
import { portOf } from "./graph";
import type { NumberParam } from "./schema";
import { sourceById } from "./sources";
import { FLASHING, MOTIONS, type Effect, type Flashing, type Mapping, type Motion, type Scene } from "./types";

export const QUICK_MS = 80;
export const MILD_FROM = 0.25;
export const STRONG_FROM = 0.6;

export interface Floor {
  flashing: Flashing;
  motion: Motion;
}

/** How much one connection can change the whole picture's brightness, 0–1. */
function swing(scene: Scene, target: string, range: Pick<Mapping, "mode" | "min" | "max">, lookup: Lookup): number {
  const found = targetIn(scene, target, lookup);
  const flash = found?.spec.flash;
  if (!found || !flash) return 0;
  const { spec, layer, value } = found;
  if (layer && !layer.visible && target !== `layers.${layer.id}.visible`) return 0;
  let share = 1;
  if (spec.type === "number" || spec.type === "integer") {
    const { min, max } = spec as NumberParam;
    const moved = Math.abs(range.max - range.min) * (range.mode === "multiply" ? Math.abs(Number(value)) : 1);
    share = max > min ? Math.min(1, moved / (max - min)) : 0;
  }
  if (!layer) return share * flash;
  const own = target.split(".");
  // Opacity, visibility and size are the same list for every layer: a small layer changes less with them.
  const weight = own.length === 3 || own[2] === "transform" ? (lookup.layer(layer.type)?.spec.coverage ?? 1) : 1;
  return share * flash * weight * (own[2] === "opacity" ? 1 : layer.opacity);
}

export function accessibilityFloor(scene: Scene, lookup: Lookup): Floor {
  let flashing = 0;
  let motion = 0;
  const count = (spec: { flashing: Flashing; motion: Motion } | undefined) => {
    if (!spec) return;
    flashing = Math.max(flashing, FLASHING.indexOf(spec.flashing));
    motion = Math.max(motion, MOTIONS.indexOf(spec.motion));
  };
  const effects = (list: readonly Effect[] | undefined) => list?.forEach((e) => e.enabled && count(lookup.effect(e.type)?.spec));
  for (const layer of scene.layers) {
    if (!layer.visible) continue;
    count(lookup.layer(layer.type)?.spec);
    effects(layer.effects);
  }
  effects(scene.effects);

  let sum = 0;
  let shaken = false;
  for (const mapping of scene.mappings) {
    if (!mapping.enabled) continue;
    if (mapping.target === "camera.shake") shaken = true;
    if (sourceById(mapping.source)?.kind === "event" || mapping.attack < QUICK_MS) sum += swing(scene, mapping.target, mapping, lookup);
  }
  for (const node of scene.graph?.nodes ?? []) {
    if (nodeByType(node.type)?.group !== "output") continue;
    const edge = scene.graph?.edges.find((e) => portOf(e.to)[0] === node.id);
    if (!edge) continue;
    const target = node.params.target as string;
    if (target === "camera.shake") shaken = true;
    const before = scene.graph?.nodes.find((n) => n.id === portOf(edge.from)[0]);
    const calm = before?.type === "smooth" && Number(before.params.attack) >= QUICK_MS;
    if (!calm) sum += swing(scene, target, node.type === "output_color" ? { mode: "set", min: 0, max: 1 } : (node.params as unknown as Mapping), lookup);
  }
  // Rounded so that both languages agree at the edge.
  sum = Math.round(sum * 1e4) / 1e4;
  if (sum >= STRONG_FROM) flashing = 2;
  else if (sum >= MILD_FROM) flashing = Math.max(flashing, 1);
  if (scene.speed > 1.5 || shaken) motion += 1;
  return { flashing: FLASHING[Math.min(2, flashing)], motion: MOTIONS[Math.min(3, motion)] };
}

/** The stricter of two. */
export function atLeast(a: Floor, b: Floor): Floor {
  return {
    flashing: FLASHING[Math.max(FLASHING.indexOf(a.flashing), FLASHING.indexOf(b.flashing))],
    motion: MOTIONS[Math.max(MOTIONS.indexOf(a.motion), MOTIONS.indexOf(b.motion))],
  };
}
