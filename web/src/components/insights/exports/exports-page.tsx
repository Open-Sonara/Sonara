"use client";

/** Sonara Insights (Phase 43, 58.42): `/insights/exports`: the files somebody saved, until they are over, and saving one's history. */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Download, FileDown, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Progress } from "@/components/ui/progress";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryInsights } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { exportsApi } from "@/lib/insights/w4/api";
import type { ExportFile } from "@/lib/insights/w4/types";
import { formatDateTime } from "@/lib/utils/format";
import { DownloadLink, ExportDialog, isWorking } from "../export-dialog";
import { Note } from "../parts";

const KINDS: Record<ExportFile["kind"], string> = { history: "Listening history", query: "Numbers of yours", library: "Numbers about the library", administrative: "Administrative numbers", report: "Report", comparison: "Comparison", taste: "Taste" };
const FORMATS: Record<ExportFile["format"], string> = { csv: "CSV", json: "JSON", jsonl: "JSON Lines", png: "PNG", svg: "SVG", pdf: "PDF", module: "made by a module" };
const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

const LIST = [...insightsKeys.exports, "list"];

function useExports() {
  return useInfiniteQuery({
    queryKey: LIST,
    queryFn: ({ pageParam }) => exportsApi.list({ limit: 20, ...(pageParam ? { cursor: pageParam } : {}) }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 15_000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data?.pages.some((p) => p.items.some(isWorking)) ? 2000 : false),
  });
}

export function ExportsPage() {
  const files = useExports();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const heading = useRef<HTMLHeadingElement>(null);
  const [history, setHistory] = useState(false);
  const items = files.data?.pages.flatMap((p) => p.items) ?? [];
  const days = files.data?.pages[0]?.kept_days ?? null;
  return (
    <div className="grid min-w-0 content-start gap-5" data-testid="exports-page">
      <div className="grid gap-1">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 ref={heading} tabIndex={-1} className="text-xl font-semibold tracking-tight outline-none">
            Saved files
          </h2>
          {canCreate && (
            <Button variant="outline" onClick={() => setHistory(true)} data-testid="exports-history">
              <Download aria-hidden /> Save your listening history
            </Button>
          )}
        </div>
        <p className="max-w-prose text-sm text-pretty text-muted-foreground">
          What you saved as a file anywhere in Insights{days ? `. Each one is kept for ${days === 1 ? "a day" : `${days} days`}, and only you can open it` : ", which only you can open"}.
        </p>
      </div>
      {files.isPending ? (
        <LoadingRegion label="Loading your files">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : !files.data ? (
        <ErrorState error={files.error} title="Couldn’t load your files" onRetry={() => void files.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={FileDown} title="No files" description={canCreate ? "Every chart and every report has “Save as a file” in its menu. You can also save every play as a list." : "Saving files needs the insights.use permission."} />
      ) : (
        <>
          {files.isError && <Note>Couldn’t check for changes. This is the list as it was last loaded.</Note>}
          <ul className="grid gap-1" data-testid="exports-list">
            {items.map((file) => (
              <Row key={file.id} file={file} onGone={() => heading.current?.focus()} />
            ))}
          </ul>
          {files.hasNextPage && (
            <Button variant="outline" size="sm" className="justify-self-start" onClick={() => void files.fetchNextPage()} disabled={files.isFetchingNextPage}>
              {files.isFetchingNextPage ? "Loading…" : "Show earlier ones"}
            </Button>
          )}
        </>
      )}
      {history && <ExportDialog ask={{ kind: "history" }} name="Listening history" onClose={() => setHistory(false)} />}
    </div>
  );
}

function State({ file }: { file: ExportFile }) {
  if (file.status === "ready") return null;
  if (isWorking(file)) return <ToneBadge tone="neutral">Being made</ToneBadge>;
  if (file.status === "failed") return <ToneBadge tone="bad">Couldn’t be made</ToneBadge>;
  return <ToneBadge tone="neutral">{file.status === "expired" ? "Not kept any more" : "Stopped"}</ToneBadge>;
}

function Row({ file, onGone }: { file: ExportFile; onGone: () => void }) {
  const client = useQueryClient();
  const [asking, setAsking] = useState(false);
  const working = isWorking(file);
  const remove = useMutation({
    mutationFn: async () => {
      try {
        await exportsApi.remove(file.id);
      } catch (error) {
        if (!isApiError(error) || error.status !== 404) throw error;
      }
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: LIST });
      onGone();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the file.")),
  });
  // What is there or on its way is asked about first; the rest is only a line in the list
  const matters = file.status === "ready" || working;
  return (
    <li className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2 rounded-xl px-2 py-2 hover:bg-accent/50 sm:flex-nowrap" data-testid="export-row" data-status={file.status}>
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <p className="min-w-0 text-sm font-medium break-words" dir="auto">
            {file.title}
          </p>
          <State file={file} />
        </div>
        <p className="text-xs text-pretty text-muted-foreground">
          {KINDS[file.kind]}, {FORMATS[file.format]}. {working ? "Begun" : "Made"} {formatDateTime(file.finished_at ?? file.created_at)}
          {file.status === "ready" && file.expires_at ? `, kept until ${formatDateTime(file.expires_at)}` : ""}.
          {file.run_id && insightsPageBuilt("reports") && (
            <>
              {" "}
              <Link href={`/insights/reports?run=${file.run_id}`} className={LINK}>
                Open the report
              </Link>
            </>
          )}
        </p>
        {file.error && <p className="text-xs text-pretty">{file.error.message}</p>}
        {file.notes.map((note) => (
          <p key={note} className="text-xs text-pretty text-muted-foreground">
            {note}
          </p>
        ))}
        {working && file.percent !== null && <Progress value={file.percent} className="mt-1 max-w-64" aria-label={`How much of “${file.title}” is made`} />}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {file.status === "ready" && <DownloadLink file={file} size="sm" variant="outline" aria-label={`Save it: “${file.title}” (${FORMATS[file.format]})`} />}
        <Button variant="ghost" size="icon-sm" onClick={() => (matters ? setAsking(true) : remove.mutate())} disabled={remove.isPending} aria-label={working ? `Stop making “${file.title}”` : `Delete “${file.title}” (${FORMATS[file.format]})`}>
          <Trash2 aria-hidden />
        </Button>
      </div>
      {asking && (
        <ConfirmDialog
          open
          onOpenChange={setAsking}
          title={working ? `Stop making “${file.title}”?` : `Delete “${file.title}”?`}
          description={working ? "Nothing of it is kept." : "A copy you saved on your device stays there."}
          confirmLabel={working ? "Stop" : "Delete"}
          destructive
          onConfirm={() => remove.mutateAsync().catch(() => undefined)}
        />
      )}
    </li>
  );
}
