"use client";

/**
 * Sonara Insights (Phase 43), W5: the limits for how long data is kept, for administrators: what those in the form would
 * take from this server (`GET /insights/retention/preview`, before anything is saved), the question before a shorter one is
 * saved, and applying them now instead of once a day (`POST /insights/retention/run`).
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { retryInsights } from "@/lib/insights/api";
import type { InsightsRetention } from "@/lib/insights/settings";
import type { InsightsJob } from "@/lib/insights/types";
import { useStartedJob } from "@/lib/insights/w3/hooks";
import { deletingApi, deletingKeys, limitsOf, type RetentionFound, partsOf, type RetentionKey, takenBy } from "@/lib/insights/w5/deleting";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { formatDateTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { DeletionDialog } from "./deletion-dialog";

/** What limits would take; asked again for every change of them. */
export function useLimitsPreview(limits: InsightsRetention, enabled: boolean) {
  const asked = JSON.stringify(limitsOf(limits));
  const settled = useDebouncedValue(asked, 500);
  const query = useQuery({
    queryKey: deletingKeys.limits(JSON.parse(settled)),
    queryFn: ({ signal }) => deletingApi.previewRetention(JSON.parse(settled), signal),
    enabled,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    retry: retryInsights,
  });
  return { ...query, waiting: asked !== settled || query.isPlaceholderData };
}

export type LimitsPreview = ReturnType<typeof useLimitsPreview>;

/** What goes ("14 plays from before November 2025 would be summarized."); `open`: with what ends for them in full view. */
function Taken({ items, open }: { items: readonly RetentionFound[]; open: boolean }) {
  return (
    <ul className="grid gap-3 text-sm text-pretty">
      {items.map((item) => {
        const { goes, after, stays } = partsOf(item);
        const ends = (
          <ul className="grid list-disc gap-0.5 pl-4">
            {after.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        );
        return (
          <li key={item.key} className="grid gap-1.5" data-testid={`limit-takes-${item.key}`}>
            <p>
              <span className="font-medium">{item.label}:</span> {goes}
            </p>
            {after.length > 0 &&
              (open ? (
                <div className="grid gap-1 text-muted-foreground">
                  <p>For that time these no longer work:</p>
                  {ends}
                </div>
              ) : (
                <details className="text-muted-foreground">
                  <summary className="w-fit cursor-pointer rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">What no longer works for that time</summary>
                  <div className="pt-1">{ends}</div>
                </details>
              ))}
            {stays && <p className="text-muted-foreground">{stays}</p>}
          </li>
        );
      })}
    </ul>
  );
}

const RESULTS: Partial<Record<RetentionKey, [one: string, many: string]>> = {
  play_details: ["play lost its details", "plays lost their details"],
  raw_plays: ["play was summarized", "plays were summarized"],
  sessions: ["session of summarized plays went", "sessions of summarized plays went"],
  transfers: ["row of traffic lost whose it was", "rows of traffic lost whose they were"],
};

/** "1,204 plays were summarized, 3 sessions of summarized plays went"; null when nothing did. */
export function doneText(result: Record<string, unknown>): string | null {
  const parts = Object.entries(RESULTS).flatMap(([key, [one, many]]) => {
    const n = Number(result[`${key}_count`] ?? 0);
    return n > 0 ? [`${n.toLocaleString("en-US")} ${n === 1 ? one : many}`] : [];
  });
  return parts.length ? parts.join(", ") : null;
}

function Run({ job }: { job: InsightsJob }) {
  if (job.status === "failed") return <span className="text-destructive">Applying them didn’t work. {job.error ?? "It’s tried again by itself."}</span>;
  if (job.status === "cancelled") return <>Applying them was stopped. It goes on by itself.</>;
  if (job.status !== "completed") return <>Being applied now{job.percent !== null ? `: ${Math.round(job.percent)}%` : "…"}</>;
  return (
    <>
      Last applied {formatDateTime(job.finished_at)}: {doneText(job.result) ?? "nothing was older than the limits"}.
    </>
  );
}

const EFFECT = "limits-effect";

/** Below the limits: what they take, and applying the saved ones now. */
export function LimitsEffect({ draft, saved, on, valid, preview }: { draft: InsightsRetention; saved: InsightsRetention; on: boolean; valid: boolean; preview: LimitsPreview }) {
  const queryClient = useQueryClient();
  const title = useId();
  const [asked, setAsked] = useState<string | null>(null);
  const started = useStartedJob(asked).data;
  const run = useMutation({ mutationFn: deletingApi.applyRetention, onSuccess: ({ job }) => setAsked(job.id) });
  const over = started?.status === "completed";
  useEffect(() => {
    if (over) void queryClient.invalidateQueries({ queryKey: deletingKeys.retention });
  }, [over, queryClient]);
  const changed = JSON.stringify(draft) !== JSON.stringify(saved);
  if (!on) return <p id={EFFECT} tabIndex={-1} className="border-t pt-4 text-sm text-pretty text-muted-foreground outline-none">While Insights is off, Sonara can’t say what a limit would take. The limits are applied all the same.</p>;
  const taken = preview.data ? takenBy(preview.data, draft) : [];
  const job = started ?? preview.data?.last_run ?? null;
  const running = job !== null && !["completed", "failed", "cancelled"].includes(job.status);
  return (
    <div id={EFFECT} tabIndex={-1} role="group" aria-labelledby={title} className="grid min-w-0 gap-3 border-t pt-4 outline-none" data-testid="limits-effect">
      <h4 id={title} className="text-sm font-semibold">{changed ? "What the new limits would take" : "What goes next"}</h4>
      {!valid ? (
        <p className="text-sm text-muted-foreground">This is counted once every limit is within its range.</p>
      ) : preview.isError && !preview.waiting ? (
        <ErrorState error={preview.error} title="Couldn’t count what the limits would take" onRetry={() => void preview.refetch()} />
      ) : !preview.data ? (
        <LoadingRegion label="Counting what the limits would take">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : (
        <div className={cn("transition-opacity", preview.waiting && "opacity-60")} aria-busy={preview.waiting}>
          {taken.length > 0 ? <Taken items={taken} open={false} /> : <p className="text-sm text-muted-foreground">Nothing: there is nothing older than these limits.</p>}
        </div>
      )}
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
        <Button type="button" variant="outline" size="sm" disabled={changed || run.isPending || running} onClick={() => run.mutate()} data-testid="limits-apply">
          Apply now
        </Button>
        <p role="status" className="min-w-0 text-sm text-pretty text-muted-foreground">
          {run.isError ? (
            <span className="text-destructive">{errorMessage(run.error, "Couldn’t apply them.")}</span>
          ) : changed ? (
            "Save the limits first. They’re applied once a day."
          ) : job ? (
            <Run job={job} />
          ) : (
            "The saved limits are applied once a day."
          )}
        </p>
      </div>
    </div>
  );
}

/** Before shorter limits are saved: what goes with them, and that it doesn't come back. */
export function ShorterLimits({ keys, draft, on, preview, save, onClose }: { keys: readonly RetentionKey[]; draft: InsightsRetention; on: boolean; preview: LimitsPreview; save: () => Promise<unknown>; onClose: () => void }) {
  const taken = preview.data && !preview.waiting ? takenBy(preview.data, draft).filter((item) => keys.includes(item.key)) : [];
  const known = on && preview.data !== undefined && !preview.waiting && !preview.isError;
  return (
    <DeletionDialog
      testId="shorter-limits"
      title="Save shorter limits?"
      description={`What is older goes the next time they’re applied, within a day. It can’t be undone${keys.includes("raw_plays") ? ": single plays that were summarized don’t come back, even if you keep them for good later" : ""}.`}
      confirmLabel="Save settings"
      busyLabel="Saving…"
      waiting={on && preview.waiting}
      send={save}
      onDone={() => undefined}
      focusInstead={() => document.getElementById(EFFECT)} // “Save” is off then
      onClose={onClose}
    >
      {known ? (
        taken.length > 0 ? (
          <Taken items={taken} open />
        ) : (
          <p>Nothing is older than these limits yet. From now on things go once they are.</p>
        )
      ) : (
        <p>{on && preview.waiting ? "Counting what would go…" : "Sonara can’t say now how much that is."}</p>
      )}
    </DeletionDialog>
  );
}
