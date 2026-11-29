"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { ArrowLeft, CheckCheck, Download, ListMusic, Loader2, RotateCw, Search, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { AcquireResultDialog } from "@/components/imports/acquire-result-dialog";
import { DemoAware } from "@/components/demo/demo-reason";
import { EntryRow } from "@/components/imports/entry-row";
import { FindOnYoutubeDialog } from "@/components/imports/find-dialog";
import { findProgressLabel, findSummary, hasOwnSources, isFindRunning } from "@/lib/imports/find";
import { ImportStateBadge, MatchBar } from "@/components/imports/import-badges";
import { TrackSearchDialog } from "@/components/imports/track-search-dialog";
import { useMatchThresholds } from "@/components/imports/use-match-thresholds";
import { LoadMore } from "@/components/library/cards";
import { RequirePermission } from "@/components/settings/settings-nav";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { importsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AcquireResult, ImportDecisionAction, ImportEntry, ImportEntryStatus, Paginated, PlaylistImport } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { importPollInterval, isImportActive, sourceLabel, type MatchThresholds } from "@/lib/imports/match-explain";
import { invalidatePlaylist, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { FolderPicker } from "@/components/playlists/folder-picker";
import { folderFields, savedTarget, targetFor, type FolderChoice } from "@/lib/playlists/folders";
import { formatDateTime } from "@/lib/utils/format";

type Filter = "all" | ImportEntryStatus;
type EntriesData = InfiniteData<Paginated<ImportEntry>, string | null>;

function Stat({ label, value, tone, testId, className }: { label: string; value: number; tone?: string; testId: string; className?: string }) {
  return (
    <div className={`grid min-w-0 gap-0.5 bg-card px-4 py-3 ${className ?? ""}`}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={`text-2xl font-semibold tabular-nums tracking-tight ${tone ?? ""}`} data-testid={testId}>
        {value.toLocaleString()}
      </dd>
    </div>
  );
}

function ApproveDialog({ item, thresholds, open, onOpenChange }: { item: PlaylistImport; thresholds: MatchThresholds; open: boolean; onOpenChange: (o: boolean) => void }) {
  const queryClient = useQueryClient();
  const [minScore, setMinScore] = useState<number>(thresholds.review);
  const [error, setError] = useState<string | null>(null);
  const approve = useMutation({
    mutationFn: () => importsApi.approve(item.id, minScore),
    onSuccess: (updated) => {
      const accepted = item.review - updated.review;
      queryClient.setQueryData(queryKeys.importDetail(item.id), updated);
      void queryClient.invalidateQueries({ queryKey: queryKeys.importEntriesAll(item.id) });
      if (updated.playlist_id) invalidatePlaylist(queryClient, updated.playlist_id);
      toast.success(accepted > 0 ? `Accepted ${accepted} suggestion${accepted === 1 ? "" : "s"}` : "No suggestions met that score");
      onOpenChange(false);
    },
    onError: (err) => setError(errorMessage(err)),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-sm">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (!Number.isInteger(minScore) || minScore < 0 || minScore > 100) return setError("Use a whole number from 0 to 100.");
            approve.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Approve suggestions</DialogTitle>
            <DialogDescription>
              Accept every suggestion scoring at least this much. {item.review.toLocaleString()} suggestion{item.review === 1 ? " is" : "s are"} waiting.
            </DialogDescription>
          </DialogHeader>
          <FormField label="Minimum score" error={error} hint={`Suggestions start at ${thresholds.review}; ${thresholds.auto}+ links automatically.`}>
            {(control) => <NumberInput {...control} value={minScore} onValueChange={setMinScore} className="max-w-32" />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={approve.isPending}>
              {approve.isPending ? "Approving…" : "Approve"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ApplyDialog({ item, open, onOpenChange }: { item: PlaylistImport; open: boolean; onOpenChange: (o: boolean) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(item.name);
  const folders = usePlaylistsIndex().data?.folders ?? [];
  // The folder chosen at import (e.g. from Spotify), until changed here.
  const [folder, setFolder] = useState<FolderChoice | null>(null);
  const shown = folder ?? savedTarget(item, folders);
  const apply = useMutation({
    mutationFn: () =>
      // Untouched, the server uses the folder chosen at import; a change replaces it (null = the top level).
      importsApi.apply(item.id, name.trim() || undefined, folder ? { folder_id: null, ...folderFields(targetFor(folder, "", folders)) } : undefined),
    onSuccess: ({ import: updated, playlist }) => {
      queryClient.setQueryData(queryKeys.importDetail(item.id), updated);
      invalidatePlaylist(queryClient, playlist.id);
      toast.success(`Created “${playlist.name}”`);
      onOpenChange(false);
    },
    onError: (err) => toast.error(errorMessage(err, "Couldn’t create the playlist.")),
  });
  const missing = item.total - item.matched;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            apply.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Create playlist</DialogTitle>
            <DialogDescription>
              Tracks keep their original order.{" "}
              {missing > 0
                ? `${missing.toLocaleString()} track${missing === 1 ? " that isn’t" : "s that aren’t"} matched yet keep${missing === 1 ? "s its" : " their"} slot as unavailable, and fill in automatically when you resolve them later.`
                : "Every track is matched."}
            </DialogDescription>
          </DialogHeader>
          <FormField label="Playlist name">
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <FormField label="Folder" optional>
            {(control) => <FolderPicker {...control} value={shown} onChange={setFolder} folders={folders} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={apply.isPending}>
              {apply.isPending ? "Creating…" : "Create playlist"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ImportDetail() {
  const { id } = useParams<{ id: string }>();
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const canAcquire = hasPermission(user, "acquisition.request");
  const [filter, setFilter] = useState<Filter>("all");
  const [searching, setSearching] = useState<ImportEntry | null>(null);
  const [busyEntry, setBusyEntry] = useState<string | null>(null);
  const [approving, setApproving] = useState(false);
  const [applying, setApplying] = useState(false);
  const [acquired, setAcquired] = useState<AcquireResult | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [finding, setFinding] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const router = useRouter();
  const canManageAcquisition = hasPermission(user, "acquisition.manage");

  const detail = useQuery({
    queryKey: queryKeys.importDetail(id),
    queryFn: () => importsApi.get(id),
    refetchInterval: (q) => importPollInterval(q.state.data?.state),
  });
  const thresholds = useMatchThresholds();

  const entriesKey = queryKeys.importEntries(id, filter);
  const entries = useInfiniteQuery({
    queryKey: entriesKey,
    queryFn: ({ pageParam }) => importsApi.entries(id, { status: filter === "all" ? null : filter, limit: 100, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: detail.isSuccess && !isImportActive(detail.data?.state),
  });

  // Matching finished: load the entries fresh.
  const wasActive = useRef(false);
  const state = detail.data?.state;
  useEffect(() => {
    const active = isImportActive(state);
    if (wasActive.current && !active) void queryClient.invalidateQueries({ queryKey: queryKeys.importEntriesAll(id) });
    wasActive.current = active;
  }, [state, id, queryClient]);

  const refreshImport = (updated?: PlaylistImport) => {
    if (updated) queryClient.setQueryData(queryKeys.importDetail(id), updated);
    else void queryClient.invalidateQueries({ queryKey: queryKeys.importDetail(id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
  };

  const decide = async (entry: ImportEntry, action: ImportDecisionAction, trackId?: string) => {
    setBusyEntry(entry.id);
    try {
      const updated = await importsApi.decide(id, entry.id, { action, track_id: trackId });
      // Update the row in place in every loaded filter; it stays visible until the list is refreshed.
      queryClient.setQueriesData<EntriesData>({ queryKey: queryKeys.importEntriesAll(id) }, (old) =>
        old ? { ...old, pages: old.pages.map((p) => ({ ...p, items: p.items.map((e) => (e.id === updated.id ? updated : e)) })) } : old,
      );
      refreshImport();
      const playlistId = detail.data?.playlist_id;
      if (playlistId) invalidatePlaylist(queryClient, playlistId);
      setSearching(null);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t save that decision."));
    } finally {
      setBusyEntry(null);
    }
  };

  const simple = useMutation({
    mutationFn: async (kind: "retry" | "cancel") => (kind === "retry" ? importsApi.retry(id) : importsApi.cancel(id)),
    onSuccess: (updated, kind) => {
      refreshImport(updated);
      toast.success(kind === "retry" ? "Matching again against your current library" : "Import cancelled");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  const acquire = useMutation({
    mutationFn: (body: { entry_ids?: string[]; all_unmatched?: boolean }) => importsApi.acquire(id, body),
    onSuccess: (result) => {
      setAcquired(result);
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
    },
    onError: (error) => {
      if (isApiError(error) && error.details?.reason === "not_authorized") {
        setAcquired({ queued: 0, already_present: 0, not_authorized: 1, jobs: [] });
      } else toast.error(errorMessage(error, "Couldn’t request the downloads."));
    },
  });

  const toggleSelected = (entry: ImportEntry) =>
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(entry.id)) next.delete(entry.id);
      else next.add(entry.id);
      return next;
    });

  const downloadCandidate = async (entry: ImportEntry, url: string) => {
    setBusyEntry(entry.id);
    try {
      const job = await importsApi.acquireEntry(id, entry.id, url);
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      if (job.state === "skipped") toast.info(job.message ?? "Already in your library.");
      else
        toast.success(job.state === "awaiting_approval" ? `Requested “${entry.title}”. It starts once approved.` : `Downloading “${entry.title}”`, {
          action: { label: "View downloads", onClick: () => router.push("/downloads") },
        });
    } catch (error) {
      if (isApiError(error) && error.details?.reason === "not_authorized") {
        toast.error("That video’s source isn’t authorized for downloads.", {
          description: canManageAcquisition ? undefined : "Ask an administrator to authorize it.",
          action: canManageAcquisition ? { label: "Authorize", onClick: () => router.push("/settings/acquisition") } : undefined,
        });
      } else toast.error(errorMessage(error, "Couldn’t start the download."));
    } finally {
      setBusyEntry(null);
    }
  };

  if (detail.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-10 w-1/2" />
        <Skeleton className="h-24" />
        <ListSkeleton rows={5} />
      </div>
    );
  }
  if (detail.isError) {
    const missing = isApiError(detail.error) && detail.error.status === 404;
    return (
      <div className="pt-8">
        <ErrorState error={detail.error} title={missing ? "This import doesn’t exist" : "Couldn’t load this import"} onRetry={missing ? undefined : () => void detail.refetch()} />
      </div>
    );
  }

  const item = detail.data;
  const active = isImportActive(item.state);
  const processed = item.matched + item.review + item.unmatched + item.skipped;
  const settled = item.state === "ready" || item.state === "applied";
  const list = entries.data?.pages.flatMap((p) => p.items) ?? [];
  const tabs: { value: Filter; label: string; count?: number }[] = [
    { value: "all", label: "All", count: item.total },
    { value: "review", label: "Needs review", count: item.review },
    { value: "unmatched", label: "Not found", count: item.unmatched },
    { value: "matched", label: "In library", count: item.matched },
    { value: "skipped", label: "Skipped", count: item.skipped },
    { value: "rejected", label: "Rejected" },
  ];
  const offerDownloads = canAcquire && item.source_type === "youtube" && settled && item.unmatched > 0;

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <Link href="/imports" className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
        <ArrowLeft className="size-4" aria-hidden /> Imports
      </Link>
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="grid min-w-0 gap-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="break-words text-2xl font-semibold tracking-[-0.02em] md:text-3xl" data-testid="import-title">
              {item.name}
            </h1>
            <ImportStateBadge state={item.state} />
          </div>
          <p className="text-sm text-muted-foreground">
            {sourceLabel(item.source_type)}
            {item.source_ref ? ` · ${item.source_ref}` : ""} · created {formatDateTime(item.created_at)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {active && (
            <Button variant="outline" onClick={() => simple.mutate("cancel")} disabled={simple.isPending}>
              <X aria-hidden /> Cancel
            </Button>
          )}
          {settled && item.review > 0 && (
            <Button variant="outline" onClick={() => setApproving(true)}>
              <CheckCheck aria-hidden /> Approve suggestions…
            </Button>
          )}
          {(settled || item.state === "failed") && item.review + item.unmatched > 0 && (
            <Button variant="outline" onClick={() => simple.mutate("retry")} disabled={simple.isPending} title="Match again after adding music">
              <RotateCw aria-hidden /> Retry matching
            </Button>
          )}
          {settled && item.unmatched + item.review > 0 && (
            <DemoAware feature="acquisition">
              {(demo) => (
                <Button variant="outline" onClick={() => setFinding(true)} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="find-on-youtube">
                  <Search aria-hidden /> {hasOwnSources(item.source_type) ? "Find sources" : "Find on YouTube"}
                </Button>
              )}
            </DemoAware>
          )}
          {offerDownloads && (
            <Button variant="outline" onClick={() => acquire.mutate({ all_unmatched: true })} disabled={acquire.isPending}>
              <Download aria-hidden /> {acquire.isPending ? "Requesting…" : "Download unmatched"}
            </Button>
          )}
          {item.state === "ready" && (
            <Button onClick={() => setApplying(true)} data-testid="create-playlist">
              <ListMusic aria-hidden /> Create playlist
            </Button>
          )}
          {!active && (
            <Button variant="ghost" onClick={() => setDeleting(true)} aria-label="Delete import">
              <Trash2 aria-hidden /> Delete
            </Button>
          )}
          {item.playlist_id && (
            <Button asChild>
              <Link href={`/playlists/${item.playlist_id}`} data-testid="open-playlist">
                <ListMusic aria-hidden /> Open playlist
              </Link>
            </Button>
          )}
        </div>
      </header>

      <section aria-label="Summary" className="grid gap-3">
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-2xl border bg-border sm:grid-cols-5" data-testid="import-summary">
          <Stat label="Total" value={item.total} testId="stat-total" className="col-span-2 sm:col-span-1" />
          <Stat label="In your library" value={item.matched} tone="text-success" testId="stat-matched" />
          <Stat label="Needs review" value={item.review} tone={item.review > 0 ? "text-warning" : undefined} testId="stat-review" />
          <Stat label="Not found" value={item.unmatched} testId="stat-unmatched" />
          <Stat label="Skipped" value={item.skipped} testId="stat-skipped" />
        </dl>
        <MatchBar item={item} />
        {active &&
          (item.find && isFindRunning(item) ? (
            <div className="grid gap-1.5" role="status" data-testid="find-progress">
              <p className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" aria-hidden />
                {findProgressLabel(item.find, hasOwnSources(item.source_type))}
              </p>
              <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                <div className="h-full rounded-full bg-brand transition-[width] duration-500" style={{ width: `${item.find.total ? (item.find.done / item.find.total) * 100 : 0}%` }} />
              </div>
            </div>
          ) : (
            <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
              <Loader2 className="size-4 animate-spin" aria-hidden />
              Matching against your library… {processed.toLocaleString()} of {item.total.toLocaleString()} checked.
            </p>
          ))}
        {!active && item.find?.finished && (
          <div className="grid gap-1 rounded-xl border bg-card p-3 text-sm" data-testid="find-summary">
            <p>{findSummary(item.find)}</p>
            {item.find.not_authorized > 0 && (
              <p className="text-warning">
                {item.find.not_authorized.toLocaleString()} confident match{item.find.not_authorized === 1 ? " wasn’t" : "es weren’t"} downloaded because
                {item.find.not_authorized === 1 ? " its" : " their"} source isn’t authorized.{" "}
                {canManageAcquisition ? (
                  <Link href="/settings/acquisition" className="font-medium underline-offset-4 hover:underline">
                    Authorize sources in Settings → Acquisition
                  </Link>
                ) : (
                  "An administrator can authorize them."
                )}
              </p>
            )}
          </div>
        )}
        {!active && item.after_match_result && (
          <div className="grid gap-1 rounded-xl border bg-card p-3 text-sm" data-testid="after-match-summary">
            <p>
              {item.after_match_result.queued > 0
                ? `${item.after_match_result.queued.toLocaleString()} missing video${item.after_match_result.queued === 1 ? " is" : "s are"} being downloaded, as you asked when importing.`
                : "Nothing new was downloaded."}
              {item.after_match_result.already_present > 0 && ` ${item.after_match_result.already_present.toLocaleString()} were already downloaded.`}{" "}
              <Link href="/downloads" className="font-medium underline-offset-4 hover:underline">
                Downloads
              </Link>
            </p>
            {item.after_match_result.not_authorized > 0 && (
              <p className="text-warning">
                {item.after_match_result.not_authorized.toLocaleString()} weren’t downloaded because this playlist or channel isn’t an authorized source.{" "}
                {canManageAcquisition ? (
                  <Link href="/settings/acquisition" className="font-medium underline-offset-4 hover:underline">
                    Authorize sources in Settings → Acquisition
                  </Link>
                ) : (
                  "An administrator can authorize it."
                )}
              </p>
            )}
          </div>
        )}
        {item.state === "failed" && (
          <ErrorState error={new Error(item.error ?? "Matching failed for an unknown reason.")} title="This import failed" />
        )}
        {item.state === "applied" && (
          <p className="text-sm text-muted-foreground">
            The playlist stays linked to this import: tracks you resolve here, or that are downloaded later, fill their slots automatically.
          </p>
        )}
      </section>

      {!active && (
        <section aria-label="Tracks" className="grid min-w-0 gap-3">
          <Tabs value={filter} onValueChange={(v) => setFilter(v as Filter)} className="min-w-0">
            <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
              {tabs.map((t) => (
                <TabsTrigger key={t.value} value={t.value} className="flex-none">
                  {t.label}
                  {t.count !== undefined && <span className="ml-1 tabular-nums text-muted-foreground">{t.count.toLocaleString()}</span>}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          {entries.isPending ? (
            <ListSkeleton rows={6} />
          ) : entries.isError ? (
            <ErrorState error={entries.error} title="Couldn’t load the tracks" onRetry={() => void entries.refetch()} />
          ) : list.length === 0 ? (
            <EmptyState icon={ListMusic} title="Nothing here" description="No tracks have this status." />
          ) : (
            <>
              <ul className="divide-y rounded-2xl border bg-card" aria-label="Imported tracks">
                {list.map((entry) => (
                  <EntryRow
                    key={entry.id}
                    entry={entry}
                    thresholds={thresholds}
                    canAcquire={canAcquire}
                    busy={busyEntry === entry.id}
                    onDecide={(e, action, trackId) => void decide(e, action, trackId)}
                    onSearch={setSearching}
                    onAcquire={(e) => acquire.mutate({ entry_ids: [e.id] })}
                    searched={Boolean(item.find)}
                    selected={selected.has(entry.id)}
                    onToggleSelect={toggleSelected}
                    onDownloadCandidate={(e, url) => void downloadCandidate(e, url)}
                  />
                ))}
              </ul>
              <LoadMore hasMore={Boolean(entries.hasNextPage)} loading={entries.isFetchingNextPage} onLoad={() => void entries.fetchNextPage()} label="Load more tracks" />
            </>
          )}
        </section>
      )}

      <TrackSearchDialog
        open={Boolean(searching)}
        onOpenChange={(open) => !open && setSearching(null)}
        title={searching ? `${searching.title}${searching.artists.length ? ` · ${searching.artists.join(", ")}` : ""}` : ""}
        initialQuery={searching ? `${searching.artists[0] ?? ""} ${searching.title}`.trim() : ""}
        busy={Boolean(busyEntry)}
        onSelect={(track) => searching && void decide(searching, "select", track.id)}
      />
      {approving && <ApproveDialog item={item} thresholds={thresholds} open={approving} onOpenChange={setApproving} />}
      {applying && <ApplyDialog item={item} open={applying} onOpenChange={setApplying} />}
      {finding && (
        <FindOnYoutubeDialog
          item={item}
          selectedIds={[...selected]}
          thresholds={thresholds}
          open={finding}
          onOpenChange={setFinding}
          onStarted={() => setSelected(new Set())}
        />
      )}
      <AcquireResultDialog result={acquired} onOpenChange={(open) => !open && setAcquired(null)} />
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${item.name}”?`}
        description={
          item.playlist_id
            ? "The import and its match decisions are removed. The playlist created from it is kept, but stops filling in automatically."
            : "The import and its match decisions are removed. Nothing in your library changes."
        }
        confirmLabel="Delete import"
        destructive
        onConfirm={async () => {
          try {
            await importsApi.remove(item.id);
            queryClient.removeQueries({ queryKey: ["imports", "detail", item.id] });
            void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
            toast.success("Import deleted");
            router.push("/imports");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the import."));
            throw error;
          }
        }}
      />
    </div>
  );
}

export default function ImportDetailPage() {
  return (
    <RequirePermission permission="imports.create">
      <ImportDetail />
    </RequirePermission>
  );
}
