"use client";

import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowDownToLine, ArrowUp, ArrowUpToLine, GripVertical, ListX, Trash2 } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { TrackRow } from "@/components/library/track-list";
import type { MenuKit } from "@/components/library/menu-kit";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import type { PlaylistEntry, PlaylistPerson } from "@/lib/api/types";
import { canRemoveEntry, initials, personName, removableIds, type Affordances } from "@/lib/playlists/sharing";
import { planMove, planNudge, rangeBetween, type ReorderPlan } from "@/lib/library/reorder";
import { cn } from "@/lib/utils";

const ROW_HEIGHT = 52;
const EDGE_SCROLL_PX = 72;

export interface EntryListProps {
  entries: PlaylistEntry[];
  /** Rows to reserve (≥ entries.length) so the scrollbar reflects the whole playlist. */
  count: number;
  /** Load the next page when rows near the end of what's loaded become visible. */
  onNeedMore: () => void;
  /** What the signed-in user may do (from the playlist's `access`). */
  affordances: Affordances;
  meId: string | null;
  reorderable: boolean;
  /** Show who added each entry (playlists with members). */
  showAddedBy?: boolean;
  onPlay: (index: number) => void;
  onMove: (plan: ReorderPlan) => void;
  onRemove: (entryIds: string[]) => void;
  /** Move to the very end (works even when not everything is loaded). */
  onMoveToEnd: (entryIds: string[]) => void;
}

/** Initials of whoever added the entry (wide screens only). */
function AddedBy({ person }: { person: PlaylistPerson | null }) {
  if (!person) return <span className="hidden w-7 md:inline-block" aria-hidden />;
  const name = personName(person);
  return (
    <span
      className="hidden size-7 shrink-0 place-items-center rounded-full bg-muted text-[0.6rem] font-semibold text-muted-foreground md:grid"
      title={`Added by ${name}`}
      aria-label={`Added by ${name}`}
      data-testid="added-by"
    >
      {initials(name)}
    </span>
  );
}

function scrollParent(): HTMLElement | null {
  return typeof document === "undefined" ? null : document.getElementById("main");
}

/**
 * Virtualised playlist entries with checkbox multi-select (shift-click for
 * ranges), drag-and-drop reordering of the selection, and keyboard/menu
 * equivalents (Alt+↑/↓, move to top/bottom) for touch and keyboard users.
 */
export function PlaylistEntryList({ entries, count, onNeedMore, affordances, meId, reorderable, showAddedBy = false, onPlay, onMove, onRemove, onMoveToEnd }: EntryListProps) {
  const removable = (entry: PlaylistEntry) => canRemoveEntry(affordances, entry, meId);
  const selectable = (entry: PlaylistEntry) => reorderable || removable(entry);
  const removableOf = (ids: string[]) => removableIds(affordances, entries, ids, meId);
  const listRef = useRef<HTMLDivElement>(null);
  const [scrollMargin, setScrollMargin] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [dragIds, setDragIds] = useState<string[] | null>(null);
  const [dropIndex, setDropIndex] = useState<number | null>(null);
  const order = useMemo(() => entries.map((e) => e.id), [entries]);

  // Drop selections for entries that disappeared (removed / reloaded).
  const visibleSelection = useMemo(() => new Set([...selected].filter((id) => order.includes(id))), [selected, order]);

  useLayoutEffect(() => {
    const measure = () => {
      const list = listRef.current;
      const main = scrollParent();
      if (!list || !main) return;
      setScrollMargin(list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({
    count,
    getScrollElement: scrollParent,
    estimateSize: () => ROW_HEIGHT,
    overscan: 12,
    scrollMargin,
    getItemKey: (index) => entries[index]?.id ?? `placeholder-${index}`,
  });
  const items = virtualizer.getVirtualItems();
  const lastVisible = items.at(-1)?.index ?? 0;

  useEffect(() => {
    if (count > entries.length && lastVisible >= entries.length - 30) onNeedMore();
  }, [lastVisible, entries.length, count, onNeedMore]);

  const toggle = useCallback(
    (id: string, shift: boolean) => {
      setSelected((current) => {
        const next = new Set(current);
        if (shift && anchor) {
          for (const rid of rangeBetween(order, anchor, id)) next.add(rid);
        } else if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      if (!shift) setAnchor(id);
    },
    [anchor, order],
  );

  const clearSelection = () => {
    setSelected(new Set());
    setAnchor(null);
  };

  const movingIdsFor = (id: string) => (visibleSelection.has(id) ? order.filter((x) => visibleSelection.has(x)) : [id]);

  // ----- drag and drop -----
  const onDragStart = (event: DragEvent<HTMLDivElement>, id: string) => {
    const ids = movingIdsFor(id);
    setDragIds(ids);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", ids.join(","));
  };

  const onDragOverRow = (event: DragEvent<HTMLDivElement>, index: number) => {
    if (!dragIds) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    const rect = event.currentTarget.getBoundingClientRect();
    const next = event.clientY < rect.top + rect.height / 2 ? index : index + 1;
    if (next !== dropIndex) setDropIndex(next);
    // Auto-scroll near the edges of the scroll container.
    const main = scrollParent();
    if (main) {
      const bounds = main.getBoundingClientRect();
      if (event.clientY < bounds.top + EDGE_SCROLL_PX) main.scrollBy({ top: -18 });
      else if (event.clientY > bounds.bottom - EDGE_SCROLL_PX) main.scrollBy({ top: 18 });
    }
  };

  const endDrag = () => {
    setDragIds(null);
    setDropIndex(null);
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    if (dragIds && dropIndex !== null) {
      const plan = planMove(order, dragIds, dropIndex);
      if (plan) onMove(plan);
    }
    endDrag();
  };

  // ----- keyboard reordering -----
  const onRowKeyDown = (event: KeyboardEvent<HTMLDivElement>, id: string) => {
    if (!reorderable || !event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    event.preventDefault();
    const plan = planNudge(order, movingIdsFor(id), event.key === "ArrowUp" ? -1 : 1);
    if (plan) {
      onMove(plan);
      // Keep focus on the moved row after it re-renders.
      requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-entry-id="${id}"]`)?.focus());
    }
  };

  const selectedIds = order.filter((id) => visibleSelection.has(id));

  const entryMenu = (entry: PlaylistEntry) => {
    const moving = movingIdsFor(entry.id);
    const removeIds = removableOf(moving);
    if (!reorderable && removeIds.length === 0) return undefined;
    const EntryMenu = (kit: MenuKit) => (
          <>
            <kit.Separator />
            {reorderable && (
              <>
                {/* Touch and keyboard alternatives to dragging (drag and drop doesn't work with touch). */}
                <kit.Item onSelect={() => { const plan = planNudge(order, movingIdsFor(entry.id), -1); if (plan) onMove(plan); }}>
                  <ArrowUp aria-hidden /> Move up
                </kit.Item>
                <kit.Item onSelect={() => { const plan = planNudge(order, movingIdsFor(entry.id), 1); if (plan) onMove(plan); }}>
                  <ArrowDown aria-hidden /> Move down
                </kit.Item>
                <kit.Item onSelect={() => { const plan = planMove(order, movingIdsFor(entry.id), 0); if (plan) onMove(plan); }}>
                  <ArrowUpToLine aria-hidden /> Move to top
                </kit.Item>
                <kit.Item onSelect={() => onMoveToEnd(movingIdsFor(entry.id))}>
                  <ArrowDownToLine aria-hidden /> Move to bottom
                </kit.Item>
              </>
            )}
            {removeIds.length > 0 && (
              <kit.Item variant="destructive" onSelect={() => onRemove(removeIds)}>
                <ListX aria-hidden /> {removeIds.length > 1 ? `Remove ${removeIds.length} from playlist` : "Remove from playlist"}
              </kit.Item>
            )}
          </>
        );
    return EntryMenu;
  };
  const selectedRemovable = removableOf(selectedIds);

  return (
    <div className="grid min-w-0 gap-2">
      {affordances.canChangeEntries && selectedIds.length > 0 && (
        <div
          role="toolbar"
          aria-label="Selected tracks"
          className="sticky top-2 z-10 flex flex-wrap items-center gap-2 rounded-xl border bg-popover/95 px-3 py-2 shadow-sm backdrop-blur"
        >
          <span className="text-sm font-medium" aria-live="polite">
            {selectedIds.length} selected
          </span>
          {reorderable && (
            <>
              <Button size="sm" variant="ghost" onClick={() => { const plan = planMove(order, selectedIds, 0); if (plan) onMove(plan); }}>
                <ArrowUpToLine aria-hidden /> Top
              </Button>
              <Button size="sm" variant="ghost" onClick={() => onMoveToEnd(selectedIds)}>
                <ArrowDownToLine aria-hidden /> Bottom
              </Button>
            </>
          )}
          {selectedRemovable.length > 0 && (
            <Button size="sm" variant="ghost" className="text-destructive" onClick={() => { onRemove(selectedRemovable); clearSelection(); }}>
              <Trash2 aria-hidden /> {selectedRemovable.length === selectedIds.length ? "Remove" : `Remove ${selectedRemovable.length} you added`}
            </Button>
          )}
          <Button size="sm" variant="ghost" className="ml-auto" onClick={clearSelection}>
            Clear selection
          </Button>
        </div>
      )}
      <div
        ref={listRef}
        role="list"
        aria-label="Playlist tracks"
        aria-describedby={reorderable ? "reorder-help" : undefined}
        className="relative min-w-0"
        style={{ height: virtualizer.getTotalSize() }}
        onDragOver={(e) => dragIds && e.preventDefault()}
        onDrop={onDrop}
        data-testid="playlist-entries"
      >
        {items.map((item) => {
          const entry = entries[item.index];
          const showDropBefore = dragIds && dropIndex === item.index;
          const showDropAfter = dragIds && dropIndex === entries.length && item.index === entries.length - 1;
          return (
            <div
              key={item.key}
              data-index={item.index}
              ref={virtualizer.measureElement}
              className="absolute left-0 top-0 w-full"
              style={{ transform: `translateY(${item.start - virtualizer.options.scrollMargin}px)` }}
            >
              {showDropBefore && <div aria-hidden className="absolute -top-px left-2 right-2 z-10 h-0.5 rounded-full bg-brand" />}
              {!entry ? (
                <div className="px-2 py-1.5" aria-hidden>
                  <Skeleton className="h-10" />
                </div>
              ) : entry.track ? (
                <TrackRow
                  track={entry.track}
                  number={item.index + 1}
                  onPlay={() => onPlay(item.index)}
                  showAlbum
                  showArtwork
                  selected={visibleSelection.has(entry.id)}
                  menuExtra={entryMenu(entry)}
                  trailingMeta={showAddedBy ? <AddedBy person={entry.added_by_user} /> : undefined}
                  rowProps={{
                    "aria-posinset": item.index + 1,
                    "aria-setsize": count,
                    draggable: reorderable,
                    onDragStart: (e) => onDragStart(e, entry.id),
                    onDragEnd: endDrag,
                    onDragOver: (e) => onDragOverRow(e, item.index),
                    onKeyDown: (e) => onRowKeyDown(e, entry.id),
                    className: cn(dragIds?.includes(entry.id) && "opacity-40"),
                    ...({ "data-entry-id": entry.id } as object),
                  }}
                  leading={
                    selectable(entry) ? (
                      <div className="flex items-center gap-1">
                        {reorderable && <GripVertical className="hidden size-4 cursor-grab text-muted-foreground md:block" aria-hidden />}
                        <Checkbox
                          checked={visibleSelection.has(entry.id)}
                          aria-label={`Select ${entry.track.title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            toggle(entry.id, e.shiftKey);
                          }}
                          onKeyDown={(e) => e.stopPropagation()}
                          onCheckedChange={() => undefined}
                          className="opacity-100 md:opacity-0 md:group-hover:opacity-100 md:group-focus-visible:opacity-100 md:group-has-[:focus-visible]:opacity-100 md:pointer-coarse:opacity-100 data-[state=checked]:opacity-100"
                        />
                      </div>
                    ) : affordances.canChangeEntries ? (
                      <span className="block size-4" aria-hidden />
                    ) : null
                  }
                />
              ) : (
                <div
                  role="listitem"
                  tabIndex={0}
                  aria-posinset={item.index + 1}
                  aria-setsize={count}
                  onDragOver={(e) => onDragOverRow(e, item.index)}
                  className="grid grid-cols-[auto_2rem_minmax(0,1fr)_auto] items-center gap-3 rounded-lg px-2 py-1.5 text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span className="w-4" />
                  <span className="text-center font-mono text-xs">{item.index + 1}</span>
                  {entry.external ? (
                    // Phase 27: a recording found outside the library; it fills in when the music is imported.
                    <div className="min-w-0" data-testid="playlist-external-entry">
                      <p className="truncate text-sm text-foreground">{entry.external.title}</p>
                      <p className="flex min-w-0 flex-wrap gap-x-2 text-xs">
                        <span className="truncate">{entry.external.artists.join(", ") || "Unknown artist"} · not in your library</span>
                        {entry.external.links.map((l) => (
                          <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" className="underline-offset-4 hover:underline">
                            Open in {l.name}
                          </a>
                        ))}
                      </p>
                    </div>
                  ) : (
                    <div className="min-w-0">
                      <p className="truncate text-sm line-through decoration-muted-foreground/50">{entry.unavailable_title ?? "Unknown track"}</p>
                      <p className="truncate text-xs">{entry.unavailable_artist ?? "Unknown artist"} · not in the library</p>
                    </div>
                  )}
                  {removable(entry) && (
                    <Button variant="ghost" size="icon-sm" aria-label={`Remove ${entry.unavailable_title ?? "unavailable track"}`} onClick={() => onRemove([entry.id])}>
                      <ListX aria-hidden />
                    </Button>
                  )}
                </div>
              )}
              {showDropAfter && <div aria-hidden className="absolute -bottom-px left-2 right-2 z-10 h-0.5 rounded-full bg-brand" />}
            </div>
          );
        })}
      </div>
      {reorderable && (
        <p id="reorder-help" className="sr-only">
          Drag rows to reorder, or focus a row and press Alt with the up or down arrow. Select several rows with their checkboxes to move them together.
        </p>
      )}
    </div>
  );
}
