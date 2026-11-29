"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, FileSearch, Loader2, Trash2, Undo2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { inboxApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxItem, InboxRun, LibraryRoot } from "@/lib/api/types";
import {
  canRollBack,
  groupItems,
  itemStatusLabel,
  REPORT_GROUPS,
  reportGroupLabel,
  runActive,
  runCountsText,
  RUN_STATUS_LABELS,
  RUN_TRIGGER_LABELS,
  usageDestinations,
  usageNote,
  usageWarnings,
} from "@/lib/inbox/inbox";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { ItemFacts, LibraryTrackLink, rootName, useLibraryRoots } from "./inbox-shared";

const PAGE = 200;
const POLL_MS = 2_000;

function Usage({ run, roots }: { run: InboxRun; roots: LibraryRoot[] | undefined }) {
  const u = run.usage ?? {};
  const destinations = usageDestinations(u);
  const warnings = usageWarnings(u);
  const legacyFree = destinations.length === 0 ? Object.entries(u.free_bytes ?? {}) : [];
  if (u.planned_bytes === undefined && u.additional_bytes === undefined && destinations.length === 0 && legacyFree.length === 0) return null;
  return (
    <section aria-label="Disk usage" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="inbox-usage">
      <h2 className="text-sm font-semibold">Disk usage</h2>
      {warnings.length > 0 && (
        <ul role="alert" className="grid gap-1 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="inbox-usage-warnings">
          {warnings.map((w) => (
            <li key={w.key} className="flex items-start gap-2">
              <AlertTriangle className={w.level === "no" ? "mt-0.5 size-4 shrink-0 text-destructive" : "mt-0.5 size-4 shrink-0 text-warning"} aria-hidden />
              <span>{w.text}</span>
            </li>
          ))}
        </ul>
      )}
      <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
        {u.planned_bytes !== undefined && (
          <>
            <dt className="text-muted-foreground">{run.dry_run ? "Would be filed" : "Filed"}</dt>
            <dd className="font-medium">{formatBytes(u.planned_bytes)}</dd>
          </>
        )}
        {u.additional_bytes !== undefined && (
          <>
            <dt className="text-muted-foreground">Extra space needed</dt>
            <dd className="font-medium">
              {formatBytes(u.additional_bytes)}
              {u.maybe_bytes ? `, up to ${formatBytes(u.maybe_bytes)} more if reflinks aren’t possible` : ""}
            </dd>
          </>
        )}
        {legacyFree.map(([id, bytes]) => (
          <div key={id} className="contents">
            <dt className="text-muted-foreground">Free in {rootName(roots, id)}</dt>
            <dd className="font-medium">{bytes === null ? "Unknown" : formatBytes(bytes)}</dd>
          </div>
        ))}
      </dl>
      {destinations.length > 0 && (
        <ul className="grid gap-2" aria-label="Space per destination">
          {destinations.map((d) => (
            <li key={d.key} className="grid min-w-0 gap-0.5 rounded-xl border bg-background/40 px-3 py-2 text-sm" data-testid="inbox-usage-destination">
              <p className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-medium break-words">{d.name}</span>
                <span className="text-xs text-muted-foreground">
                  {d.files.toLocaleString()} file{d.files === 1 ? "" : "s"} · {formatBytes(d.bytes)}
                </span>
                <span className="ml-auto text-xs text-muted-foreground">{d.free_bytes === null ? "Free space unknown" : `${formatBytes(d.free_bytes)} free`}</span>
              </p>
              <p className="text-xs text-muted-foreground">{usageNote(d)}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function ItemRow({ item, roots }: { item: InboxItem; roots: LibraryRoot[] | undefined }) {
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="inbox-item">
      <p className="text-xs font-medium text-muted-foreground">{itemStatusLabel(item.status)}</p>
      <ItemFacts item={item} roots={roots} />
      {item.duplicate_of_track_id && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>The same music is already in your library.</span>
          <LibraryTrackLink trackId={item.duplicate_of_track_id}>Show it</LibraryTrackLink>
        </div>
      )}
    </li>
  );
}

export function RunReport({ runId }: { runId: string }) {
  const queryClient = useQueryClient();
  const roots = useLibraryRoots();
  const router = useRouter();
  const [confirm, setConfirm] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const run = useQuery({
    queryKey: queryKeys.inboxRun(runId),
    queryFn: () => inboxApi.getRun(runId),
    refetchInterval: (q) => (runActive(q.state.data) ? POLL_MS : false),
  });
  const active = runActive(run.data);
  const items = useInfiniteQuery({
    // The status is part of the key, so the list is fetched again the moment a run finishes.
    queryKey: queryKeys.inboxItems(`run:${runId}:${run.data?.status ?? ""}`),
    queryFn: ({ pageParam }) => inboxApi.items({ run_id: runId, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
    refetchInterval: active ? POLL_MS : false,
    enabled: Boolean(run.data),
  });
  const rollback = useMutation({
    mutationFn: () => inboxApi.rollback(runId),
    onSuccess: ({ rolled_back, kept }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
      void queryClient.invalidateQueries({ predicate: (q) => ["tracks", "albums", "artists", "library", "search"].includes(String(q.queryKey[0])) });
      toast.success(
        `Rolled back ${rolled_back.toLocaleString()} file${rolled_back === 1 ? "" : "s"}.${kept ? ` ${kept.toLocaleString()} kept because they changed since (left where they are).` : ""}`,
        { duration: 10_000 },
      );
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t roll the run back.")),
  });

  const removePreview = useMutation({
    mutationFn: () => inboxApi.deleteRun(runId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
      toast.success("Preview deleted.");
      router.push("/library/inbox");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the preview.")),
  });

  if (run.isPending) return <Skeleton className="mt-6 h-64" />;
  if (run.isError) return <ErrorState error={run.error} title="Couldn’t load this run" onRetry={() => void run.refetch()} />;
  const r = run.data;
  const list = items.data?.pages.flatMap((p) => p.items) ?? [];
  const total = items.data?.pages[0]?.total ?? 0;
  const groups = groupItems(list);
  const trigger = RUN_TRIGGER_LABELS[r.trigger] ?? r.trigger;
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="inbox-run-report">
      <div>
        <Button asChild variant="ghost" size="sm">
          <Link href="/library/inbox">
            <ArrowLeft aria-hidden /> Inbox
          </Link>
        </Button>
      </div>
      <PageHeader
        title={r.dry_run ? "Preview" : `Run: ${trigger.toLowerCase()}`}
        description={
          r.dry_run
            ? "What a run would do right now. Nothing was moved, copied or changed."
            : "What this run did, file by file, from Sonara’s journal."
        }
        className="pb-0"
        actions={
          canRollBack(r) ? (
            <Button variant="outline" onClick={() => setConfirm(true)} disabled={rollback.isPending}>
              <Undo2 aria-hidden /> Roll back…
            </Button>
          ) : r.dry_run && !active ? (
            <Button variant="outline" onClick={() => setConfirmDelete(true)} disabled={removePreview.isPending} data-testid="inbox-delete-preview">
              <Trash2 aria-hidden /> Delete preview…
            </Button>
          ) : null
        }
      />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm" aria-live="polite" data-testid="inbox-run-status">
        <span className="flex items-center gap-1.5 font-medium">
          {active && <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />}
          {RUN_STATUS_LABELS[r.status] ?? r.status}
        </span>
        <span className="text-muted-foreground">{runCountsText(r)}</span>
        <span className="text-xs text-muted-foreground">
          {r.started_at ? `Started ${formatDateTime(r.started_at)}` : `Queued ${formatDateTime(r.created_at)}`}
          {r.finished_at && ` · finished ${formatDateTime(r.finished_at)}`}
        </span>
      </div>
      {r.error && <p className="break-words rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm">{r.error}</p>}
      <Usage run={r} roots={roots.data?.items} />
      {items.isError ? (
        <ErrorState error={items.error} title="Couldn’t load the report" onRetry={() => void items.refetch()} />
      ) : list.length === 0 && !items.isPending ? (
        <EmptyState
          icon={FileSearch}
          title={active ? "Looking at the inbox…" : "No files"}
          description={active ? "Files appear here as they’re handled." : "There was nothing ready in the inbox. Files still arriving are counted above and handled once they’re complete."}
        />
      ) : (
        REPORT_GROUPS.filter((g) => groups[g].length > 0).map((g) => (
          <section key={g} aria-labelledby={`group-${g}`} className="grid min-w-0 gap-2" data-testid={`inbox-group-${g}`}>
            <h2 id={`group-${g}`} className="text-base font-semibold tracking-tight">
              {reportGroupLabel(g, r.dry_run)} <span className="font-normal text-muted-foreground">({groups[g].length.toLocaleString()})</span>
            </h2>
            <ul className="grid gap-2">
              {groups[g].map((item) => (
                <ItemRow key={item.id} item={item} roots={roots.data?.items} />
              ))}
            </ul>
          </section>
        ))
      )}
      {items.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void items.fetchNextPage()} disabled={items.isFetchingNextPage}>
          {items.isFetchingNextPage ? "Loading…" : `Show more (${(total - list.length).toLocaleString()} left)`}
        </Button>
      )}
      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title="Delete this preview?"
        description="Only the report goes; previews never touched any files. Previews are also deleted on their own after 30 days."
        confirmLabel="Delete preview"
        destructive
        onConfirm={() => removePreview.mutateAsync()}
      />
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Roll back this run?"
        description="Files it moved go back to their place in the inbox; copies and links it made are removed (only if unchanged since); their tracks leave the library; quarantined files return to the inbox. Rolled-back files aren’t processed again until they change. Files changed since are kept and counted."
        confirmLabel="Roll back"
        destructive
        onConfirm={() => rollback.mutateAsync()}
      />
    </div>
  );
}
