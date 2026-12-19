"use client";

/**
 * Sonara Vault (Phase 40), W2: the Recycle Bin page (`/vault/recycle-bin`, `vault.use`). People see their own
 * deleted things; `vault.restore` adds library items (recordings, albums, artists, audio files, tags, genres);
 * `vault.manage` sees everyone's. Each entry says who deleted it and when, when it leaves, which files the bin holds
 * and why one can't come back; albums and artists open onto their recordings. Restore explains a refusal (a name
 * taken since, a missing folder, an unavailable library…) and offers "Restore as a copy" when that works; deleting
 * permanently goes through the preview dialog. Managers also see the deletion records, and everyone the privacy
 * explanation (what recovery points still hold of what they deleted).
 */
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, RotateCcw, Trash2, Trash } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useDeferredValue, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { BIN_ENTITY_TYPES, entityHref, entityLabel, entityNoun, entityPlural, plural } from "@/lib/vault/entities";
import { protectionOperationId, protectionText, runProtected } from "@/lib/vault/protected-action";
import {
  BIN_STATE_FILTER_LABELS,
  BIN_STATE_FILTERS,
  BIN_STATE_LABELS,
  DELETION_KIND_LABELS,
  DELETION_KINDS,
  childrenText,
  deletedByText,
  entryActions,
  expiryText,
  mediaStateLabel,
  recycleApi,
  recycleKeys,
  restoreRefusal,
  resultSummary,
  subjectText,
  type BinEntry,
  type BinFilters,
  type BinState,
  type BinStateFilter,
  type BinViewer,
  type RestoreMode,
} from "@/lib/vault/recycle";
import { formatBytes, formatDate } from "@/lib/utils/format";
import { useBinRetention } from "./bin-note";
import { PurgeDialog } from "./purge-dialog";
import { Fact, OperationLink, ProtectingNote, RecoveryPage, RecoverySection, Refusal, ShowMore, When, useVaultAccess } from "./shared";

const STATE_TONES: Record<BinState, Tone> = { trashed: "neutral", expired: "warning", restored: "good", purged: "bad" };

type Target = Pick<BinEntry, "id" | "label" | "entity_type">;

function useViewer(): BinViewer {
  const user = useCurrentUser();
  const access = useVaultAccess();
  return { id: user?.id ?? "", use: access.use, restore: access.restore, manage: access.manage };
}

/** Restoring one entry: same ids first; a refusal is explained, with "Restore as a copy" when that works. */
function useRestore(entry: Target, onDone?: () => void) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [protecting, setProtecting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const run = async (mode: RestoreMode) => {
    setBusy(true);
    setError(null);
    try {
      const result = await runProtected(({ waitForProtection }) => recycleApi.restore(entry.id, mode, { waitForProtection }), () => setProtecting(true));
      const href = entityHref(entry.entity_type, result.restored_as);
      toast.success(mode === "copy" ? `Restored “${entry.label}” as a copy.` : `Restored “${entry.label}”.`, {
        description: result.notes.length ? result.notes.join(" ") : undefined,
        action: href ? { label: "Open", onClick: () => router.push(href) } : undefined,
      });
      await queryClient.invalidateQueries();
      onDone?.();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
      setProtecting(false);
    }
  };
  return { run, busy, protecting, error, clear: () => setError(null) };
}

function RestoreRefusalBox({ entry, error, onCopy, busy }: { entry: Target; error: unknown; onCopy: () => void; busy: boolean }) {
  const protection = protectionText(error);
  if (protection) {
    return (
      <Refusal title="Nothing was restored" action={<OperationLink operationId={protectionOperationId(error)} />}>
        <p>{protection}</p>
      </Refusal>
    );
  }
  const refusal = restoreRefusal(error, entityNoun(entry.entity_type));
  return (
    <Refusal
      title={refusal?.title ?? "It couldn’t be restored"}
      action={
        refusal?.copyPossible ? (
          <Button size="sm" variant="outline" onClick={onCopy} disabled={busy}>
            Restore as a copy
          </Button>
        ) : undefined
      }
    >
      <p>{refusal?.text ?? errorMessage(error)}</p>
    </Refusal>
  );
}

/** One entry's files, original relationships and (albums, artists) recordings. */
function EntryDetails({ entry, viewer }: { entry: BinEntry; viewer: BinViewer }) {
  const detail = useQuery({ queryKey: recycleKeys.entry(entry.id), queryFn: () => recycleApi.entry(entry.id) });
  if (detail.isPending) {
    return (
      <LoadingRegion label="Loading the entry’s details">
        <ListSkeleton rows={1} />
      </LoadingRegion>
    );
  }
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the details" onRetry={() => void detail.refetch()} />;
  const data = detail.data;
  return (
    <div className="grid gap-3 border-t pt-3">
      {data.media.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-xs font-medium text-muted-foreground">{data.media.length === 1 ? "File" : "Files"}</p>
          <ul className="grid gap-1.5">
            {data.media.map((file, index) => (
              <li key={file.audio_file_id ?? index} className="grid gap-0.5 text-sm">
                <span className="min-w-0 break-words">
                  <span className="font-medium">{file.root ?? "A library"}</span>
                  {file.relative_path ? `: ${file.relative_path}` : ""}
                  {file.size ? <span className="text-muted-foreground"> ({formatBytes(file.size)})</span> : null}
                </span>
                <span className="text-muted-foreground text-pretty">{file.note ?? mediaStateLabel(file.state)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.entries.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-xs font-medium text-muted-foreground">{plural(data.entries.length, "recording")}</p>
          <ul className="grid gap-2">
            {data.entries.map((child) => (
              <ChildRow key={child.id} entry={child} viewer={viewer} />
            ))}
          </ul>
        </div>
      )}
      {data.media.length === 0 && data.entries.length === 0 && <p className="text-sm text-muted-foreground">No files or recordings belong to this entry.</p>}
    </div>
  );
}

/** A recording inside an album or artist entry: its state, and restoring it on its own. */
function ChildRow({ entry, viewer }: { entry: BinEntry; viewer: BinViewer }) {
  const labelId = useId();
  const restore = useRestore(entry);
  const actions = entryActions(entry, viewer);
  return (
    <li className="grid gap-2 rounded-lg bg-muted/40 p-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <span id={labelId} className="min-w-0 font-medium break-words">
            {entry.label}
          </span>
          <span className="text-xs text-muted-foreground">
            {BIN_STATE_LABELS[entry.state]}
            {entry.held_files ? ` · ${plural(entry.held_files, "file")} held` : ""}
            {entry.blocker ? ` · ${entry.blocker}` : ""}
          </span>
        </div>
        {actions.restore && (
          <Button size="sm" variant="outline" onClick={() => void restore.run("same_ids")} disabled={restore.busy} aria-describedby={labelId}>
            <RotateCcw aria-hidden /> {restore.busy ? "Restoring…" : "Restore"}
          </Button>
        )}
      </div>
      <ProtectingNote active={restore.protecting} />
      {restore.error !== null && <RestoreRefusalBox entry={entry} error={restore.error} busy={restore.busy} onCopy={() => void restore.run("copy")} />}
    </li>
  );
}

function EntryRow({
  entry,
  viewer,
  selected,
  onSelect,
  onPurge,
}: {
  entry: BinEntry;
  viewer: BinViewer;
  selected: boolean;
  onSelect: (selected: boolean) => void;
  onPurge: () => void;
}) {
  const labelId = useId();
  const [open, setOpen] = useState(false);
  const restore = useRestore(entry);
  const actions = entryActions(entry, viewer);
  const selectable = actions.restore || actions.purge;
  const expiry = expiryText(entry, new Date(), formatDate);
  const children = childrenText(entry.children);
  const group = entry.entity_type === "album" || entry.entity_type === "artist";
  const href = entry.state === "restored" ? entityHref(entry.entity_type, entry.entity_id) : null;
  return (
    <li className="grid gap-3 rounded-xl border p-3" data-testid="vault-bin-entry">
      <div className="flex flex-wrap items-start gap-3">
        {selectable && (
          <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select ${entry.label}`} className="mt-1" />
        )}
        <div className="grid min-w-0 flex-1 basis-52 gap-1">
          <div className="flex flex-wrap items-center gap-2">
            {href ? (
              <Link id={labelId} href={href} className="min-w-0 font-medium break-words underline-offset-4 hover:underline">
                {entry.label}
              </Link>
            ) : (
              <span id={labelId} className="min-w-0 font-medium break-words">
                {entry.label}
              </span>
            )}
            <ToneBadge tone="neutral">{entityLabel(entry.entity_type)}</ToneBadge>
            <ToneBadge tone={STATE_TONES[entry.state]}>{BIN_STATE_LABELS[entry.state]}</ToneBadge>
          </div>
          <p className="text-sm text-muted-foreground">
            {deletedByText(entry, viewer.id)} <When at={entry.deleted_at} />
            {entry.owner && entry.owner_id !== viewer.id && entry.personal ? ` · Owned by ${entry.owner}` : ""}
            {expiry ? ` · ${expiry}` : ""}
          </p>
          {entry.reason && <p className="text-sm text-pretty">“{entry.reason}”</p>}
          {(entry.files > 0 || children) && (
            <p className="text-sm text-muted-foreground">
              {children}
              {children && entry.files > 0 ? " · " : ""}
              {entry.files > 0 ? `${plural(entry.files, "file")}, ${entry.held_files.toLocaleString("en-US")} held in the recycle bin folder` : ""}
            </p>
          )}
          {entry.blocker && isOpen(entry.state) && <p className="text-sm text-pretty">{entry.blocker}</p>}
          {entry.state === "restored" && <When at={entry.restored_at} prefix="Restored" />}
          {entry.state === "purged" && <When at={entry.purged_at} prefix="Deleted permanently" />}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions.restore && (
            <Button size="sm" variant="outline" onClick={() => void restore.run("same_ids")} disabled={restore.busy} aria-describedby={labelId}>
              <RotateCcw aria-hidden /> {restore.busy ? "Restoring…" : "Restore"}
            </Button>
          )}
          {!actions.restore && actions.restoreCopy && (
            <Button size="sm" variant="outline" onClick={() => void restore.run("copy")} disabled={restore.busy} aria-describedby={labelId}>
              <RotateCcw aria-hidden /> Restore as a copy
            </Button>
          )}
          {actions.purge && (
            <Button size="sm" variant="outline" onClick={onPurge} aria-describedby={labelId}>
              <Trash2 aria-hidden /> Delete permanently
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-describedby={labelId}>
            {open ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />} {group ? "Recordings and files" : "Details"}
          </Button>
        </div>
      </div>
      <ProtectingNote active={restore.protecting} />
      {restore.error !== null && <RestoreRefusalBox entry={entry} error={restore.error} busy={restore.busy} onCopy={() => void restore.run("copy")} />}
      {open && <EntryDetails entry={entry} viewer={viewer} />}
    </li>
  );
}

/** A bulk restore's refusal for one entry, explained like a single restore's (a copy needs restoring it alone). */
function bulkRestoreText(error: string | null, reason: string | null): string {
  if (reason === "conflict") return `${error ?? "Something else took its place."} Restore it on its own to restore it as a copy.`;
  const refusal = reason ? restoreRefusal(new ApiError({ status: 409, code: "conflict", message: error ?? "", details: { reason } })) : null;
  return refusal?.text || error || "It couldn’t be restored.";
}

function isOpen(state: BinState): boolean {
  return state === "trashed" || state === "expired";
}

function BinList() {
  const queryClient = useQueryClient();
  const viewer = useViewer();
  const [type, setType] = useState<string>("any");
  const [state, setState] = useState<BinStateFilter>("open");
  const [search, setSearch] = useState("");
  const q = useDeferredValue(search.trim());
  const filters: BinFilters = { entity_type: type === "any" ? undefined : type, state, q: q || undefined, limit: 50 };
  const list = useInfiniteQuery({
    queryKey: recycleKeys.list(filters),
    queryFn: ({ pageParam }) => recycleApi.list(filters, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [purging, setPurging] = useState<Target[]>([]);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkFailures, setBulkFailures] = useState<{ label: string; error: string }[]>([]);

  const chosen = items.filter((e) => selected.has(e.id));
  const canBulkRestore = chosen.length > 0 && chosen.every((e) => entryActions(e, viewer).restore);
  const canBulkPurge = chosen.length > 0 && chosen.length <= 200 && chosen.every((e) => entryActions(e, viewer).purge);

  const change = (apply: () => void) => {
    apply();
    setSelected(new Set());
    setBulkFailures([]);
  };

  const select = (id: string, on: boolean) =>
    setSelected((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  const restoreSelected = async () => {
    setBulkBusy(true);
    setBulkFailures([]);
    try {
      const labels = new Map(chosen.map((e) => [e.id, e.label]));
      const answer = await recycleApi.restoreMany(chosen.map((e) => e.id));
      const ok = answer.results.filter((r) => r.ok);
      const bad = answer.results.filter((r) => !r.ok);
      toast.success(resultSummary(ok.length, bad.length, "restored"));
      setBulkFailures(bad.map((r) => ({ label: labels.get(r.entry_id) ?? "An entry", error: bulkRestoreText(r.error, r.reason) })));
      setSelected(new Set(bad.map((r) => r.entry_id)));
      await queryClient.invalidateQueries();
    } catch (error) {
      toast.error("Couldn’t restore them", { description: errorMessage(error) });
    } finally {
      setBulkBusy(false);
    }
  };

  const typeOptions = [{ value: "any", label: "All types" }, ...BIN_ENTITY_TYPES.map((t) => ({ value: t, label: entityPlural(t) }))];
  const stateOptions = BIN_STATE_FILTERS.map((s) => ({ value: s, label: BIN_STATE_FILTER_LABELS[s] }));
  const filtered = type !== "any" || state !== "open" || q !== "";

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Type" className="w-full sm:w-52">
          {(control) => <SelectField {...control} value={type} onValueChange={(v) => change(() => setType(v))} options={typeOptions} />}
        </FormField>
        <FormField label="State" className="w-full sm:w-60">
          {(control) => <SelectField {...control} value={state} onValueChange={(v) => change(() => setState(v))} options={stateOptions} />}
        </FormField>
        <FormField label="Search" className="w-full sm:w-64">
          {(control) => <Input {...control} type="search" value={search} onChange={(e) => change(() => setSearch(e.target.value))} placeholder="Name" maxLength={200} />}
        </FormField>
      </div>

      {chosen.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-muted/40 p-2" role="region" aria-label="Selected entries">
          <span className="px-1 text-sm font-medium">{plural(chosen.length, "entry", "entries")} selected</span>
          <Button size="sm" variant="outline" onClick={() => void restoreSelected()} disabled={!canBulkRestore || bulkBusy}>
            <RotateCcw aria-hidden /> {bulkBusy ? "Restoring…" : "Restore selected"}
          </Button>
          <Button size="sm" variant="outline" onClick={() => setPurging(chosen)} disabled={!canBulkPurge || bulkBusy}>
            <Trash2 aria-hidden /> Delete selected permanently
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
            Clear selection
          </Button>
          {(!canBulkRestore || !canBulkPurge) && (
            <span className="basis-full px-1 text-xs text-muted-foreground">
              {!canBulkRestore && !canBulkPurge
                ? "Some selected entries can’t be restored or deleted by you."
                : !canBulkRestore
                  ? "Some selected entries can’t be restored, so restoring them together is off."
                  : chosen.length > 200
                    ? "Up to 200 entries can be deleted permanently at once."
                    : "Some selected entries can only be deleted permanently by a Vault manager."}
            </span>
          )}
        </div>
      )}
      {bulkFailures.length > 0 && (
        <Refusal title={`${plural(bulkFailures.length, "entry", "entries")} couldn’t be restored`}>
          <ul className="list-disc ps-5">
            {bulkFailures.map((f) => (
              <li key={f.label + f.error}>
                {f.label}: {f.error}
              </li>
            ))}
          </ul>
        </Refusal>
      )}

      {list.isPending ? (
        <LoadingRegion label="Loading the recycle bin">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the recycle bin" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Trash}
          title={filtered ? "Nothing matches these filters" : "The recycle bin is empty"}
          description={filtered ? "Try another type or state, or clear the search." : "Things you delete in Sonara wait here before they’re gone for good."}
        />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Recycle bin entries">
            {items.map((entry) => (
              <EntryRow key={entry.id} entry={entry} viewer={viewer} selected={selected.has(entry.id)} onSelect={(on) => select(entry.id, on)} onPurge={() => setPurging([entry])} />
            ))}
          </ul>
          <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}

      <PurgeDialog
        entries={purging}
        open={purging.length > 0}
        onOpenChange={(next) => {
          if (!next) setPurging([]);
        }}
        onPurged={(ids) =>
          setSelected((current) => {
            const next = new Set(current);
            for (const id of ids) next.delete(id);
            return next;
          })
        }
      />
    </div>
  );
}

function DeletionRecords() {
  const [kind, setKind] = useState<string>("any");
  const records = useInfiniteQuery({
    queryKey: recycleKeys.records(kind === "any" ? null : kind),
    queryFn: ({ pageParam }) => recycleApi.deletionRecords(kind === "any" ? null : kind, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = records.data?.pages.flatMap((p) => p.items) ?? [];
  const options = [{ value: "any", label: "All kinds" }, ...DELETION_KINDS.map((k) => ({ value: k, label: DELETION_KIND_LABELS[k] }))];
  return (
    <RecoverySection
      id="vault-deletion-records"
      title="Deletion records"
      description="Every permanent deletion is recorded with ids, scopes and paths inside libraries only, and applied again after every restore, so nothing deleted comes back from a backup."
    >
      <FormField label="Kind" className="w-full sm:w-64">
        {(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={options} />}
      </FormField>
      {records.isPending ? (
        <LoadingRegion label="Loading deletion records">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : records.isError ? (
        <ErrorState error={records.error} title="Couldn’t load the deletion records" onRetry={() => void records.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState title="No deletion records" description={kind === "any" ? "Nothing has been deleted permanently yet." : "None of this kind."} />
      ) : (
        <>
          <ul className="grid gap-2" data-testid="vault-deletion-records">
            {items.map((record) => (
              <li key={record.id} className="grid gap-0.5 rounded-lg border p-2 text-sm">
                <span className="flex flex-wrap items-center gap-x-2">
                  <span className="font-medium">{DELETION_KIND_LABELS[record.kind as keyof typeof DELETION_KIND_LABELS] ?? record.kind}</span>
                  <span className="text-muted-foreground">
                    <When at={record.created_at} />
                  </span>
                </span>
                <span className="min-w-0 break-words">{subjectText(record)}</span>
                <span className="text-xs text-muted-foreground">
                  {record.reason === "expired" ? "It expired" : record.reason ? `Reason: ${record.reason}` : "No reason given"}
                  {record.mirrored_at ? " · Written to every backup destination" : " · Not written to every backup destination yet"}
                </span>
              </li>
            ))}
          </ul>
          <ShowMore hasMore={records.hasNextPage} loading={records.isFetchingNextPage} onLoad={() => void records.fetchNextPage()} />
        </>
      )}
    </RecoverySection>
  );
}

const PRIVACY_KIND: Record<string, string> = {
  listening_history: "Listening history",
  listening_selection: "Chosen plays",
  insights_data: "Insights data",
  watch_data: "Watch data",
  timemachine_data: "Time Machine data",
  blend_membership: "Your part of a Blend",
  user: "Account",
};

function Privacy() {
  const privacy = useQuery({ queryKey: recycleKeys.privacy(null), queryFn: () => recycleApi.privacy(null) });
  return (
    <RecoverySection
      id="vault-privacy"
      title="Your data in backups"
      description="What recovery points still hold of what you deleted, and what deleting more would leave in them."
    >
      {privacy.isPending ? (
        <LoadingRegion label="Loading what backups hold">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : privacy.isError ? (
        <ErrorState error={privacy.error} title="Couldn’t load what backups hold" onRetry={() => void privacy.refetch()} />
      ) : (
        <div className="grid gap-3" data-testid="vault-privacy">
          {privacy.data.deletions.length > 0 && (
            <ul className="grid gap-2">
              {privacy.data.deletions.map((deletion) => (
                <li key={deletion.id} className="grid gap-0.5 rounded-lg border p-2 text-sm">
                  <span className="font-medium">
                    {PRIVACY_KIND[deletion.kind] ?? deletion.kind} deleted <When at={deletion.created_at} />
                  </span>
                  <span className="text-muted-foreground text-pretty">{deletion.text}</span>
                </li>
              ))}
            </ul>
          )}
          <dl className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <Fact term="Deleting your listening history">
              <span className="font-normal text-pretty">{privacy.data.history_deletion}</span>
            </Fact>
            {privacy.data.insights_deletion && (
              <Fact term="Deleting your Insights data">
                <span className="font-normal text-pretty">{privacy.data.insights_deletion}</span>
              </Fact>
            )}
            <Fact term="Deleting your Watch data">
              <span className="font-normal text-pretty">{privacy.data.watch_deletion}</span>
            </Fact>
            {privacy.data.timemachine_deletion && (
              <Fact term="Deleting your Time Machine data">
                <span className="font-normal text-pretty">{privacy.data.timemachine_deletion}</span>
              </Fact>
            )}
            {privacy.data.blend_deletion && (
              <Fact term="Leaving a Blend">
                <span className="font-normal text-pretty">{privacy.data.blend_deletion}</span>
              </Fact>
            )}
            <Fact term="Deleting your account">
              <span className="font-normal text-pretty">{privacy.data.account_deletion}</span>
            </Fact>
          </dl>
          {privacy.data.downloaded_files && <p className="text-sm text-muted-foreground text-pretty">{privacy.data.downloaded_files}</p>}
          {privacy.data.reapplied && <p className="text-sm text-muted-foreground">Restores apply these deletions again, so what you deleted never comes back from a backup.</p>}
        </div>
      )}
    </RecoverySection>
  );
}

export function RecycleBin() {
  const access = useVaultAccess();
  const retention = useBinRetention();
  const days = retention ? plural(retention.days, "day") : null;
  return (
    <RecoveryPage
      title="Recycle bin"
      permission="vault.use"
      testId="vault-recycle-bin"
      description={
        days
          ? `What’s deleted in Sonara waits here. Your own things stay for ${days}, then they’re deleted permanently; library items expire after ${days} but stay restorable until someone deletes them permanently.`
          : "What’s deleted in Sonara waits here until it’s deleted permanently."
      }
    >
      <BinList />
      {access.manage && <DeletionRecords />}
      <Privacy />
    </RecoveryPage>
  );
}

