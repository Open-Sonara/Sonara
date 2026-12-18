"use client";

/**
 * Sonara Quality (Phase 36), QS: Storage Optimization (`/quality/storage`, §52.26). Estimated savings, always labelled
 * estimated; removals only of stored streaming variants, previewed first and confirmed, through Storage's own variant
 * deletion. Everything else links to the page of Sonara that handles it. Originals are never deleted here.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HardDriveDownload, RotateCw } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import { BUILT_PAGES } from "@/lib/quality/nav";
import {
  LINK_LABELS,
  NO_SAVINGS_REASONS,
  evidenceByPlace,
  evidenceValue,
  itemCountText,
  itemHref,
  previewResult,
  previewRunning,
  previewText,
  qualityStreamingApi,
  runResult,
  runText,
  savingsText,
  streamingKeys,
  type OptimizationAction,
  type OptimizationCosts,
  type OptimizationEvidence,
  type OptimizationItem,
} from "@/lib/quality/streaming";
import type { QualityJob } from "@/lib/quality/types";
import { formatCost } from "@/lib/storage/location-display";
import { formatDateTime } from "@/lib/utils/format";

function Costs({ costs, what }: { costs: OptimizationCosts; what: string }) {
  if (costs.totals.length === 0 && costs.not_priced.length === 0) return null;
  return (
    <div className="grid gap-1 text-sm text-muted-foreground" data-testid="optimization-costs">
      {costs.totals.length > 0 && (
        <p>
          {what} cost about {costs.totals.map((t) => formatCost(t.storage_per_month, t.currency)).join(" + ")} a month to keep{" "}
          <span className="whitespace-nowrap">(estimated)</span>.
        </p>
      )}
      {costs.not_priced.length > 0 && <p>No prices set for: {costs.not_priced.join(", ")}.</p>}
    </div>
  );
}

/** The numbers an item rests on, by place. */
function Evidence({ evidence }: { evidence: readonly OptimizationEvidence[] }) {
  return (
    <div className="grid gap-2" data-testid="optimization-evidence">
      {evidenceByPlace(evidence).map((place) => (
        <div key={place.name ?? ""} className="grid min-w-0 gap-1">
          {place.name && <p className="text-sm font-medium break-words">{place.name}</p>}
          <dl className="flex min-w-0 flex-wrap gap-x-6 gap-y-1 text-sm">
            {place.entries.map((entry) => (
              <div key={entry.label} className="flex min-w-0 gap-1.5">
                <dt className="text-muted-foreground">{entry.label}</dt>
                <dd className="tabular-nums">{evidenceValue(entry)}</dd>
              </div>
            ))}
          </dl>
        </div>
      ))}
    </div>
  );
}

/** One removal: preview it (a job), then remove what it found, or cancel. */
function PreviewAction({ action, label, restored, onCheck }: { action: OptimizationAction; label: string; restored: QualityJob | null; onCheck?: () => void }) {
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const remove = useRef<HTMLButtonElement>(null);
  const id = jobId ?? restored?.id ?? null;
  const job = useQuery({
    queryKey: qualityKeys.job(id ?? ""),
    queryFn: () => qualityJobsApi.get(id!),
    enabled: Boolean(id),
    refetchInterval: (q) => (previewRunning(q.state.data) ? 2000 : false),
  });
  const start = useMutation({
    mutationFn: () => qualityStreamingApi.preview(action),
    onSuccess: (r) => {
      setJobId(r.job.id);
      queryClient.setQueryData(qualityKeys.job(r.job.id), r.job);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the preview.")),
  });
  const cancel = useMutation({
    mutationFn: () => qualityJobsApi.cancel(id!),
    onSuccess: (j) => {
      queryClient.setQueryData(qualityKeys.job(j.id), j);
      setJobId(null);
      void queryClient.invalidateQueries({ queryKey: qualityKeys.jobs });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t cancel the preview.")),
  });
  const current = id ? job.data : undefined;
  const ready = previewResult(current);
  const done = runResult(current);

  const confirm = async () => {
    try {
      const r = await qualityJobsApi.confirm(id!);
      queryClient.setQueryData(qualityKeys.job(r.job.id), r.job);
      setJobId(r.job.id);
      setConfirming(false);
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t remove them."));
    }
  };

  if (done) {
    return (
      <div className="flex flex-wrap items-center gap-2" data-testid="optimization-run">
        <p className="text-sm" role="status">
          {runText(done)}
        </p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setJobId(null);
            void queryClient.invalidateQueries({ queryKey: streamingKeys.optimization });
            void queryClient.invalidateQueries({ queryKey: qualityKeys.jobs });
            onCheck?.();
          }}
        >
          <RotateCw aria-hidden /> Check again
        </Button>
      </div>
    );
  }
  if (ready) {
    return (
      <div className="grid gap-2" data-testid="optimization-preview">
        <p className="text-sm" role="status">
          {previewText(ready)}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button ref={remove} size="sm" variant="destructive" onClick={() => setConfirming(true)} disabled={ready.count === 0}>
            Remove {ready.count.toLocaleString()}
          </Button>
          <Button size="sm" variant="outline" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
            Cancel
          </Button>
        </div>
        <ConfirmDialog
          open={confirming}
          onOpenChange={setConfirming}
          title={`Remove ${label.toLowerCase()}?`}
          description="Each variant is checked again before it’s removed: one that streams again is kept. Only stored streaming variants are removed, from this server and their copies on storage locations; original files are never touched, and Sonara makes a variant again when it’s needed."
          confirmLabel="Remove"
          destructive
          onConfirm={confirm}
          onCloseAutoFocus={(event) => {
            if (!remove.current) return;
            event.preventDefault();
            remove.current.focus();
          }}
        />
      </div>
    );
  }
  if (previewRunning(current)) {
    return (
      <p className="text-sm text-muted-foreground" role="status" data-testid="optimization-running">
        {current?.params?.confirmed ? "Removing…" : "Finding what would be removed…"}
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      {current?.state === "failed" && (
        <p className="text-sm text-destructive" role="alert">
          {current.error ?? "The preview failed."}
        </p>
      )}
      <Button size="sm" variant="outline" onClick={() => start.mutate()} disabled={start.isPending}>
        Preview removal
      </Button>
    </div>
  );
}

function ItemCard({ item, canRemove, restored, heading: Heading, onCheck }: { item: OptimizationItem; canRemove: boolean; restored: QualityJob | null; heading: "h3" | "h4"; onCheck?: () => void }) {
  const href = itemHref(item, BUILT_PAGES);
  const reason = item.savings_bytes === null ? NO_SAVINGS_REASONS[item.kind] : null;
  return (
    <li className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="optimization-item" data-kind={item.kind}>
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <Heading className="font-medium break-words">{item.label}</Heading>
          {item.available && <p className="text-sm text-muted-foreground tabular-nums">{itemCountText(item)}</p>}
        </div>
        {item.available && item.savings_bytes !== null && item.savings_bytes > 0 && <ToneBadge tone="good">{savingsText(item.savings_bytes)} (estimated)</ToneBadge>}
      </div>
      {!item.available ? (
        <p className="text-sm text-muted-foreground">{item.unavailable_reason ?? "Not available on this server."}</p>
      ) : (
        <>
          {reason && <p className="text-sm text-muted-foreground">{reason}</p>}
          {item.evidence && item.evidence.length > 0 && item.count > 0 && <Evidence evidence={item.evidence} />}
          {item.costs && <Costs costs={item.costs} what={item.kind === "idle_copies" ? "These copies" : "The extra copies"} />}
          {item.action?.type === "preview" && item.count > 0 &&
            (canRemove ? (
              <PreviewAction action={item.action.action} label={item.label} restored={restored} onCheck={onCheck} />
            ) : (
              <p className="text-sm text-muted-foreground">Removing them needs the “Manage quality” and “Manage storage” permissions.</p>
            ))}
          {item.action?.type === "link" && item.count > 0 &&
            (href ? (
              <Link href={href} className="w-fit text-sm font-medium underline-offset-4 hover:underline">
                {LINK_LABELS[item.kind] ?? "Open"}
              </Link>
            ) : (
              <p className="text-sm text-muted-foreground">Reviewed in Suspected transcodes, which isn’t on this server yet (Sonara Quality, Phase 36).</p>
            ))}
        </>
      )}
    </li>
  );
}

/** The items of a report, with the preview and the confirmation of what can be removed. `onCheck`: after a removal somebody wants new numbers. Insights shows them, too. */
export function OptimizationItems({ items, heading = "h3", onCheck }: { items: readonly OptimizationItem[]; heading?: "h3" | "h4"; onCheck?: () => void }) {
  const user = useCurrentUser();
  const canRemove = hasPermission(user, "quality.manage") && hasPermission(user, "storage.manage");
  // Previews and removals already under way (or ready), so leaving the page doesn't lose them.
  const active = useQuery({
    queryKey: qualityKeys.jobList({ kind: "optimize_preview", active: true }),
    queryFn: () => qualityJobsApi.list({ kind: "optimize_preview", active: true }),
    enabled: canRemove,
  });
  const restoredFor = (action: OptimizationAction) => active.data?.items.find((j) => j.params?.action === action) ?? null;
  return (
    <ul className="grid gap-3">
      {items.map((item) => (
        <ItemCard key={item.kind} item={item} canRemove={canRemove} restored={item.action?.type === "preview" ? restoredFor(item.action.action) : null} heading={heading} onCheck={onCheck} />
      ))}
    </ul>
  );
}

export function StorageOptimization() {
  const report = useQuery({ queryKey: streamingKeys.optimization, queryFn: () => qualityStreamingApi.optimization(), staleTime: 60_000 });
  return (
    <div className="grid min-w-0 gap-4" data-testid="storage-optimization">
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Storage optimization</h2>
          <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
            Where storage could be saved, estimated from the library’s records. Original audio is never deleted here, and a large file is never assumed unnecessary because a smaller
            one exists.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void report.refetch()} disabled={report.isFetching}>
          <RotateCw aria-hidden /> {report.isFetching ? "Checking…" : "Check again"}
        </Button>
      </div>
      {report.isPending ? (
        <LoadingRegion label="Loading storage optimization">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : report.isError ? (
        <ErrorState error={report.error} title="Couldn’t load storage optimization" onRetry={() => void report.refetch()} />
      ) : (
        <>
          <div className="grid gap-1 rounded-2xl border bg-card p-4" data-testid="optimization-summary">
            <p className="text-sm text-muted-foreground">Estimated savings</p>
            <p className="text-2xl font-semibold tracking-tight tabular-nums">{savingsText(report.data.savings_bytes)}</p>
            <p className="text-sm text-muted-foreground">{report.data.notice}</p>
            <p className="text-xs text-muted-foreground">Checked {formatDateTime(report.data.computed_at)}</p>
          </div>
          {report.data.items.every((i) => !i.available || i.count === 0) ? (
            <EmptyState icon={HardDriveDownload} title="Nothing to optimize" description="No obsolete or oversized variants, duplicated encodings, redundant or unused copies, files to archive or nearly full storage were found." />
          ) : null}
          <OptimizationItems items={report.data.items} />
        </>
      )}
    </div>
  );
}
