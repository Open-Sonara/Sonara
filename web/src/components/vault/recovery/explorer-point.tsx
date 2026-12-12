"use client";

/**
 * Sonara Vault (Phase 40), W2: one recovery point in the Explorer. Its contents per kind (search, deleted ones or
 * not, paging), one entity as the point recorded it (a recording's files, a playlist's entries and whether the point
 * holds them), what was deleted since, its settings (Vault managers) and the protected operations around it.
 * Things selected here go to a restore preview. While the point's index is being read the page says so, follows the
 * job, and loads when it's done. Everything shown comes from the API; current permissions apply there.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArchiveRestore, FileAudio, FolderSearch, Info } from "lucide-react";
import Link from "next/link";
import { useDeferredValue, useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { entityLabel, plural } from "@/lib/vault/entities";
import {
  EXPLORER_KINDS,
  KIND_LABELS,
  explorerApi,
  explorerKeys,
  isPreparing,
  itemDetails,
  kindVisible,
  operationKindLabel,
  pointKindLabel,
  restoreBlock,
  restoreType,
  type ConfigurationSection,
  type ContentsQuery,
  type DeletedSection,
  type ExplorerFile,
  type ExplorerItem,
  type ExplorerListKind,
  type ExplorerPoint,
  type OperationsSection,
  type RestoreViewer,
} from "@/lib/vault/explorer";
import { DELETION_KIND_LABELS } from "@/lib/vault/recycle";
import { formatBytes, formatDateTime, formatDuration } from "@/lib/utils/format";
import { RestoreStartDialog, type Selected } from "./restore-start-dialog";
import { Fact, JobProgress, RecoverySection, ShowMore, When, useVaultAccess } from "./shared";

const LIST_KINDS: ExplorerListKind[] = [...EXPLORER_KINDS, "media"];
const MAX_SELECTED = 500;

function isFile(row: ExplorerItem | ExplorerFile): row is ExplorerFile {
  return !("kind" in row);
}

function useRestoreViewer(): RestoreViewer {
  const user = useCurrentUser();
  const access = useVaultAccess();
  return { id: user?.id ?? "", restore: access.restore, manage: access.manage };
}

/** The point's name and facts, above its contents. */
export function PointFacts({ point }: { point: ExplorerPoint }) {
  return (
    <dl className="grid grid-cols-2 gap-3 rounded-xl border p-3 sm:grid-cols-4" data-testid="vault-explorer-point">
      <Fact term="Kind">{pointKindLabel(point.kind)}</Fact>
      <Fact term="Made">{formatDateTime(point.created_at)}</Fact>
      <Fact term="Holds">{point.categories.length ? point.categories.map((c) => c.replace(/_/g, " ")).join(", ") : "Not recorded"}</Fact>
      <Fact term="State">{point.status === "partial" ? "Partly stored" : "Complete"}</Fact>
      {point.note && (
        <div className="col-span-full">
          <Fact term="Note">
            <span className="font-normal">{point.note}</span>
          </Fact>
        </div>
      )}
    </dl>
  );
}

// --- one entity ------------------------------------------------------------------------------------------------

const HIDDEN_KEYS = new Set(["entries", "id"]);

/** Scalar fields of the catalog record (paths other than inside a library are never shown). */
function recordFields(data: Record<string, unknown>): [string, string][] {
  const out: [string, string][] = [];
  for (const [key, value] of Object.entries(data)) {
    if (HIDDEN_KEYS.has(key) || (key.endsWith("path") && key !== "relative_path")) continue;
    if (value === null || value === undefined || value === "") continue;
    if (typeof value === "string" || typeof value === "number") out.push([key, String(value)]);
    else if (typeof value === "boolean") out.push([key, value ? "Yes" : "No"]);
    else if (Array.isArray(value) && value.every((v) => typeof v === "string" || typeof v === "number")) out.push([key, value.join(", ")]);
  }
  return out.slice(0, 40);
}

function fieldName(key: string): string {
  const words = key.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function entryTitle(entry: Record<string, unknown>): string {
  for (const key of ["title", "track_title", "name"]) {
    const value = entry[key];
    if (typeof value === "string" && value) return value;
  }
  return "A recording";
}

function EntityDialog({ pointId, item, onClose }: { pointId: string; item: ExplorerItem; onClose: () => void }) {
  const detail = useQuery({
    queryKey: explorerKeys.entity(pointId, item.kind, item.id),
    queryFn: () => explorerApi.entity(pointId, item.kind, item.id),
    refetchInterval: (query) => (isPreparing(query.state.data) ? 5000 : false),
  });
  const data = detail.data && !isPreparing(detail.data) ? detail.data : null;
  const entries = data && Array.isArray(data.data.entries) ? (data.data.entries as Record<string, unknown>[]) : [];
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="vault-explorer-entity">
        <DialogHeader>
          <DialogTitle className="break-words">{item.name || "Untitled"}</DialogTitle>
          <DialogDescription>
            {KIND_LABELS[item.kind]} as this recovery point recorded it{item.deleted ? " (it was already deleted then)" : ""}.
          </DialogDescription>
        </DialogHeader>
        {detail.isPending ? (
          <LoadingRegion label="Loading what the point recorded">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load it" onRetry={() => void detail.refetch()} />
        ) : isPreparing(detail.data) ? (
          <JobProgress jobId={detail.data.job_id} label="Reading this recovery point" message={detail.data.message} />
        ) : data ? (
          <div className="grid gap-4">
            <dl className="grid gap-3 sm:grid-cols-2">
              {recordFields(data.data).map(([key, value]) => (
                <Fact key={key} term={fieldName(key)}>
                  <span className="font-normal">{value}</span>
                </Fact>
              ))}
            </dl>
            {item.kind === "tracks" && (
              <RecoverySection id="vault-explorer-entity-files" title="Files in this point">
                {data.media && data.media.length > 0 ? (
                  <ul className="grid gap-2">
                    {data.media.map((file) => (
                      <li key={file.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border p-2 text-sm">
                        <FileAudio className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        <span className="min-w-0 flex-1 basis-40 break-words">{file.relative_path ?? file.file_name ?? "A file"}</span>
                        {typeof file.size === "number" && <span className="text-muted-foreground tabular-nums">{formatBytes(file.size)}</span>}
                        {file.state && <ToneBadge tone={file.state === "stored" || file.state === "verified" ? "good" : "warning"}>{file.state.replace(/_/g, " ")}</ToneBadge>}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm text-muted-foreground">This recovery point holds no audio file for it.</p>
                )}
              </RecoverySection>
            )}
            {item.kind === "playlists" && (
              <RecoverySection id="vault-explorer-entity-entries" title={`Entries (${entries.length.toLocaleString("en-US")})`}>
                {entries.length > 0 ? (
                  <ol className="grid gap-1" data-testid="vault-explorer-entries">
                    {entries.slice(0, 200).map((entry, index) => (
                      <li key={`${String(entry.track_id ?? entry.track ?? index)}-${index}`} className="flex flex-wrap items-center gap-2 rounded-lg border px-2 py-1.5 text-sm">
                        <span className="w-8 shrink-0 text-end text-muted-foreground tabular-nums">{index + 1}</span>
                        <span className="min-w-0 flex-1 break-words">{entryTitle(entry)}</span>
                        {entry.in_point === false && <ToneBadge tone="warning">Not in this point</ToneBadge>}
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="text-sm text-muted-foreground">The playlist was empty.</p>
                )}
                {entries.length > 200 && <p className="text-xs text-muted-foreground">The first 200 entries are shown.</p>}
              </RecoverySection>
            )}
          </div>
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- contents --------------------------------------------------------------------------------------------------

function selectionKey(item: { type: string; id: string }): string {
  return `${item.type}:${item.id}`;
}

function ItemRow({
  item,
  viewer,
  selected,
  onSelect,
  onOpen,
}: {
  item: ExplorerItem;
  viewer: RestoreViewer;
  selected: boolean;
  onSelect: (on: boolean) => void;
  onOpen: () => void;
}) {
  const block = restoreBlock(item, viewer);
  const details = itemDetails(item);
  const name = item.name || "Untitled";
  return (
    <li className="flex flex-wrap items-start gap-3 rounded-xl border p-3" data-testid="vault-explorer-item">
      <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} disabled={block !== null} aria-label={`Select ${name}`} className="mt-1" />
      <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium break-words">{name}</span>
          {item.deleted && <ToneBadge tone="warning">Deleted then</ToneBadge>}
          {typeof item.duration_ms === "number" && <span className="text-xs text-muted-foreground tabular-nums">{formatDuration(item.duration_ms / 1000)}</span>}
        </span>
        {details && <span className="text-sm text-muted-foreground break-words">{details}</span>}
        {block && <span className="text-xs text-muted-foreground">{block}</span>}
      </div>
      <Button size="sm" variant="outline" onClick={onOpen}>
        <Info aria-hidden /> Details
      </Button>
    </li>
  );
}

function FileRow({ file, viewer, selected, onSelect }: { file: ExplorerFile; viewer: RestoreViewer; selected: boolean; onSelect: (on: boolean) => void }) {
  const restorable = file.type === "audio" && (viewer.restore || viewer.manage);
  const name = file.relative_path ?? file.file_name ?? "A file";
  return (
    <li className="flex flex-wrap items-start gap-3 rounded-xl border p-3" data-testid="vault-explorer-file">
      <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} disabled={!restorable} aria-label={`Select ${name}`} className="mt-1" />
      <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
        <span className="font-medium break-words">{name}</span>
        <span className="text-sm text-muted-foreground">
          {[file.track_name, file.type === "audio" ? "Audio" : file.type, typeof file.size === "number" ? formatBytes(file.size) : null, file.state ? file.state.replace(/_/g, " ") : null].filter(Boolean).join(" · ")}
        </span>
        {!restorable && file.type !== "audio" && <span className="text-xs text-muted-foreground">Only audio files are restored on their own; other files come back with what they belong to.</span>}
      </div>
    </li>
  );
}

function Contents({ point, counts, hasCatalog }: { point: ExplorerPoint; counts: Partial<Record<ExplorerListKind, number>>; hasCatalog: boolean }) {
  const access = useVaultAccess();
  const viewer = useRestoreViewer();
  // Without a catalog only the files can be listed.
  const kinds = LIST_KINDS.filter((k) => kindVisible(k, access) && counts[k] !== undefined && (hasCatalog || k === "media"));
  const firstKind = kinds.find((k) => (counts[k] ?? 0) > 0) ?? kinds[0] ?? "tracks";
  const [kind, setKind] = useState<ExplorerListKind>(firstKind);
  const [search, setSearch] = useState("");
  const [includeDeleted, setIncludeDeleted] = useState(true);
  const [selected, setSelected] = useState<Map<string, Selected>>(new Map());
  const [opened, setOpened] = useState<ExplorerItem | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const q = useDeferredValue(search.trim());
  const deletedId = useId();
  const query: ContentsQuery = { kind, q: q || undefined, include_deleted: includeDeleted };
  const list = useInfiniteQuery({
    queryKey: explorerKeys.contents(point.id, query),
    queryFn: ({ pageParam }) => explorerApi.contents(point.id, query, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => (last.state === "ready" ? (last.next_cursor ?? undefined) : undefined),
    enabled: kinds.length > 0,
    refetchInterval: (state) => (state.state.data?.pages.some((p) => isPreparing(p)) ? 5000 : false),
  });
  const first = list.data?.pages[0];
  const rows = list.data?.pages.flatMap((p) => (p.state === "ready" ? p.items : [])) ?? [];
  const options = kinds.map((k) => ({ value: k, label: `${KIND_LABELS[k]} (${(counts[k] ?? 0).toLocaleString("en-US")})` }));
  const select = (entry: Selected, on: boolean) =>
    setSelected((current) => {
      const next = new Map(current);
      if (on && next.size < MAX_SELECTED) next.set(selectionKey(entry), entry);
      else next.delete(selectionKey(entry));
      return next;
    });
  const chosen = [...selected.values()];

  if (kinds.length === 0) {
    return (
      <EmptyState
        icon={FolderSearch}
        title="This point holds no library catalog"
        description="Its contents can’t be listed. Points that hold the database or the catalog can be browsed; this one may still hold files or settings."
      />
    );
  }

  return (
    <div className="grid gap-4">
      <div className="grid gap-3 sm:grid-cols-[minmax(0,16rem)_minmax(0,1fr)] sm:items-end">
        <FormField label="Show">{(control) => <SelectField {...control} value={kind} onValueChange={(v) => setKind(v)} options={options} />}</FormField>
        <FormField label="Search">{(control) => <Input {...control} type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Name, title or artist" />}</FormField>
      </div>
      {kind !== "media" && (
        <div className="flex items-center gap-2">
          <Switch id={deletedId} checked={includeDeleted} onCheckedChange={setIncludeDeleted} />
          <Label htmlFor={deletedId} className="font-normal">
            Include what was already deleted when the point was made
          </Label>
        </div>
      )}

      {chosen.length > 0 && (
        <div className="sticky top-2 z-10 flex flex-wrap items-center gap-2 rounded-xl border bg-background/95 p-2 shadow-sm backdrop-blur" data-testid="vault-explorer-selection">
          <span className="px-1 text-sm font-medium">{plural(chosen.length, "item")} selected</span>
          <Button size="sm" onClick={() => setPreviewing(true)}>
            <ArchiveRestore aria-hidden /> Preview restore…
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Map())}>
            Clear selection
          </Button>
          {chosen.length >= MAX_SELECTED && <span className="basis-full px-1 text-xs text-muted-foreground">A restore takes up to 500 items.</span>}
        </div>
      )}

      {list.isPending ? (
        <LoadingRegion label={`Loading ${KIND_LABELS[kind].toLowerCase()}`}>
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} title={`Couldn’t load the ${KIND_LABELS[kind].toLowerCase()}`} onRetry={() => void list.refetch()} />
      ) : first && isPreparing(first) ? (
        <JobProgress jobId={first.job_id} label="Reading this recovery point" message={first.message} />
      ) : rows.length === 0 ? (
        <EmptyState title={q ? "Nothing matches this search" : `No ${KIND_LABELS[kind].toLowerCase()} in this point`} description={q ? "Try other words." : undefined} />
      ) : (
        <>
          <ul className="grid gap-2" aria-label={KIND_LABELS[kind]}>
            {rows.map((row) => {
              if (isFile(row)) {
                const entry: Selected = { type: "audio_file", id: row.id, label: row.relative_path ?? row.file_name ?? "A file" };
                return <FileRow key={`file:${row.id}`} file={row} viewer={viewer} selected={selected.has(selectionKey(entry))} onSelect={(on) => select(entry, on)} />;
              }
              const type = restoreType(row);
              const entry: Selected = { type: type ?? row.kind, id: row.id, label: row.name };
              return <ItemRow key={`${row.kind}:${row.id}`} item={row} viewer={viewer} selected={type !== null && selected.has(selectionKey(entry))} onSelect={(on) => select(entry, on)} onOpen={() => setOpened(row)} />;
            })}
          </ul>
          <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}
      {opened && <EntityDialog pointId={point.id} item={opened} onClose={() => setOpened(null)} />}
      <RestoreStartDialog open={previewing} onOpenChange={setPreviewing} pointId={point.id} items={chosen} canIncludeTracks={access.restore || access.manage} />
    </div>
  );
}

// --- sections --------------------------------------------------------------------------------------------------

function DeletedSince({ pointId }: { pointId: string }) {
  const section = useQuery({ queryKey: explorerKeys.section(pointId, "deleted"), queryFn: () => explorerApi.section<DeletedSection>(pointId, "deleted") });
  if (section.isPending)
    return (
      <LoadingRegion label="Loading what was deleted since">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (section.isError) return <ErrorState error={section.error} title="Couldn’t load what was deleted since" onRetry={() => void section.refetch()} />;
  const data = section.data as DeletedSection;
  const records = Object.entries(data.deletion_records ?? {}).filter(([, n]) => n > 0);
  return (
    <div className="grid gap-4" data-testid="vault-explorer-deleted">
      {data.recycle_bin.length === 0 ? (
        <EmptyState title="Nothing in the recycle bin since this point" description="Things deleted after the point was made, and still in the recycle bin, appear here." />
      ) : (
        <ul className="grid gap-2" aria-label="In the recycle bin since this point">
          {data.recycle_bin.map((entry) => (
              <li key={entry.id} className="grid gap-0.5 rounded-xl border p-3 text-sm">
                <span className="flex flex-wrap items-center gap-2">
                  <span className="font-medium break-words">{entry.label}</span>
                  <span className="text-muted-foreground">{entityLabel(entry.entity_type)}</span>
                  {!entry.restorable && <ToneBadge tone="warning">Can’t be restored from the bin</ToneBadge>}
                </span>
                <span className="text-muted-foreground">
                  Deleted <When at={entry.deleted_at} />
                  {entry.expires_at && (
                    <>
                      {" "}
                      · leaves the bin <When at={entry.expires_at} />
                    </>
                  )}
                </span>
              </li>
          ))}
        </ul>
      )}
      {data.recycle_bin.length > 0 && (
        <p className="text-sm text-muted-foreground">
          These are still in the{" "}
          <Link href="/vault/recycle-bin" className="underline underline-offset-3">
            recycle bin
          </Link>
          , where they’re restored as they were when deleted.
        </p>
      )}
      {data.deletion_records !== undefined && (
        <RecoverySection
          id="vault-explorer-deletion-records"
          title="Deleted permanently since this point"
          description="Restores from this point apply these deletions again, so none of it comes back."
        >
          {records.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing was deleted permanently since this point.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {records.map(([kind, count]) => (
                <li key={kind}>
                  {DELETION_KIND_LABELS[kind as keyof typeof DELETION_KIND_LABELS] ?? kind.replace(/_/g, " ")}: {count.toLocaleString("en-US")}
                </li>
              ))}
            </ul>
          )}
        </RecoverySection>
      )}
    </div>
  );
}

function valueText(value: unknown): string {
  if (value === null || value === undefined) return "Not set";
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function Configuration({ pointId }: { pointId: string }) {
  const section = useQuery({ queryKey: explorerKeys.section(pointId, "configuration"), queryFn: () => explorerApi.section<ConfigurationSection>(pointId, "configuration") });
  if (section.isPending)
    return (
      <LoadingRegion label="Loading the point’s settings">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (section.isError) return <ErrorState error={section.error} title="Couldn’t load the point’s settings" onRetry={() => void section.refetch()} />;
  const data = section.data as ConfigurationSection;
  if (!data.available) return <EmptyState title="This point holds no settings" description="Points that hold the configuration show its settings groups here." />;
  return (
    <div className="grid gap-2" data-testid="vault-explorer-configuration">
      <p className="text-sm text-muted-foreground">Secrets are never shown. To bring a group back, select it under Contents → Settings and preview the restore.</p>
      {data.groups.map((group) => {
        const entries = group.values && typeof group.values === "object" && !Array.isArray(group.values) ? Object.entries(group.values as Record<string, unknown>) : [];
        return (
          <details key={group.name} className="rounded-xl border p-3">
            <summary className="cursor-pointer text-sm font-medium">
              {fieldName(group.name)} <span className="font-normal text-muted-foreground">({plural(entries.length, "value")})</span>
            </summary>
            {entries.length > 0 ? (
              <dl className="mt-3 grid gap-2 sm:grid-cols-2">
                {entries.map(([key, value]) => (
                  <Fact key={key} term={fieldName(key)}>
                    <span className="font-normal break-all">{valueText(value)}</span>
                  </Fact>
                ))}
              </dl>
            ) : (
              <p className="mt-2 text-sm text-muted-foreground">{valueText(group.values)}</p>
            )}
          </details>
        );
      })}
    </div>
  );
}

function Operations({ pointId }: { pointId: string }) {
  const section = useQuery({ queryKey: explorerKeys.section(pointId, "operations"), queryFn: () => explorerApi.section<OperationsSection>(pointId, "operations") });
  if (section.isPending)
    return (
      <LoadingRegion label="Loading protected operations">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (section.isError) return <ErrorState error={section.error} title="Couldn’t load protected operations" onRetry={() => void section.refetch()} />;
  const data = section.data as OperationsSection;
  if (data.items.length === 0) return <EmptyState title="No protected operations since this point" description="Risky changes Sonara Vault protected first (bulk deletions, merges, imports…) appear here." />;
  return (
    <ul className="grid gap-2" data-testid="vault-explorer-operations">
      {data.items.map((op) => (
        <li key={op.id} className="grid gap-0.5 rounded-xl border p-3 text-sm">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{operationKindLabel(op.kind)}</span>
            {op.this_point && <ToneBadge tone="good">This point protects it</ToneBadge>}
            <span className="text-muted-foreground">{op.status.replace(/_/g, " ")}</span>
          </span>
          {op.summary && <span className="break-words">{op.summary}</span>}
          <span className="text-muted-foreground">
            <When at={op.created_at} />
          </span>
        </li>
      ))}
    </ul>
  );
}

// --- the point -------------------------------------------------------------------------------------------------

export function PointBrowser({ pointId }: { pointId: string }) {
  const access = useVaultAccess();
  const summary = useQuery({
    queryKey: explorerKeys.contents(pointId, {}),
    queryFn: () => explorerApi.contents(pointId),
    refetchInterval: (query) => (isPreparing(query.state.data) ? 5000 : false),
  });
  const counts = useMemo(() => (summary.data && summary.data.state === "ready" ? summary.data.counts : {}), [summary.data]);
  if (summary.isPending)
    return (
      <LoadingRegion label="Loading the recovery point">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (summary.isError) return <ErrorState error={summary.error} title="Couldn’t open this recovery point" onRetry={() => void summary.refetch()} />;
  const answer = summary.data;
  if (answer.state === "preparing")
    return (
      <div className="grid gap-4">
        {answer.point && <PointFacts point={answer.point} />}
        <JobProgress jobId={answer.job_id} label="Reading this recovery point" message={`${answer.message} It opens here when it’s done.`} />
      </div>
    );
  const total = (Object.entries(counts) as [ExplorerListKind, number][]).filter(([k]) => kindVisible(k, access)).reduce((sum, [, n]) => sum + n, 0);
  return (
    <div className="grid gap-4">
      <PointFacts point={answer.point} />
      <p className="text-sm text-muted-foreground">
        {total > 0 ? `${plural(total, "thing")} you can see in this point.` : "Nothing you can see is in this point."} You see only what your account may see now.
      </p>
      <Tabs defaultValue="contents">
        <TabsList className="h-auto flex-wrap" aria-label="What to show">
          <TabsTrigger value="contents">Contents</TabsTrigger>
          <TabsTrigger value="deleted">Deleted since</TabsTrigger>
          {access.manage && <TabsTrigger value="configuration">Settings</TabsTrigger>}
          <TabsTrigger value="operations">Operations</TabsTrigger>
        </TabsList>
        <TabsContent value="contents" className="pt-3">
          <Contents point={answer.point} counts={counts} hasCatalog={answer.has_catalog} />
        </TabsContent>
        <TabsContent value="deleted" className="pt-3">
          <DeletedSince pointId={pointId} />
        </TabsContent>
        {access.manage && (
          <TabsContent value="configuration" className="pt-3">
            <Configuration pointId={pointId} />
          </TabsContent>
        )}
        <TabsContent value="operations" className="pt-3">
          <Operations pointId={pointId} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
