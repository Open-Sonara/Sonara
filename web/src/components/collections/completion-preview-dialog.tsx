"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { bytesText, durationText, MODE_LABELS, MODE_SOURCE_LABELS, missingApi, missingKeys, moneyText, type PreviewQuota, type PreviewResult } from "@/lib/collections/missing";
import type { Collection, CollectionJob } from "@/lib/collections/types";

const POLL_MS = 1500;

function Figure({ label, value, estimated, testId }: { label: string; value: string; estimated?: boolean; testId?: string }) {
  return (
    <div className="grid min-w-0 gap-0.5 rounded-lg border bg-muted/30 px-3 py-2">
      <dt className="text-xs text-muted-foreground">
        {label}
        {estimated && <span className="sr-only"> (estimated)</span>}
      </dt>
      <dd className="font-medium tabular-nums" data-testid={testId}>
        {value}
        {estimated && (
          <span aria-hidden className="ml-1 text-xs font-normal text-muted-foreground">
            est.
          </span>
        )}
      </dd>
    </div>
  );
}

function quotaText(q: PreviewQuota): string {
  const v = (n: number | null | undefined) => (n === null || n === undefined ? "?" : q.unit === "bytes" ? bytesText(n) : n.toLocaleString("en-US"));
  if (q.minimum !== undefined && q.minimum !== null) return `${v(q.value)} free, at least ${v(q.minimum)} kept free`;
  if (q.maximum !== null) return `${v(q.value)} of ${v(q.maximum)}`;
  return "";
}

function Result({ result, collection }: { result: PreviewResult; collection: Collection }) {
  const d = result.duplicates_avoided;
  const s = result.storage;
  const blocking = result.quotas.filter((q) => q.blocks);
  return (
    <div className="grid min-w-0 gap-4" data-testid="preview-result">
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Figure label="Expected recordings" value={result.expected.recordings.toLocaleString("en-US")} testId="preview-expected" />
        <Figure label="Expected releases" value={result.expected.releases.toLocaleString("en-US")} />
        <Figure label="Expected artists" value={result.expected.artists.toLocaleString("en-US")} />
        <Figure label="Already in your library" value={result.existing.toLocaleString("en-US")} />
        <Figure label="Missing" value={result.missing.toLocaleString("en-US")} testId="preview-missing" />
        <Figure label="Would be requested" value={result.to_acquire.toLocaleString("en-US")} testId="preview-to-acquire" />
        <Figure label="Excluded" value={result.excluded.toLocaleString("en-US")} />
        <Figure label="Matches to verify" value={result.unverified.toLocaleString("en-US")} />
        <Figure label="Duplicates avoided" value={d.total.toLocaleString("en-US")} />
      </dl>
      <div className="grid gap-2">
        <h3 className="text-sm font-medium">Storage and bandwidth</h3>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          <Figure label="Local storage" value={bytesText(s.local_bytes)} estimated testId="preview-local-bytes" />
          <Figure label="Cloud storage" value={bytesText(s.cloud_bytes)} estimated />
          <Figure label="Downloads" value={bytesText(s.acquisition_bytes)} estimated />
          <Figure label="Replication uploads" value={bytesText(s.replication_bytes)} estimated />
          {result.cost.totals.map((t) => (
            <Figure key={t.currency ?? "none"} label="Added storage cost a month" value={moneyText(t.storage_per_month, t.currency)} estimated />
          ))}
        </dl>
        <p className="text-xs text-muted-foreground" data-testid="preview-notice">
          Estimates: sources don’t say how big a file is before it’s downloaded, so sizes use{" "}
          {s.basis === "acquired" ? "the average bitrate of what Sonara acquired before" : s.basis === "library" ? "your library’s average bitrate" : "160 kbps"}. {result.cost.notice}
          {result.cost.not_priced.length > 0 && ` No prices are entered for ${result.cost.not_priced.join(", ")}.`}
          {durationText(s.acquisition_seconds) && ` Downloads take ${durationText(s.acquisition_seconds)} at the bandwidth limit.`}
          {s.replication_locations.length > 0 && ` Replication rules copy new music to ${s.replication_locations.map((l) => l.name).join(", ")} when their conditions match.`}
          {!result.policies.quality_known_before_download && " Audio quality is known only once a file is downloaded."}
        </p>
      </div>
      <div className="grid gap-2">
        <h3 className="text-sm font-medium">Limits and policies</h3>
        <ul className="grid gap-1 text-sm" data-testid="preview-quotas">
          <li>
            Acquisition mode: {MODE_LABELS[result.policies.mode] ?? result.policies.mode}{" "}
            <span className="text-muted-foreground">(from {MODE_SOURCE_LABELS[result.policies.source] ?? result.policies.source})</span>
            {result.policies.profile ? ` · profile “${result.policies.profile}”` : ""}
          </li>
          <li>
            {result.policies.require_approval ? "Downloads wait for approval unless you may approve them." : "Downloads don’t need approval."} Only authorized sources are used.
            {!result.policies.requester_can_request && " Without permission to request downloads, recordings go on a wishlist."}
          </li>
          {result.quotas.map((q) => (
            <li key={q.key} className="flex flex-wrap items-center gap-2">
              <span>
                {q.label}: {quotaText(q)}
                {q.applies_to === "automatic" && <span className="text-muted-foreground"> (automatic requests only)</span>}
              </span>
              {q.blocks && <ToneBadge tone="warning">Would be reached</ToneBadge>}
            </li>
          ))}
        </ul>
        {blocking.length > 0 && (
          <p className="flex items-start gap-2 text-sm">
            <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
            Some requests would wait for a limit; they’re deferred, not dropped.
          </p>
        )}
      </div>
      {result.unavailable.count > 0 && (
        <div className="grid gap-1">
          <h3 className="text-sm font-medium">No source found for {result.unavailable.count.toLocaleString("en-US")}</h3>
          <ul className="grid gap-0.5 text-sm text-muted-foreground">
            {result.unavailable.items.map((u) => (
              <li key={u.id}>{[u.artist, u.title].filter(Boolean).join(" — ")}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-sm">
        Want fewer? Change{" "}
        <Link href={`/collections/${collection.id}`} className="underline underline-offset-4">
          the collection’s rules
        </Link>{" "}
        first: a changed collection needs a new preview.
      </p>
    </div>
  );
}

/** Preview completing a collection (§51.21), then confirm it: every size, bandwidth and cost is an estimate. */
export function CompletionPreviewDialog({ open, onOpenChange, collection }: { open: boolean; onOpenChange: (open: boolean) => void; collection: Collection }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="completion-preview">
        {open && <PreviewBody collection={collection} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function PreviewBody({ collection, onDone }: { collection: Collection; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<UUID | null>(null);
  const start = useMutation({
    mutationFn: () => missingApi.preview(collection.id),
    onSuccess: (out) => setJobId(out.job.id),
  });
  const { mutate } = start;
  useEffect(() => {
    mutate();
  }, [mutate]);
  const job = useQuery({
    queryKey: [...collectionKeys.jobs(collection.id), "preview", jobId],
    queryFn: () => collectionsApi.job(jobId!),
    enabled: Boolean(jobId),
    refetchInterval: (q) => {
      const state = (q.state.data as CollectionJob | undefined)?.state;
      return state === "queued" || state === "running" ? POLL_MS : false;
    },
  });
  const confirm = useMutation({
    mutationFn: () => missingApi.confirm(jobId!),
    onSuccess: () => {
      toast.success("Completion started: missing recordings are requested in priority order.");
      void queryClient.invalidateQueries({ queryKey: missingKeys.all });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the completion.")),
  });
  const state = job.data?.state;
  const result = state === "ready" ? (job.data?.result as unknown as PreviewResult) : null;
  return (
    <>
      <DialogHeader>
        <DialogTitle>Complete “{collection.name}”?</DialogTitle>
        <DialogDescription>What completing it would request, what it would cost in storage and bandwidth, and which limits apply. Nothing is requested until you confirm.</DialogDescription>
      </DialogHeader>
      <div aria-live="polite" aria-busy={!result && !start.isError && state !== "failed"}>
        {start.isError ? (
          <ErrorState error={start.error} title="Couldn’t start the preview" onRetry={() => mutate()} />
        ) : state === "failed" || state === "cancelled" ? (
          <ErrorState error={new Error(job.data?.error ?? "The preview stopped.")} title="The preview didn’t finish" onRetry={() => mutate()} />
        ) : result ? (
          <Result result={result} collection={collection} />
        ) : (
          <div className="grid gap-2">
            <p className="text-sm text-muted-foreground">Estimating…</p>
            <ListSkeleton rows={3} />
          </div>
        )}
      </div>
      <DialogFooter>
        <Button variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button onClick={() => confirm.mutate()} disabled={!result || confirm.isPending || result.missing === 0} data-testid="preview-confirm">
          {result && result.needs_confirmation ? `Confirm and request ${result.to_acquire.toLocaleString("en-US")}` : "Request missing recordings"}
        </Button>
      </DialogFooter>
    </>
  );
}
