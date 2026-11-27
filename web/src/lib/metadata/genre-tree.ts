import type { Genre } from "@/lib/api/types";

/** Nesting limit enforced by the API (a root genre is level 1). */
export const MAX_GENRE_DEPTH = 4;
/** Genres per track (`genre_ids` max length). */
export const MAX_TRACK_GENRES = 10;

export interface GenreNode extends Genre {
  children: GenreNode[];
  /** 1 for a top-level genre. */
  depth: number;
  /** Direct tracks of this genre plus all of its descendants' (a track in two of them counts twice). */
  subtreeCount: number;
}

const byName = (a: { name: string }, b: { name: string }) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });

/**
 * Builds the genre hierarchy from the flat `GET /genres` list. Children are
 * sorted by name; a genre whose parent is missing (or that would form a cycle)
 * becomes a root so nothing disappears.
 */
export function buildGenreTree(genres: Genre[]): GenreNode[] {
  const nodes = new Map<string, GenreNode>(genres.map((g) => [g.id, { ...g, children: [], depth: 1, subtreeCount: 0 }]));
  const roots: GenreNode[] = [];
  for (const node of nodes.values()) {
    const parent = node.parent_id ? nodes.get(node.parent_id) : undefined;
    if (parent && !createsCycle(nodes, node.id, parent.id)) parent.children.push(node);
    else roots.push(node);
  }
  const finish = (list: GenreNode[], depth: number): number => {
    list.sort(byName);
    let total = 0;
    for (const node of list) {
      node.depth = depth;
      node.subtreeCount = node.track_count + finish(node.children, depth + 1);
      total += node.subtreeCount;
    }
    return total;
  };
  finish(roots, 1);
  return roots;
}

function createsCycle(nodes: Map<string, Genre>, id: string, parentId: string): boolean {
  const seen = new Set<string>([id]);
  let current: string | null = parentId;
  while (current) {
    if (seen.has(current)) return true;
    seen.add(current);
    current = nodes.get(current)?.parent_id ?? null;
  }
  return false;
}

/** Depth-first, parents before children. */
export function flattenTree(nodes: GenreNode[]): GenreNode[] {
  const out: GenreNode[] = [];
  const walk = (list: GenreNode[]) => {
    for (const node of list) {
      out.push(node);
      walk(node.children);
    }
  };
  walk(nodes);
  return out;
}

/** Keeps nodes that match, plus the ancestors of matching nodes. */
export function filterTree(nodes: GenreNode[], predicate: (node: GenreNode) => boolean): GenreNode[] {
  const out: GenreNode[] = [];
  for (const node of nodes) {
    const children = filterTree(node.children, predicate);
    if (predicate(node) || children.length > 0) out.push({ ...node, children });
  }
  return out;
}

/** Only genres with tracks somewhere in their subtree. */
export function withTracks(nodes: GenreNode[]): GenreNode[] {
  return filterTree(nodes, (node) => node.track_count > 0);
}

/** The genre and everything below it. */
export function descendantIds(genres: Genre[], id: string): Set<string> {
  const children = new Map<string, string[]>();
  for (const g of genres) if (g.parent_id) children.set(g.parent_id, [...(children.get(g.parent_id) ?? []), g.id]);
  const out = new Set<string>();
  const stack = [id];
  while (stack.length) {
    const current = stack.pop()!;
    if (out.has(current)) continue;
    out.add(current);
    stack.push(...(children.get(current) ?? []));
  }
  return out;
}

/** Ancestors from the root down to (and including) the genre. */
export function genrePath(genres: Genre[], id: string): Genre[] {
  const byId = new Map(genres.map((g) => [g.id, g]));
  const path: Genre[] = [];
  const seen = new Set<string>();
  let current = byId.get(id);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    path.unshift(current);
    current = current.parent_id ? byId.get(current.parent_id) : undefined;
  }
  return path;
}

/** Choices for a genre's parent: not itself or its own descendants (that would be a cycle). */
export function parentChoices(genres: Genre[], editingId: string | null): { id: string; label: string; depth: number }[] {
  const excluded = editingId ? descendantIds(genres, editingId) : new Set<string>();
  return flattenTree(buildGenreTree(genres))
    .filter((node) => !excluded.has(node.id) && node.depth < MAX_GENRE_DEPTH)
    .map((node) => ({ id: node.id, label: node.name, depth: node.depth }));
}

/** Auto-created genres from file tags that nobody has reviewed yet. */
export function needsReview(genre: Pick<Genre, "auto_created" | "needs_review">): boolean {
  return genre.auto_created && genre.needs_review;
}

/** Case- and accent-insensitive name search. */
export function matchesGenre(genre: Pick<Genre, "name" | "aliases">, query: string): boolean {
  const fold = (text: string) =>
    text
      .normalize("NFD")
      .replace(/\p{Diacritic}/gu, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "");
  const q = fold(query);
  if (!q) return true;
  return fold(genre.name).includes(q) || genre.aliases.some((a) => a.includes(q));
}
