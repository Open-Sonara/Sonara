"use client";

/**
 * Sonara Vault (Phase 40), W2: a list of revisions with compare and restore. The revision history page shows it
 * for everything you may see (filtered by kind, by item, or to what you own); a playlist's History tab embeds it for
 * that playlist. Restores go through the service that owns the item, and each keeps the state it replaces as a
 * revision first, so "Undo this restore" restores that one.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight, History, RotateCcw, Undo2 } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { SETTINGS_GROUP_LABELS } from "@/components/settings/use-settings-group";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { entityHref, entityLabel, entityNoun, plural } from "@/lib/vault/entities";
import {
  detailsText,
  entryTitle,
  isEntityDeleted,
  isOwnerGone,
  modeText,
  redactedFields,
  restoreIsUndoable,
  restoreModes,
  restoreSummary,
  revisionKeys,
  revisionsApi,
  showChange,
  sourceLabel,
  unavailableLabel,
  type Revision,
  type RevisionCompare,
  type RevisionFilters,
  type RevisionRestoreMode,
  type RevisionRestoreResult,
} from "@/lib/vault/revisions";
import { Refusal, ShowMore, When } from "./shared";

const PAGE_SIZE = 50;

/** A revision's name for people: a settings group by its label ("Lyrics settings"), the rest by their own name. */
function revisionName(revision: Revision): string {
  if (revision.entity_type === "settings") return (SETTINGS_GROUP_LABELS as Record<string, string>)[revision.name] ?? revision.name;
  return revision.name;
}

// --- compare ---------------------------------------------------------------------------------------------------

function nothingChanged(data: RevisionCompare): boolean {
  const members = data.members;
  const entries = data.entries;
  return (
    data.fields.length === 0 &&
    (!members || members.added.length + members.removed.length + members.changed.length === 0) &&
    (!entries || entries.added_count + entries.removed_count + entries.moved === 0)
  );
}

function EntryList({ title, items, testId }: { title: string; items: { id: string | null; title: string | null; artist: string | null }[]; testId: string }) {
  if (items.length === 0) return null;
  return (
    <details className="rounded-lg border bg-background/40 px-3 py-2 text-sm" data-testid={testId}>
      <summary className="cursor-pointer font-medium">
        {title} ({items.length.toLocaleString("en-US")})
      </summary>
      <ul className="mt-2 grid gap-1">
        {items.map((entry, i) => (
          <li key={entry.id ?? i} className="min-w-0 break-words text-muted-foreground">
            {entryTitle(entry)}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** What changed between two states: fields (secret ones only say "changed"), people, and a playlist's tracks. */
export function CompareView({ data, beforeLabel, afterLabel }: { data: RevisionCompare; beforeLabel: string; afterLabel: string }) {
  const redacted = [...redactedFields(data.a), ...redactedFields(data.b)];
  const noun = entityNoun(data.a.entity_type);
  if (nothingChanged(data)) {
    return (
      <p className="rounded-xl border bg-muted/40 p-3 text-sm" data-testid="vault-compare-same">
        No differences: {beforeLabel.toLowerCase()} and {afterLabel.toLowerCase()} are the same{data.current ? ` (this ${noun} hasn’t changed since)` : ""}.
      </p>
    );
  }
  const members = data.members;
  const entries = data.entries;
  const memberParts = members
    ? [
        members.added.length ? `${plural(members.added.length, "person", "people")} added` : null,
        members.removed.length ? `${plural(members.removed.length, "person", "people")} removed` : null,
        members.changed.length ? `${plural(members.changed.length, "person", "people")} with other access` : null,
      ].filter(Boolean)
    : [];
  return (
    <div className="grid gap-4" data-testid="vault-compare">
      {data.fields.length > 0 && (
        <section aria-label="Changed settings" className="grid gap-2">
          <h4 className="text-sm font-semibold">Changed</h4>
          <ul className="grid gap-2">
            {data.fields.map((change) => {
              const shown = showChange(change, redacted);
              return (
                <li key={change.field} className="grid min-w-0 gap-0.5 rounded-lg border bg-background/40 px-3 py-2 text-sm" data-testid="vault-compare-field">
                  <span className="font-medium">{shown.label}</span>
                  {shown.hidden ? (
                    <span className="text-muted-foreground">Changed (the value isn’t shown)</span>
                  ) : (
                    <>
                      <span className="min-w-0 break-words">
                        <span className="text-muted-foreground">{beforeLabel}: </span>
                        {shown.before}
                      </span>
                      <span className="min-w-0 break-words">
                        <span className="text-muted-foreground">{afterLabel}: </span>
                        {shown.after}
                      </span>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {memberParts.length > 0 && (
        <p className="text-sm" data-testid="vault-compare-members">
          <span className="font-medium">People: </span>
          {memberParts.join(", ")}.
        </p>
      )}
      {entries && entries.added_count + entries.removed_count + entries.moved > 0 && (
        <section aria-label="Tracks" className="grid gap-2" data-testid="vault-compare-entries">
          <h4 className="text-sm font-semibold">Tracks</h4>
          <p className="text-sm">
            {beforeLabel}: {plural(entries.before, "track")}; {afterLabel.toLowerCase()}: {plural(entries.after, "track")}.{" "}
            {[
              entries.added_count ? `${entries.added_count.toLocaleString("en-US")} added` : null,
              entries.removed_count ? `${entries.removed_count.toLocaleString("en-US")} removed` : null,
              entries.moved ? `${entries.moved.toLocaleString("en-US")} moved` : null,
            ]
              .filter(Boolean)
              .join(", ")}
            .
          </p>
          <EntryList title="Added" items={entries.added} testId="vault-compare-added" />
          <EntryList title="Removed" items={entries.removed} testId="vault-compare-removed" />
          {entries.truncated && <p className="text-xs text-muted-foreground">Only the first 500 added and the first 500 removed are listed.</p>}
        </section>
      )}
    </div>
  );
}

function CompareDialog({ revision, onClose }: { revision: Revision; onClose: () => void }) {
  const noun = entityNoun(revision.entity_type);
  const [against, setAgainst] = useState<string>("now");
  const others = useQuery({
    queryKey: revisionKeys.options(revision.entity_type, revision.entity_id),
    queryFn: () => revisionsApi.list({ entity_type: revision.entity_type, entity_id: revision.entity_id, limit: 100 }),
  });
  const other = against === "now" ? null : (others.data?.items.find((r) => r.id === against) ?? null);
  // Older first, so "before" and "after" read in time order.
  const [a, b] = other && other.number < revision.number ? [other, revision] : [revision, other];
  const compare = useQuery({ queryKey: revisionKeys.compare(a.id, b?.id ?? null), queryFn: () => revisionsApi.compare(a.id, b?.id ?? null), retry: false });
  const options = [
    { value: "now", label: `The ${noun} now` },
    ...(others.data?.items ?? []).filter((r) => r.id !== revision.id).map((r) => ({ value: r.id, label: `Revision ${r.number}` })),
  ];
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="vault-compare-dialog">
        <DialogHeader>
          <DialogTitle>Compare revision {revision.number}</DialogTitle>
          <DialogDescription>
            {revision.name ? `“${revisionName(revision)}”, ` : ""}
            {revision.summary.charAt(0).toLowerCase() + revision.summary.slice(1)}.
          </DialogDescription>
        </DialogHeader>
        <FormField label="Compare with" className="sm:max-w-xs">
          {(control) => <SelectField {...control} value={against} onValueChange={setAgainst} options={options} />}
        </FormField>
        {compare.isPending ? (
          <LoadingRegion label="Comparing">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : compare.isError ? (
          isEntityDeleted(compare.error) ? (
            <Refusal
              title={`This ${noun} no longer exists`}
              tone="warning"
              action={
                <Button asChild size="sm" variant="outline">
                  <Link href="/vault/recycle-bin">Open the recycle bin</Link>
                </Button>
              }
            >
              <p>It can’t be compared with now. Compare two of its revisions instead, or restore it from the recycle bin first.</p>
            </Refusal>
          ) : (
            <ErrorState error={compare.error} title="Couldn’t compare them" onRetry={() => void compare.refetch()} />
          )
        ) : (
          <CompareView data={compare.data} beforeLabel={`Revision ${a.number}`} afterLabel={b ? `Revision ${b.number}` : "Now"} />
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- restore ---------------------------------------------------------------------------------------------------

/** What a restore did: counts, tracks that can't play (with why), notes, and the way back. */
export function RestoreResultView({
  result,
  onUndo,
  undoing,
}: {
  result: RevisionRestoreResult;
  onUndo?: () => void;
  undoing?: boolean;
}) {
  const noun = entityNoun(result.entity_type);
  const id = result.playlist_id ?? result.entity_id;
  const href = entityHref(result.entity_type, id);
  const unavailable = result.unavailable ?? [];
  const more = (result.unavailable_count ?? unavailable.length) - unavailable.length;
  return (
    <div className="grid gap-3" role="status" data-testid="vault-revision-result">
      <ul className="grid gap-1 text-sm">
        {restoreSummary(result).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {unavailable.length > 0 && (
        <section aria-label="Tracks that won’t play" className="grid gap-1.5 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="vault-revision-unavailable">
          <p className="font-medium">
            {plural(result.unavailable_count ?? unavailable.length, "track")} won’t play. Nothing was downloaded or searched for.
          </p>
          <ul className="grid gap-1">
            {unavailable.map((entry, i) => (
              <li key={entry.entry_id ?? i} className="min-w-0 break-words">
                {entryTitle(entry)} <span className="text-muted-foreground">— {unavailableLabel(entry.reason)}</span>
              </li>
            ))}
          </ul>
          {more > 0 && <p className="text-muted-foreground">and {plural(more, "more track")}</p>}
        </section>
      )}
      {result.notes.length > 0 && (
        <ul className="grid list-disc gap-1 ps-5 text-sm text-muted-foreground" aria-label="Notes">
          {result.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        {href && (
          <Button asChild size="sm" variant="outline">
            <Link href={href}>{result.mode === "duplicate" ? "Open the copy" : `Open the ${noun}`}</Link>
          </Button>
        )}
        {result.undo_revision_id && onUndo && (
          <Button size="sm" variant="outline" onClick={onUndo} disabled={undoing}>
            <Undo2 aria-hidden /> {undoing ? "Undoing…" : "Undo this restore"}
          </Button>
        )}
      </div>
    </div>
  );
}

function RestoreRefusal({ revision, error, onDuplicate, busy }: { revision: Revision; error: unknown; onDuplicate: () => void; busy: boolean }) {
  const noun = entityNoun(revision.entity_type);
  if (isEntityDeleted(error)) {
    const canCopy = restoreModes(revision.entity_type).includes("duplicate");
    return (
      <Refusal
        title={`This ${noun} no longer exists`}
        tone="warning"
        action={
          <>
            <Button asChild size="sm" variant="outline">
              <Link href="/vault/recycle-bin">Open the recycle bin</Link>
            </Button>
            {canCopy && (
              <Button size="sm" onClick={onDuplicate} disabled={busy}>
                Make a new {noun} from it instead
              </Button>
            )}
          </>
        }
      >
        <p>
          Restore it from the recycle bin first, then restore this revision.
          {canCopy ? ` Or make a new private ${noun} from this revision.` : ""}
        </p>
      </Refusal>
    );
  }
  if (isOwnerGone(error)) {
    return (
      <Refusal title="Its owner’s account is gone">
        <p>The {noun}’s owner no longer has an active account, so it can’t be restored.</p>
      </Refusal>
    );
  }
  return (
    <Refusal title="Couldn’t restore it">
      <p>{errorMessage(error, "Nothing was changed.")}</p>
    </Refusal>
  );
}

/** Tracks of the revision that the playlist no longer holds, to choose which to put back. */
function MissingTracks({ revision, chosen, onChange }: { revision: Revision; chosen: Set<string> | null; onChange: (next: Set<string> | null) => void }) {
  const compare = useQuery({ queryKey: revisionKeys.compare(revision.id, null), queryFn: () => revisionsApi.compare(revision.id, null), retry: false });
  if (compare.isPending) {
    return (
      <LoadingRegion label="Finding the missing tracks">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (compare.isError) {
    return isEntityDeleted(compare.error) ? null : <ErrorState error={compare.error} title="Couldn’t find the missing tracks" onRetry={() => void compare.refetch()} />;
  }
  const removed = (compare.data.entries?.removed ?? []).filter((e): e is typeof e & { id: string } => Boolean(e.id));
  if (removed.length === 0) return <p className="text-sm text-muted-foreground">Every track of this revision is still in the playlist.</p>;
  const all = new Set(removed.map((e) => e.id));
  const selected = chosen ?? all;
  const toggle = (entryId: string, on: boolean) => {
    const next = new Set(selected);
    if (on) next.add(entryId);
    else next.delete(entryId);
    onChange(next);
  };
  return (
    <fieldset className="grid gap-2" data-testid="vault-revision-missing">
      <legend className="text-sm font-medium">Tracks to put back</legend>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="ghost" onClick={() => onChange(null)}>
          Select all
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => onChange(new Set())}>
          Select none
        </Button>
      </div>
      <ul className="grid max-h-60 gap-1 overflow-y-auto rounded-lg border p-2">
        {removed.map((entry) => (
          <li key={entry.id} className="flex min-w-0 items-start gap-2 py-0.5 text-sm">
            <Checkbox id={`missing-${entry.id}`} checked={selected.has(entry.id)} onCheckedChange={(v) => toggle(entry.id, v === true)} className="mt-0.5" />
            <Label htmlFor={`missing-${entry.id}`} className="min-w-0 font-normal break-words">
              {entryTitle(entry)}
            </Label>
          </li>
        ))}
      </ul>
      {compare.data.entries?.truncated && <p className="text-xs text-muted-foreground">Only the first 500 are listed. To put back all of them, select all.</p>}
    </fieldset>
  );
}

function RestoreDialog({ revision, onClose, onRestored }: { revision: Revision; onClose: () => void; onRestored?: (result: RevisionRestoreResult) => void }) {
  const queryClient = useQueryClient();
  const modes = restoreModes(revision.entity_type);
  const [mode, setMode] = useState<RevisionRestoreMode>(modes[0]);
  const [choosing, setChoosing] = useState(false);
  const [chosen, setChosen] = useState<Set<string> | null>(null);
  const [result, setResult] = useState<RevisionRestoreResult | null>(null);
  const noun = entityNoun(revision.entity_type);
  const ids = useId();

  const done = (answer: RevisionRestoreResult, message: string) => {
    setResult(answer);
    void queryClient.invalidateQueries({ queryKey: revisionKeys.all });
    onRestored?.(answer);
    toast.success(message);
  };
  const restore = useMutation({
    mutationFn: (as: RevisionRestoreMode) =>
      revisionsApi.restore(revision.id, { mode: as, entry_ids: as === "entries" && choosing && chosen !== null ? [...chosen] : [] }),
    onSuccess: (answer) => done(answer, answer.mode === "duplicate" ? "Copy made" : `Revision ${revision.number} restored`),
  });
  // Restoring the revision kept just before the restore puts back what was there ("replace": the whole state).
  const undo = useMutation({
    mutationFn: (undoId: string) => revisionsApi.restore(undoId, { mode: "replace" }),
    onSuccess: (answer) => done(answer, "Restore undone"),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t undo the restore.")),
  });

  const nothingChosen = mode === "entries" && choosing && chosen !== null && chosen.size === 0;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="vault-revision-restore">
        <DialogHeader>
          <DialogTitle>
            {result ? (result.mode === "duplicate" ? "Copy made" : "Restored") : `Restore revision ${revision.number}`}
          </DialogTitle>
          <DialogDescription>
            {revision.name ? `“${revisionName(revision)}”, ` : `${entityLabel(revision.entity_type)}, `}
            {revision.summary.charAt(0).toLowerCase() + revision.summary.slice(1)}.
          </DialogDescription>
        </DialogHeader>
        {result ? (
          <RestoreResultView result={result} onUndo={result.undo_revision_id ? () => undo.mutate(result.undo_revision_id!) : undefined} undoing={undo.isPending} />
        ) : (
          <div className="grid gap-4">
            {modes.length > 1 ? (
              <fieldset className="grid gap-2">
                <legend className="mb-1 text-sm font-medium">How to restore it</legend>
                <RadioGroup value={mode} onValueChange={(v) => setMode(v as RevisionRestoreMode)} className="grid gap-2">
                  {modes.map((m) => {
                    const text = modeText(revision.entity_type, m);
                    return (
                      <div key={m} className="flex items-start gap-2 rounded-lg border p-3">
                        <RadioGroupItem id={`${ids}-${m}`} value={m} className="mt-0.5" aria-describedby={`${ids}-${m}-hint`} />
                        <div className="grid gap-0.5">
                          <Label htmlFor={`${ids}-${m}`}>{text.label}</Label>
                          <p id={`${ids}-${m}-hint`} className="text-xs text-muted-foreground text-pretty">
                            {text.description}
                          </p>
                        </div>
                      </div>
                    );
                  })}
                </RadioGroup>
              </fieldset>
            ) : (
              <p className="text-sm text-pretty">
                <span className="font-medium">{modeText(revision.entity_type, mode).label}.</span> {modeText(revision.entity_type, mode).description}
              </p>
            )}
            {mode === "entries" && (
              <div className="grid gap-2">
                <div className="flex items-center gap-2">
                  <Checkbox id={`${ids}-choose`} checked={choosing} onCheckedChange={(v) => setChoosing(v === true)} />
                  <Label htmlFor={`${ids}-choose`} className="font-normal">
                    Choose which tracks to put back
                  </Label>
                </div>
                {choosing && <MissingTracks revision={revision} chosen={chosen} onChange={setChosen} />}
              </div>
            )}
            <p className="text-sm text-muted-foreground text-pretty">
              {restoreIsUndoable(mode)
                ? `Sonara keeps the ${noun} as it is now as a revision first, so you can undo this restore.`
                : `The ${noun} itself doesn’t change.`}
            </p>
            {restore.isError && <RestoreRefusal revision={revision} error={restore.error} onDuplicate={() => restore.mutate("duplicate")} busy={restore.isPending} />}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            {result ? "Done" : "Cancel"}
          </Button>
          {!result && (
            <Button onClick={() => restore.mutate(mode)} disabled={restore.isPending || nothingChosen} data-testid="vault-revision-restore-confirm">
              <RotateCcw aria-hidden />
              {restore.isPending ? "Restoring…" : mode === "duplicate" ? "Make the copy" : `Restore revision ${revision.number}`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- the list --------------------------------------------------------------------------------------------------

function RevisionRow({ revision, showEntity, meId, onCompare, onRestore }: { revision: Revision; showEntity: boolean; meId: string | null; onCompare: () => void; onRestore: () => void }) {
  const details = detailsText(revision);
  const by = revision.actor_id && meId && revision.actor_id === meId ? " by you" : "";
  const name = revisionName(revision) || entityLabel(revision.entity_type);
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="vault-revision" data-number={revision.number}>
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2">
        <div className="grid min-w-0 flex-1 basis-60 gap-1">
          <p className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="font-medium break-words">{name}</span>
            <span className="text-xs text-muted-foreground tabular-nums">Revision {revision.number}</span>
            {showEntity && <ToneBadge tone="neutral">{entityLabel(revision.entity_type)}</ToneBadge>}
            {revision.significant && <ToneBadge tone="neutral">Significant</ToneBadge>}
          </p>
          <p className="text-sm text-pretty">{revision.summary}</p>
          <p className="text-xs text-muted-foreground">
            {sourceLabel(revision.source)}
            {by} · <When at={revision.created_at} />
            {details ? ` · ${details}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={onCompare}>
            <ArrowLeftRight aria-hidden /> Compare <span className="sr-only">revision {revision.number} of {name}</span>
          </Button>
          <Button size="sm" variant="outline" onClick={onRestore}>
            <RotateCcw aria-hidden /> Restore… <span className="sr-only">revision {revision.number} of {name}</span>
          </Button>
        </div>
      </div>
    </li>
  );
}

/**
 * Revisions newest first, with compare and restore. With `entityType` and `entityId`: one item's history (the
 * playlist page's History tab); `showEntity` labels each row with its kind (the page across kinds).
 */
export function RevisionList({
  entityType,
  entityId,
  mine = false,
  showEntity = false,
  filtered = false,
  emptyText,
  onRestored,
}: {
  entityType?: string;
  entityId?: string;
  mine?: boolean;
  showEntity?: boolean;
  /** Filters are applied (the empty state says so). */
  filtered?: boolean;
  emptyText?: string;
  onRestored?: (result: RevisionRestoreResult) => void;
}) {
  const user = useCurrentUser();
  const filters: RevisionFilters = { entity_type: entityType || undefined, entity_id: entityId || undefined, mine: mine || undefined, limit: PAGE_SIZE };
  const list = useInfiniteQuery({
    queryKey: revisionKeys.list(filters),
    queryFn: ({ pageParam }) => revisionsApi.list(filters, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const [comparing, setComparing] = useState<Revision | null>(null);
  const [restoring, setRestoring] = useState<Revision | null>(null);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];

  if (list.isPending) {
    return (
      <LoadingRegion label="Loading revisions">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  }
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load the revisions" onRetry={() => void list.refetch()} />;
  if (items.length === 0) {
    return (
      <EmptyState
        icon={History}
        title={filtered ? "No revisions match these filters" : "No revisions yet"}
        description={emptyText ?? (filtered ? "Try another kind, or show everything." : "Sonara keeps a revision before each change to what you set up. Change something, and its earlier state appears here.")}
      />
    );
  }
  return (
    <>
      <ul className="grid gap-2" aria-label="Revisions">
        {items.map((revision) => (
          <RevisionRow
            key={revision.id}
            revision={revision}
            showEntity={showEntity}
            meId={user?.id ?? null}
            onCompare={() => setComparing(revision)}
            onRestore={() => setRestoring(revision)}
          />
        ))}
      </ul>
      <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
      {comparing && <CompareDialog revision={comparing} onClose={() => setComparing(null)} />}
      {restoring && <RestoreDialog revision={restoring} onClose={() => setRestoring(null)} onRestored={onRestored} />}
    </>
  );
}
