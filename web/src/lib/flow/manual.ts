/** Sonara Flow (Phase 29): manual runs (the "Run" action and the context menus' "Run workflow"). */
import type { FlowGraph, FlowManualEntity } from "./types";

const ENTITIES: FlowManualEntity[] = ["track", "album", "artist", "playlist"];

/**
 * What a graph's manual trigger needs: an item kind, "none" when it runs without one, or null when the graph has no
 * (enabled) manual trigger at all.
 */
export function manualTriggerEntity(graph: FlowGraph | null | undefined): FlowManualEntity | "none" | null {
  const node = graph?.nodes.find((n) => n.type === "trigger.manual" && !n.disabled);
  if (!node) return null;
  const entity = node.config?.entity;
  return typeof entity === "string" && (ENTITIES as string[]).includes(entity) ? (entity as FlowManualEntity) : "none";
}

export const ENTITY_LABELS: Record<FlowManualEntity, { one: string; article: string }> = {
  track: { one: "track", article: "a track" },
  album: { one: "album", article: "an album" },
  artist: { one: "artist", article: "an artist" },
  playlist: { one: "playlist", article: "a playlist" },
};
