/**
 * Sonara Insights (Phase 43): names of things chosen or seen in this session, by id. Filters hold ids; the answer of a
 * question names them (`result.labels`), but a filter is on the page before its answer is. Names learned from a picker, a
 * saved filter or an answer are kept here, so nothing is called "no longer in your library" while its name is on the way.
 * Not desktop-synced; no `next/*` imports.
 */
import { useSyncExternalStore } from "react";
import { isCondition } from "../filters";
import type { FieldInfo, FilterNode } from "../types";

const MOST = 5000;
let names: Readonly<Record<string, string>> = {};
const listeners = new Set<() => void>();

export function rememberNames(found: Readonly<Record<string, string>> | null | undefined): void {
  const fresh = Object.entries(found ?? {}).filter(([id, name]) => name && names[id] !== name);
  if (fresh.length === 0) return;
  const next = { ...names, ...Object.fromEntries(fresh) };
  const all = Object.keys(next);
  names = all.length > MOST ? Object.fromEntries(all.slice(-MOST).map((id) => [id, next[id]])) : next;
  for (const listener of listeners) listener();
}

export function knownNames(): Readonly<Record<string, string>> {
  return names;
}

export function useNames(): Readonly<Record<string, string>> {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    knownNames,
    knownNames,
  );
}

/** The things a filter names by id (artists, albums, places …), whose names have to be looked up; each once. */
export function entitiesOf(node: FilterNode | null | undefined, fields: readonly FieldInfo[]): { field: string; id: string }[] {
  if (!node) return [];
  if (isCondition(node)) {
    if (fields.find((f) => f.key === node.field)?.kind !== "entity" || node.value === undefined) return [];
    return (Array.isArray(node.value) ? node.value : [node.value]).map((id) => ({ field: node.field, id: String(id) }));
  }
  const parts = "not" in node ? [node.not] : "all" in node ? node.all : node.any;
  const found = new Map(parts.flatMap((p) => entitiesOf(p, fields)).map((e) => [`${e.field}:${e.id}`, e]));
  return [...found.values()];
}
