"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Eye, FolderInput, Play, Radar, Settings2, Timer, XCircle } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatTileCount } from "@/lib/admin/admin";
import { inboxApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxFolderStatus, InboxRunTarget, InboxStatus } from "@/lib/api/types";
import { modeLabel, runActive, runCountsText, RUN_STATUS_LABELS, RUN_TRIGGER_LABELS, watchLabel } from "@/lib/inbox/inbox";
import { cn } from "@/lib/utils";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PathLine } from "./inbox-shared";
import { QuarantineList } from "./quarantine";

function Tile({ label, value, detail, testId }: { label: string; value: string; detail?: string; testId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4" data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold leading-tight tracking-tight">{value}</p>
      {detail && <p className="text-xs text-muted-foreground text-pretty">{detail}</p>}
    </div>
  );
}

function WatchLine({ folder }: { folder: InboxFolderStatus }) {
  const label = watchLabel(folder.watch);
  if (!label) return null;
  const Icon = folder.watch.state === "events" ? Radar : folder.watch.state === "polling" ? Timer : AlertTriangle;
  return (
    <p className="flex min-w-0 items-start gap-1.5 text-xs" data-testid="inbox-watch">
      <Icon className={cn("mt-px size-3.5 shrink-0", folder.watch.state === "events" ? "text-success" : "text-warning")} aria-hidden />
      <span className="min-w-0">
        <span className="font-medium">{label}.</span> {folder.watch.detail && <span className="text-muted-foreground">{folder.watch.detail}</span>}
      </span>
    </p>
  );
}

function FolderCard({ folder, onStart, busy, several }: { folder: InboxFolderStatus; onStart: (target: InboxRunTarget, preview: boolean) => void; busy: boolean; several: boolean }) {
  const target: InboxRunTarget = folder.id ?? "main";
  const blocked = folder.problems.length > 0;
  return (
    <section aria-label={folder.main ? "Inbox folder" : `Watched folder ${folder.name}`} className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="inbox-folder">
      <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
        <span className="font-semibold">{folder.main ? "Inbox" : folder.name}</span>
        <span className="text-muted-foreground">{folder.enabled ? `Automatic: ${modeLabel(folder.mode).toLowerCase()}` : "Automatic processing is off"}</span>
        {!folder.enabled && <span className="text-muted-foreground">“Process now” still works.</span>}
        {several && (
          <span className="ml-auto flex gap-1">
            <Button size="xs" variant="ghost" onClick={() => onStart(target, true)} disabled={busy || blocked} aria-label={`Preview ${folder.main ? "the inbox" : folder.name}`}>
              <Eye aria-hidden /> Preview
            </Button>
            <Button size="xs" variant="ghost" onClick={() => onStart(target, false)} disabled={busy || blocked} aria-label={`Process ${folder.main ? "the inbox" : folder.name} now`}>
              <Play aria-hidden /> Process
            </Button>
          </span>
        )}
      </div>
      <PathLine label={folder.main ? "Inbox folder:" : "Folder:"} path={folder.path} />
      <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        <span className="flex items-center gap-1">
          {folder.exists ? <CheckCircle2 className="size-3.5 text-success" aria-hidden /> : <XCircle className="size-3.5 text-destructive" aria-hidden />}
          {folder.exists ? "Exists" : "Doesn’t exist"}
        </span>
        <span className="flex items-center gap-1">
          {folder.writable ? <CheckCircle2 className="size-3.5 text-success" aria-hidden /> : <XCircle className="size-3.5 text-destructive" aria-hidden />}
          {folder.writable ? "Writable" : "Not writable"}
        </span>
        {several && (
          <span className="text-muted-foreground">
            {formatTileCount(folder.pending.ready)} ready · {formatTileCount(folder.pending.waiting)} still arriving
          </span>
        )}
      </p>
      <WatchLine folder={folder} />
      {blocked && (
        <ul className="grid list-disc gap-0.5 pl-5 text-xs text-destructive">
          {folder.problems.map((p) => (
            <li key={p} className="break-words">
              {p}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function StatusOverview({ status, onStart, busy }: { status: InboxStatus; onStart: (target: InboxRunTarget, preview: boolean) => void; busy: boolean }) {
  const folders = status.folders ?? [];
  const several = folders.length > 1;
  return (
    <div className="grid min-w-0 gap-4" data-testid="inbox-status">
      {status.problems.length > 0 && (
        <div role="alert" className="grid gap-1 rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm" data-testid="inbox-problems">
          <p className="flex items-center gap-2 font-medium">
            <XCircle className="size-4 shrink-0 text-destructive" aria-hidden />{" "}
            {status.runnable ? "Some folders are skipped until this is fixed" : "The inbox can’t run until this is fixed"}
          </p>
          <ul className="grid list-disc gap-0.5 pl-9">
            {status.problems.map((p) => (
              <li key={p} className="break-words">
                {p}
              </li>
            ))}
          </ul>
        </div>
      )}
      {status.waiting_for_library > 0 && (
        <p role="note" className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="inbox-waiting-for-library">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <span>
            {status.waiting_for_library.toLocaleString()} file{status.waiting_for_library === 1 ? "" : "s"} of the last run couldn’t be imported because no library can receive them.
            They wait in the inbox and are tried again; check the{" "}
            <Link href="/settings/inbox" className="font-medium underline underline-offset-4">
              destination libraries
            </Link>
            .
          </span>
        </p>
      )}
      <div className="grid min-w-0 gap-3">
        {folders.map((folder) => (
          <FolderCard key={folder.id ?? "main"} folder={folder} onStart={onStart} busy={busy} several={several} />
        ))}
        <PathLine label="Quarantine:" path={status.quarantine_path} className="text-muted-foreground" />
      </div>
      <section aria-label="Waiting in the inbox" className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Ready" value={formatTileCount(status.pending.ready)} detail="Complete and not handled yet." testId="inbox-ready" />
        <Tile label="Still arriving" value={formatTileCount(status.pending.waiting)} detail="Not seen unchanged long enough yet (files must look the same twice), or waiting for the ready marker." testId="inbox-waiting" />
        <Tile label="Size" value={formatBytes(status.pending.bytes)} detail={`${formatTileCount(status.pending.other_files)} other files (left alone)`} testId="inbox-bytes" />
        <Tile
          label="In quarantine"
          value={formatTileCount(status.quarantined)}
          detail={status.last_run_at ? `Last run ${formatRelativeTime(status.last_run_at)}` : "No run yet"}
          testId="inbox-quarantined"
        />
      </section>
    </div>
  );
}

function RunsList() {
  const runs = useInfiniteQuery({
    queryKey: queryKeys.inboxRuns(0),
    queryFn: ({ pageParam }) => inboxApi.runs({ limit: 20, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
    refetchInterval: (q) => (q.state.data?.pages[0]?.items.some((r) => runActive(r)) ? 3000 : false),
  });
  const items = runs.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="inbox-runs-title" className="grid min-w-0 gap-3">
      <h2 id="inbox-runs-title" className="text-base font-semibold tracking-tight">
        Runs
      </h2>
      {runs.isPending ? (
        <ListSkeleton rows={2} />
      ) : runs.isError ? (
        <ErrorState error={runs.error} title="Couldn’t load the runs" onRetry={() => void runs.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={FolderInput} title="No runs yet" description="Previews and imports appear here, with a report of every file." />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Inbox runs" data-testid="inbox-runs">
            {items.map((run) => (
              <li key={run.id}>
                <Link
                  href={`/library/inbox/runs/${run.id}`}
                  className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border bg-card px-4 py-3 outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span className="text-sm font-medium">{RUN_TRIGGER_LABELS[run.trigger] ?? run.trigger}</span>
                  <span
                    className={cn(
                      "rounded-full border px-2 py-px text-[0.7rem]",
                      run.status === "failed" ? "border-destructive/50 text-destructive" : runActive(run) ? "border-brand/50 text-brand-text" : "text-muted-foreground",
                    )}
                  >
                    {RUN_STATUS_LABELS[run.status] ?? run.status}
                  </span>
                  <span className="min-w-0 flex-1 text-sm text-muted-foreground">{runCountsText(run)}</span>
                  <span className="text-xs text-muted-foreground">{formatDateTime(run.finished_at ?? run.started_at ?? run.created_at)}</span>
                </Link>
              </li>
            ))}
          </ul>
          {runs.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void runs.fetchNextPage()} disabled={runs.isFetchingNextPage}>
              {runs.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
    </section>
  );
}

export function InboxPage() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const tab = params.get("tab") === "quarantine" ? "quarantine" : "overview";
  const status = useQuery({ queryKey: queryKeys.inboxStatus, queryFn: inboxApi.status, refetchInterval: 15_000 });
  const blocked = status.data ? !status.data.runnable : false;
  const start = useMutation({
    mutationFn: ({ preview, target }: { preview: boolean; target: InboxRunTarget }) => (preview ? inboxApi.preview(target) : inboxApi.run(target)),
    onSuccess: ({ run_id }, { preview }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
      toast.success(preview ? "Preview started. Nothing is moved; the report shows what would happen." : "Processing the inbox. The report fills in as files are handled.");
      router.push(`/library/inbox/runs/${run_id}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the inbox.")),
  });
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <PageHeader
        title="Inbox"
        description="Drop music into the inbox folder (or a watched folder) and Sonara identifies it, files it into your libraries and keeps a report of everything it did. Files it can’t place safely go to quarantine."
        className="pb-0"
        actions={
          <>
            <Button asChild variant="ghost">
              <Link href="/settings/inbox">
                <Settings2 aria-hidden /> Settings
              </Link>
            </Button>
            <Button variant="outline" onClick={() => start.mutate({ preview: true, target: "all" })} disabled={start.isPending || blocked || !status.data} data-testid="inbox-preview">
              <Eye aria-hidden /> Preview
            </Button>
            <Button onClick={() => start.mutate({ preview: false, target: "all" })} disabled={start.isPending || blocked || !status.data} data-testid="inbox-run">
              <Play aria-hidden /> Process now
            </Button>
          </>
        }
      />
      {blocked && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <AlertTriangle className="size-4 shrink-0 text-warning" aria-hidden /> Preview and Process now are unavailable until the problems below are fixed.
        </p>
      )}
      <Tabs value={tab} onValueChange={(v) => router.replace(v === "quarantine" ? "/library/inbox?tab=quarantine" : "/library/inbox", { scroll: false })} className="min-w-0 gap-4">
        <TabsList aria-label="Inbox">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="quarantine">Quarantine{status.data ? ` (${status.data.quarantined.toLocaleString()})` : ""}</TabsTrigger>
        </TabsList>
        <TabsContent value="overview" className="grid min-w-0 gap-6">
          {status.isPending ? (
            <Skeleton className="h-56" />
          ) : status.isError ? (
            <ErrorState error={status.error} title="Couldn’t load the inbox status" onRetry={() => void status.refetch()} />
          ) : (
            <StatusOverview status={status.data} onStart={(target, preview) => start.mutate({ preview, target })} busy={start.isPending} />
          )}
          <RunsList />
        </TabsContent>
        <TabsContent value="quarantine" className="min-w-0">
          <QuarantineList />
        </TabsContent>
      </Tabs>
    </div>
  );
}
