"use client";

/**
 * Sonara Vault (Phase 40), W2: restoring metadata from its field history, in the metadata editor's History tab. One
 * field goes back to the value it had before a change (or the one the change made); a change's fields can be
 * restored together, all or some. Only the selected fields change (unlike undo), a restored field is locked so scans
 * and MusicBrainz matches keep it, and the restore is a change of its own that can be undone. When someone changed a
 * field again since, the server refuses (409 `restore_conflict`) and lists those changes; restore anyway, or skip
 * them. Needs `metadata.edit` and `vault.restore`; never for demo guests.
 */
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { Lock, RotateCcw } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { useGenres } from "@/components/metadata/genre-picker";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { changeActionLabel } from "@/lib/metadata/sources";
import { formatRelativeTime } from "@/lib/utils/format";
import { plural } from "@/lib/vault/entities";
import {
  MAX_RESTORE_ENTRIES,
  conflictText,
  formatMetadataValue,
  historyFieldLabel,
  isLockOnly,
  isRestoreConflict,
  metadataHistoryApi,
  metadataHistoryKeys,
  restoreConflicts,
  type ChangeConflictPolicy,
  type FieldHistoryEntry,
  type HistoryChangeSet,
  type HistoryEntry,
  type MetadataEntityType,
  type MetadataRestoreResult,
  type RestoreConflict,
  type RestoreValue,
} from "@/lib/vault/revisions";
import { Refusal, ShowMore, When, useVaultAccess } from "./shared";

const PAGE_SIZE = 20;

/** What a restore did, in one sentence or two. */
export function restoreMessage(result: MetadataRestoreResult): { title: string; description: string | null } {
  const restored = result.restored.length;
  const parts = [
    result.unchanged.length ? `${plural(result.unchanged.length, "field")} already had that value.` : null,
    result.skipped.length ? `${plural(result.skipped.length, "field")} changed since ${result.skipped.length === 1 ? "was" : "were"} skipped.` : null,
    ...result.notes,
  ].filter((p): p is string => Boolean(p));
  const title =
    restored === 0 ? "Nothing changed" : `Restored ${plural(restored, "field")}. ${restored === 1 ? "It’s" : "They’re"} locked now, so scans and matches keep ${restored === 1 ? "it" : "them"}.`;
  return { title, description: parts.length ? parts.join(" ") : null };
}

function whoMade(change: HistoryChangeSet): string {
  if (change.actor) return `@${change.actor.username}`;
  return change.source === "system" ? "Sonara" : change.source.replace(/_/g, " ");
}

function ConflictBox({ conflicts, meId, onOverwrite, onSkip, onCancel, busy }: { conflicts: RestoreConflict[]; meId: string | null; onOverwrite: () => void; onSkip?: () => void; onCancel: () => void; busy: boolean }) {
  return (
    <Refusal
      title={conflicts.length === 1 ? "Someone changed this field since" : "Someone changed some of these fields since"}
      tone="warning"
      action={
        <>
          <Button size="sm" onClick={onOverwrite} disabled={busy}>
            Restore anyway
          </Button>
          {onSkip && (
            <Button size="sm" variant="outline" onClick={onSkip} disabled={busy}>
              Skip the fields changed since
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        </>
      }
    >
      <ul className="grid list-disc gap-0.5 ps-5" data-testid="metadata-restore-conflicts">
        {conflicts.map((c) => (
          <li key={`${c.entry_id}-${c.history_id}`}>{conflictText(c, formatRelativeTime(c.created_at), meId)}.</li>
        ))}
      </ul>
      <p>Nothing was changed. Restoring anyway replaces their newer values.</p>
    </Refusal>
  );
}

function ValueChange({ entry, genreName }: { entry: Pick<HistoryEntry, "field" | "old_value" | "new_value" | "old_locked" | "new_locked">; genreName: (id: string) => string | undefined }) {
  if (isLockOnly(entry)) {
    return <span className="text-muted-foreground">{entry.new_locked ? "Locked" : "Unlocked"} (the value didn’t change)</span>;
  }
  return (
    <span className="min-w-0 break-words text-muted-foreground">
      <span className="line-through decoration-muted-foreground/50">{formatMetadataValue(entry.field, entry.old_value, genreName)}</span>
      <span aria-hidden> → </span>
      <span className="sr-only"> changed to </span>
      <span className="text-foreground">{formatMetadataValue(entry.field, entry.new_value, genreName)}</span>
    </span>
  );
}

/** Restores some or all fields of one change. */
function ChangeRestoreDialog({ change, entityId, onClose, onDone }: { change: HistoryChangeSet; entityId: string; onClose: () => void; onDone: (result: MetadataRestoreResult) => void }) {
  const user = useCurrentUser();
  const genres = useGenres();
  const genreName = (id: string) => genres.data?.items.find((g) => g.id === id)?.name;
  const ids = useId();
  const detail = useQuery({ queryKey: metadataHistoryKeys.change(change.id), queryFn: () => metadataHistoryApi.change(change.id) });
  const [value, setValue] = useState<RestoreValue>("old");
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const restorable = (detail.data?.entries ?? []).filter((e) => e.restorable);
  const selected = picked ?? new Set(restorable.slice(0, MAX_RESTORE_ENTRIES).map((e) => e.id));
  const restore = useMutation({
    mutationFn: (onConflict: ChangeConflictPolicy) => metadataHistoryApi.restoreChange(change.id, { value, on_conflict: onConflict, entry_ids: [...selected] }),
    onSuccess: (result) => {
      onDone(result);
      onClose();
    },
  });
  const conflicts = isRestoreConflict(restore.error) ? restoreConflicts(restore.error) : [];
  const toggle = (entryId: string, on: boolean) => {
    const next = new Set(selected);
    if (on) next.add(entryId);
    else next.delete(entryId);
    setPicked(next);
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="metadata-change-restore">
        <DialogHeader>
          <DialogTitle>Restore fields of this change</DialogTitle>
          <DialogDescription>
            {change.summary} · {whoMade(change)} · <When at={change.created_at} />
          </DialogDescription>
        </DialogHeader>
        {detail.isPending ? (
          <LoadingRegion label="Loading the change">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load the change" onRetry={() => void detail.refetch()} />
        ) : (
          <div className="grid gap-4">
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">Values to bring back</legend>
              <RadioGroup value={value} onValueChange={(v) => setValue(v as RestoreValue)} className="grid gap-2">
                <div className="flex items-center gap-2">
                  <RadioGroupItem id={`${ids}-old`} value="old" />
                  <Label htmlFor={`${ids}-old`} className="font-normal">
                    The values from before this change
                  </Label>
                </div>
                <div className="flex items-center gap-2">
                  <RadioGroupItem id={`${ids}-new`} value="new" />
                  <Label htmlFor={`${ids}-new`} className="font-normal">
                    The values this change made
                  </Label>
                </div>
              </RadioGroup>
            </fieldset>
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">Fields</legend>
              <ul className="grid max-h-72 gap-1 overflow-y-auto rounded-lg border p-2">
                {detail.data.entries.map((entry) => (
                  <li key={entry.id} className="flex min-w-0 items-start gap-2 py-0.5 text-sm" data-testid="metadata-change-entry">
                    <Checkbox
                      id={`${ids}-${entry.id}`}
                      checked={entry.restorable && selected.has(entry.id)}
                      disabled={!entry.restorable}
                      onCheckedChange={(v) => toggle(entry.id, v === true)}
                      className="mt-0.5"
                    />
                    <Label htmlFor={`${ids}-${entry.id}`} className="grid min-w-0 gap-0.5 font-normal">
                      <span className="font-medium">
                        {historyFieldLabel(entry.field)}
                        {entry.entity_id !== entityId && <span className="font-normal text-muted-foreground"> · another {entry.entity_type === "track" ? "recording" : entry.entity_type}</span>}
                      </span>
                      <ValueChange entry={entry} genreName={genreName} />
                      {!entry.restorable && <span className="text-xs text-muted-foreground">Can’t be restored field by field.</span>}
                    </Label>
                  </li>
                ))}
              </ul>
              {selected.size > MAX_RESTORE_ENTRIES && <p className="text-xs text-destructive">Choose at most {MAX_RESTORE_ENTRIES.toLocaleString("en-US")} fields at once.</p>}
            </fieldset>
            {conflicts.length > 0 ? (
              <ConflictBox
                conflicts={conflicts}
                meId={user?.id ?? null}
                busy={restore.isPending}
                onOverwrite={() => restore.mutate("overwrite")}
                onSkip={() => restore.mutate("skip")}
                onCancel={() => restore.reset()}
              />
            ) : (
              restore.isError && (
                <Refusal title="Couldn’t restore them">
                  <p>{errorMessage(restore.error, "Nothing was changed.")}</p>
                </Refusal>
              )
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={() => restore.mutate("refuse")}
            disabled={!detail.data || restore.isPending || selected.size === 0 || selected.size > MAX_RESTORE_ENTRIES || conflicts.length > 0}
            data-testid="metadata-change-restore-confirm"
          >
            <RotateCcw aria-hidden /> {restore.isPending ? "Restoring…" : `Restore ${plural(selected.size, "field")}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

interface Pending {
  entry: FieldHistoryEntry;
  value: RestoreValue;
  conflicts: RestoreConflict[];
}

/**
 * Field history with restore, for one recording (or album or artist). Renders nothing useful without the
 * permissions: a short line says what's needed.
 */
export function MetadataHistoryRestore({ entityType = "track", entityId }: { entityType?: MetadataEntityType; entityId: string }) {
  const user = useCurrentUser();
  const access = useVaultAccess();
  const canEdit = hasPermission(user, "metadata.edit");
  if (!canEdit) return null;
  if (access.demo) return <p className="text-sm text-muted-foreground">Restoring earlier values isn’t available in the demo.</p>;
  if (!access.restore) return <p className="text-sm text-muted-foreground">Restoring a field’s earlier value needs the vault.restore permission.</p>;
  return <FieldHistory entityType={entityType} entityId={entityId} meId={user?.id ?? null} />;
}

function FieldHistory({ entityType, entityId, meId }: { entityType: MetadataEntityType; entityId: string; meId: string | null }) {
  const refresh = useRefreshCatalog();
  const genres = useGenres();
  const genreName = (id: string) => genres.data?.items.find((g) => g.id === id)?.name;
  const [pending, setPending] = useState<Pending | null>(null);
  const [changing, setChanging] = useState<HistoryChangeSet | null>(null);
  const [last, setLast] = useState<MetadataRestoreResult | null>(null);
  const history = useInfiniteQuery({
    queryKey: metadataHistoryKeys.list(entityType, entityId, null),
    queryFn: ({ pageParam }) => metadataHistoryApi.list({ entity_type: entityType, entity_id: entityId, limit: PAGE_SIZE }, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });

  const done = (result: MetadataRestoreResult) => {
    setLast(result);
    setPending(null);
    const message = restoreMessage(result);
    if (result.restored.length) toast.success(message.title, message.description ? { description: message.description } : undefined);
    else toast.message(message.title, message.description ? { description: message.description } : undefined);
    void refresh();
  };
  const restore = useMutation({
    mutationFn: ({ entry, value, overwrite }: { entry: FieldHistoryEntry; value: RestoreValue; overwrite: boolean }) =>
      metadataHistoryApi.restoreField(entry.id, { value, on_conflict: overwrite ? "overwrite" : "refuse" }),
    onSuccess: done,
    onError: (error, { entry, value }) => {
      if (isRestoreConflict(error)) setPending({ entry, value, conflicts: restoreConflicts(error) });
      else toast.error(errorMessage(error, "Couldn’t restore that field."));
    },
  });

  const items = history.data?.pages.flatMap((p) => p.items) ?? [];
  // Entries of one change sit together (newest first): show them under their change.
  const groups: { change: HistoryChangeSet; entries: FieldHistoryEntry[] }[] = [];
  for (const entry of items) {
    const lastGroup = groups.at(-1);
    if (lastGroup && lastGroup.change.id === entry.change_set.id) lastGroup.entries.push(entry);
    else groups.push({ change: entry.change_set, entries: [entry] });
  }

  const message = last ? restoreMessage(last) : null;
  return (
    <section aria-labelledby="metadata-field-history" className="grid min-w-0 gap-3" data-testid="metadata-field-history">
      <div className="grid gap-0.5">
        <h3 id="metadata-field-history" className="text-sm font-semibold">
          Restore earlier values
        </h3>
        <p className="text-xs text-muted-foreground text-pretty">
          Bring one field back to its value from before a change (or the one the change made), or several fields of one change. Only the fields you choose change; they’re
          locked afterwards, so scans and matches keep them. Each restore shows up as a change of its own and can be undone.
        </p>
      </div>
      {message && (
        <p role="status" className="rounded-lg border bg-muted/40 px-3 py-2 text-sm" data-testid="metadata-restore-result">
          {message.title}
          {message.description ? `${/[.!?]$/.test(message.title) ? "" : "."} ${message.description}` : ""}
        </p>
      )}
      {pending && (
        <ConflictBox
          conflicts={pending.conflicts}
          meId={meId}
          busy={restore.isPending}
          onOverwrite={() => restore.mutate({ entry: pending.entry, value: pending.value, overwrite: true })}
          onCancel={() => setPending(null)}
        />
      )}
      {history.isPending ? (
        <LoadingRegion label="Loading the field history">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : history.isError ? (
        <ErrorState error={history.error} title="Couldn’t load the field history" onRetry={() => void history.refetch()} />
      ) : groups.length === 0 ? (
        <EmptyState title="No field history yet" description="Each edit keeps the values it replaced; they appear here." />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Field history">
            {groups.map(({ change, entries }) => (
              <li key={change.id} className="grid min-w-0 gap-2 rounded-xl border p-3" data-testid="metadata-history-change">
                <div className="flex min-w-0 flex-wrap items-start gap-2">
                  <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
                    <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
                      <Badge variant="secondary">{change.action === "restore" ? "Restore" : changeActionLabel(change.action)}</Badge>
                      <span className="min-w-0 break-words font-medium">{change.summary}</span>
                      {change.undone_at && <Badge variant="outline">Undone</Badge>}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {whoMade(change)} · <When at={change.created_at} />
                      {change.entity_count > 1 ? ` · ${plural(change.entity_count, "item")}` : ""}
                    </p>
                  </div>
                  <Button size="sm" variant="ghost" onClick={() => setChanging(change)}>
                    Restore fields… <span className="sr-only">of “{change.summary}”</span>
                  </Button>
                </div>
                <ul className="grid gap-1.5">
                  {entries.map((entry) => {
                    const label = historyFieldLabel(entry.field);
                    const lockOnly = isLockOnly(entry);
                    return (
                      <li key={entry.id} className="grid min-w-0 gap-1 rounded-lg bg-muted/40 px-2.5 py-2 text-xs" data-testid="metadata-history-entry" data-field={entry.field}>
                        <span className="font-medium">{label}</span>
                        <ValueChange entry={entry} genreName={genreName} />
                        {entry.restorable ? (
                          <div className="flex flex-wrap gap-1.5">
                            {lockOnly ? (
                              <Button size="xs" variant="outline" disabled={restore.isPending} onClick={() => restore.mutate({ entry, value: "old", overwrite: false })}>
                                <Lock aria-hidden /> Put the lock back as it was <span className="sr-only">for {label}</span>
                              </Button>
                            ) : (
                              <>
                                <Button size="xs" variant="outline" disabled={restore.isPending} onClick={() => restore.mutate({ entry, value: "old", overwrite: false })}>
                                  <RotateCcw aria-hidden /> Restore the earlier value <span className="sr-only">of {label}</span>
                                </Button>
                                <Button size="xs" variant="ghost" disabled={restore.isPending} onClick={() => restore.mutate({ entry, value: "new", overwrite: false })}>
                                  Restore this change’s value <span className="sr-only">of {label}</span>
                                </Button>
                              </>
                            )}
                          </div>
                        ) : (
                          <span className="text-muted-foreground">This field can’t be restored on its own; undo the change instead.</span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </li>
            ))}
          </ul>
          <ShowMore hasMore={history.hasNextPage} loading={history.isFetchingNextPage} onLoad={() => void history.fetchNextPage()} />
        </>
      )}
      {changing && <ChangeRestoreDialog change={changing} entityId={entityId} onClose={() => setChanging(null)} onDone={done} />}
    </section>
  );
}
