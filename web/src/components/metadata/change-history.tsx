"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ChevronDown, History, Undo2 } from "lucide-react";
import { useState } from "react";
import { LoadMore } from "@/components/library/cards";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { metadataApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ChangeSet, UndoConflict } from "@/lib/api/types";
import { changeActionLabel, conflictMessage, fieldLabel, formatChangeValue, lockChange, undoBlockedReason } from "@/lib/metadata/sources";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { useGenres } from "./genre-picker";
import { useUndoChange } from "./use-metadata-actions";

const ENTRY_LIMIT = 50;

function ChangeDetails({ id }: { id: string }) {
  const detail = useQuery({ queryKey: queryKeys.metadataChange(id), queryFn: () => metadataApi.change(id) });
  const genres = useGenres();
  const genreName = (genreId: string) => genres.data?.items.find((g) => g.id === genreId)?.name;
  if (detail.isPending) return <ListSkeleton rows={2} />;
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the details" onRetry={() => void detail.refetch()} />;
  const entries = detail.data.entries;
  if (entries.length === 0) return <p className="text-xs text-muted-foreground">No field-level details were recorded.</p>;
  return (
    <div className="grid gap-1.5">
      <ul className="grid gap-1" data-testid="change-entries">
        {entries.slice(0, ENTRY_LIMIT).map((entry, i) => {
          const lock = lockChange(entry);
          const changed = JSON.stringify(entry.old_value) !== JSON.stringify(entry.new_value);
          return (
            <li key={`${entry.entity_id}-${entry.field}-${i}`} className="grid min-w-0 gap-0.5 rounded-lg bg-muted/40 px-2.5 py-1.5 text-xs sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-3">
              <span className="font-medium">
                {fieldLabel(entry.field)}
                {detail.data.entity_count > 1 && <span className="font-normal text-muted-foreground"> · {entry.entity_type}</span>}
              </span>
              <span className="min-w-0 break-words text-muted-foreground">
                {changed ? (
                  <>
                    <span className="line-through decoration-muted-foreground/50">{formatChangeValue(entry.field, entry.old_value, genreName)}</span>
                    <span aria-hidden> → </span>
                    <span className="sr-only"> changed to </span>
                    <span className="text-foreground">{formatChangeValue(entry.field, entry.new_value, genreName)}</span>
                  </>
                ) : (
                  <span>{formatChangeValue(entry.field, entry.new_value, genreName)}</span>
                )}
                {lock && <span className="ml-2 rounded-full border px-1.5 py-px text-[0.65rem]">{lock}</span>}
              </span>
            </li>
          );
        })}
      </ul>
      {entries.length > ENTRY_LIMIT && <p className="text-xs text-muted-foreground">and {(entries.length - ENTRY_LIMIT).toLocaleString()} more changes</p>}
    </div>
  );
}

function ChangeRow({ change, conflicts, onUndo, undoing }: { change: ChangeSet; conflicts?: UndoConflict[]; onUndo: () => void; undoing: boolean }) {
  const [open, setOpen] = useState(false);
  const blocked = undoBlockedReason(change);
  return (
    <li className="grid min-w-0 gap-2 px-3 py-3" data-testid="change-set" data-action={change.action}>
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2">
        <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
          <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            <Badge variant={change.action === "merge" ? "destructive" : "secondary"}>{changeActionLabel(change.action)}</Badge>
            <span className="min-w-0 break-words font-medium">{change.summary}</span>
            {change.undone_at && <Badge variant="outline">Undone</Badge>}
          </p>
          <p className="text-xs text-muted-foreground">
            {change.actor ? `@${change.actor.username}` : change.source === "system" ? "Sonara" : change.source} ·{" "}
            <time dateTime={change.created_at} title={formatDateTime(change.created_at)}>
              {formatRelativeTime(change.created_at)}
            </time>
            {change.entity_count > 1 && ` · ${change.entity_count.toLocaleString()} ${change.entity_type}s`}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button type="button" size="sm" variant="ghost" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
            <ChevronDown className={cn("transition-transform duration-150", open && "rotate-180")} aria-hidden /> Details
          </Button>
          {blocked ? (
            <span className="px-2 text-xs text-muted-foreground">{blocked}</span>
          ) : (
            <Button type="button" size="sm" variant="outline" onClick={onUndo} disabled={undoing} aria-label={`Undo: ${change.summary}`}>
              <Undo2 aria-hidden /> {undoing ? "Undoing…" : "Undo"}
            </Button>
          )}
        </div>
      </div>
      {conflicts && conflicts.length > 0 && (
        <div role="status" className="grid gap-1 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
          <p className="font-medium">Undone, except these fields that changed again since (left as they are):</p>
          <ul className="list-disc pl-4">
            {conflicts.map((c, i) => (
              <li key={`${c.entity_id}-${c.field}-${i}`}>{conflictMessage(c)}</li>
            ))}
          </ul>
        </div>
      )}
      {open && <ChangeDetails id={change.id} />}
    </li>
  );
}

/** Change sets, newest first, with details and undo. Filter to one entity for the editor's History tab. */
export function ChangeHistory({
  entityType,
  entityId,
  pageSize = 25,
  emptyText = "Edits, merges and undos appear here.",
}: {
  entityType?: "track" | "album" | "artist";
  entityId?: string;
  pageSize?: number;
  emptyText?: string;
}) {
  const [conflicts, setConflicts] = useState<Record<string, UndoConflict[]>>({});
  const undo = useUndoChange((id, result) => setConflicts((c) => ({ ...c, [id]: result.conflicts })));
  const filterKey = `${entityType ?? ""}:${entityId ?? ""}`;
  const changes = useInfiniteQuery({
    queryKey: queryKeys.metadataChanges(filterKey),
    queryFn: ({ pageParam }) => metadataApi.changes({ entity_type: entityType, entity_id: entityId, limit: pageSize, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = changes.data?.pages.flatMap((p) => p.items) ?? [];

  if (changes.isPending) return <ListSkeleton rows={3} />;
  if (changes.isError) return <ErrorState error={changes.error} title="Couldn’t load the change history" onRetry={() => void changes.refetch()} />;
  if (items.length === 0) return <EmptyState icon={History} title="No changes yet" description={emptyText} />;
  return (
    <div className="grid min-w-0 gap-3">
      <ul className="divide-y rounded-xl border bg-card" aria-label="Change history">
        {items.map((change) => (
          <ChangeRow
            key={change.id}
            change={change}
            conflicts={conflicts[change.id]}
            undoing={undo.isPending && undo.variables === change.id}
            onUndo={() => undo.mutate(change.id)}
          />
        ))}
      </ul>
      <LoadMore hasMore={Boolean(changes.hasNextPage)} loading={changes.isFetchingNextPage} onLoad={() => void changes.fetchNextPage()} label="Load older changes" />
    </div>
  );
}
