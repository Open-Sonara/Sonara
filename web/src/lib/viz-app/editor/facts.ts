/**
 * Sonara Visualizer (Phase 44), editor: what the editor says about a preset while it changes: how much it flashes and moves
 * at least (the engine's floor, with the reasons), and how heavy it is to draw. Editor pages only (catalog).
 * Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { accessibilityFloor, QUICK_MS, type Floor } from "@/lib/visualizer/scene/floor";
import { targetIn, type Lookup } from "@/lib/visualizer/scene/live";
import { nodeByType } from "@/lib/visualizer/scene/nodes";
import { sourceById } from "@/lib/visualizer/scene/sources";
import { FLASHING, MOTIONS, type Flashing, type Motion, type PresetDocument, type Scene } from "@/lib/visualizer/scene/types";
import { layerName, effectName, targetLabel } from "./targets";

export const FLASHING_WORDS: Record<Flashing, string> = { none: "No flashing", mild: "Mild flashing", strong: "Strong flashing" };
export const MOTION_WORDS: Record<Motion, string> = { still: "Still", low: "Little motion", medium: "Some motion", high: "Lots of motion" };

export interface FloorFacts {
  floor: Floor;
  /** What the document says now. */
  said: Floor;
  /** It says less than it does: saving raises it to `floor`. */
  raised: { flashing: boolean; motion: boolean };
  /** Sentences: what makes it flash or move as much as the floor says. */
  flashing: string[];
  motion: string[];
}

/** The least this preset must say, why, and whether what it says is enough. */
export function floorFacts(doc: PresetDocument, lookup: Lookup = CATALOG): FloorFacts {
  const scene = doc.scene;
  let floor = accessibilityFloor(scene, lookup);
  if (doc.fallback) {
    const other = accessibilityFloor(doc.fallback, lookup);
    floor = {
      flashing: FLASHING[Math.max(FLASHING.indexOf(floor.flashing), FLASHING.indexOf(other.flashing))],
      motion: MOTIONS[Math.max(MOTIONS.indexOf(floor.motion), MOTIONS.indexOf(other.motion))],
    };
  }
  const said = { flashing: doc.accessibility.flashing, motion: doc.accessibility.motion };
  return {
    floor,
    said,
    raised: { flashing: FLASHING.indexOf(said.flashing) < FLASHING.indexOf(floor.flashing), motion: MOTIONS.indexOf(said.motion) < MOTIONS.indexOf(floor.motion) },
    flashing: floor.flashing === "none" ? [] : flashReasons(scene, floor.flashing, lookup),
    motion: floor.motion === "still" ? [] : motionReasons(scene, floor.motion, lookup),
  };
}

function flashReasons(scene: Scene, level: Flashing, lookup: Lookup): string[] {
  const out: string[] = [];
  const quick: string[] = [];
  for (const layer of scene.layers) {
    if (!layer.visible) continue;
    if (lookup.layer(layer.type)?.spec.flashing === level) out.push(`${layerName(layer, lookup)} flashes this much by itself.`);
    for (const e of layer.effects ?? []) if (e.enabled && lookup.effect(e.type)?.spec.flashing === level) out.push(`The effect ${effectName(e, lookup)} on ${layerName(layer, lookup)} flashes this much.`);
  }
  for (const e of scene.effects) if (e.enabled && lookup.effect(e.type)?.spec.flashing === level) out.push(`The effect ${effectName(e, lookup)} flashes this much.`);
  for (const m of scene.mappings) {
    if (!m.enabled || !targetIn(scene, m.target, lookup)?.spec.flash) continue;
    const source = sourceById(m.source);
    if (source?.kind === "event" || m.attack < QUICK_MS) quick.push(`${source?.label ?? m.source} → ${targetLabel(scene, m.target, lookup)}`);
  }
  for (const node of scene.graph?.nodes ?? []) {
    if (nodeByType(node.type)?.group !== "output" || !node.params.target) continue;
    const target = String(node.params.target);
    if (!targetIn(scene, target, lookup)?.spec.flash) continue;
    const edge = scene.graph?.edges.find((e) => e.to.split(".")[0] === node.id);
    const before = edge && scene.graph?.nodes.find((n) => n.id === edge.from.split(".")[0]);
    if (edge && !(before?.type === "smooth" && Number(before.params.attack) >= QUICK_MS)) quick.push(`Nodes → ${targetLabel(scene, target, lookup)}`);
  }
  if (quick.length) out.push(`Quick changes of brightness with the music: ${quick.join(", ")}. A slower rise (attack of ${QUICK_MS} ms or more) or a smaller range makes it calmer.`);
  return out;
}

function motionReasons(scene: Scene, level: Motion, lookup: Lookup): string[] {
  const out: string[] = [];
  for (const layer of scene.layers) if (layer.visible && lookup.layer(layer.type)?.spec.motion === level) out.push(`${layerName(layer, lookup)} moves this much by itself.`);
  for (const e of scene.effects) if (e.enabled && lookup.effect(e.type)?.spec.motion === level) out.push(`The effect ${effectName(e, lookup)} moves this much.`);
  if (scene.speed > 1.5) out.push("The speed is above 1.5×.");
  const shaken = scene.mappings.some((m) => m.enabled && m.target === "camera.shake") || scene.graph?.nodes.some((n) => n.params.target === "camera.shake");
  if (shaken) out.push("The music shakes the camera.");
  return out;
}

export interface Load {
  /** 100 is what "Balanced" is made for at 1080p on a mid-range computer. */
  cost: number;
  /** The heaviest parts, most first. */
  heaviest: { name: string; cost: number }[];
}

/** How heavy a scene is to draw, from what the catalog says about its layers and effects. An estimate: the preview measures. */
export function loadOf(scene: Scene, lookup: Lookup = CATALOG): Load {
  const parts: { name: string; cost: number }[] = [];
  for (const layer of scene.layers) {
    if (!layer.visible) continue;
    const spec = lookup.layer(layer.type)?.spec;
    if (spec) parts.push({ name: layerName(layer, lookup), cost: spec.cost });
    for (const e of layer.effects ?? []) if (e.enabled) parts.push({ name: effectName(e, lookup), cost: lookup.effect(e.type)?.spec.cost ?? 0 });
  }
  for (const e of scene.effects) if (e.enabled) parts.push({ name: effectName(e, lookup), cost: lookup.effect(e.type)?.spec.cost ?? 0 });
  return { cost: Math.round(parts.reduce((sum, p) => sum + p.cost, 0)), heaviest: parts.sort((a, b) => b.cost - a.cost).slice(0, 3) };
}

/** A word for a load. */
export function loadWord(cost: number): string {
  return cost <= 40 ? "Light" : cost <= 100 ? "Medium" : cost <= 180 ? "Heavy" : "Very heavy";
}
