/**
 * Playlist drag-and-drop reorder planning. `order` is the current list of
 * entry ids, `moved` the entries being dragged (any order) and `dropIndex`
 * the insertion point in `order` (0 = before the first entry, order.length =
 * after the last).
 */

export interface ReorderPlan {
  /** Body for `PATCH /playlists/{id}/order` (without expected_version). */
  request: { entry_ids: string[]; before_entry_id?: string; after_entry_id?: string };
  /** The order after the move, for an optimistic update. */
  next: string[];
}

export function planMove(order: string[], moved: string[], dropIndex: number): ReorderPlan | null {
  const movedSet = new Set(moved);
  const entryIds = order.filter((id) => movedSet.has(id));
  if (entryIds.length === 0) return null;
  const clamped = Math.max(0, Math.min(dropIndex, order.length));
  const rest = order.filter((id) => !movedSet.has(id));
  // Position within `rest` = non-moved entries before the drop point.
  const k = order.slice(0, clamped).filter((id) => !movedSet.has(id)).length;
  const next = [...rest.slice(0, k), ...entryIds, ...rest.slice(k)];
  if (next.every((id, i) => id === order[i])) return null;

  const request: ReorderPlan["request"] = { entry_ids: entryIds };
  if (k < rest.length) request.before_entry_id = rest[k];
  else if (rest.length > 0) request.after_entry_id = rest[rest.length - 1];
  return { request, next };
}

/** Moves the entries up or down by one slot among the others. */
export function planNudge(order: string[], moved: string[], direction: -1 | 1): ReorderPlan | null {
  const movedSet = new Set(moved);
  const indices = order.map((id, i) => (movedSet.has(id) ? i : -1)).filter((i) => i >= 0);
  if (indices.length === 0) return null;
  if (direction === -1) return planMove(order, moved, Math.max(0, indices[0] - 1));
  return planMove(order, moved, Math.min(order.length, indices[indices.length - 1] + 2));
}

/** Range selection helper for shift-click: ids between two anchors, inclusive. */
export function rangeBetween(order: string[], a: string, b: string): string[] {
  const i = order.indexOf(a);
  const j = order.indexOf(b);
  if (i === -1 || j === -1) return [b];
  const [from, to] = i < j ? [i, j] : [j, i];
  return order.slice(from, to + 1);
}
