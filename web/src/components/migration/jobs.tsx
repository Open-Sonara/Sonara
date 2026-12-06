"use client";

/**
 * Sonara Migration (Phase 38), MX: Active jobs (`/migration/jobs`) and Migration history (`/migration/history`): one's
 * own migrations, newest first (administrators can switch to everyone's), with a link to each job's page.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { ArrowRightLeft, ChevronRight, History, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { type JobFilters, migrationApi, migrationKeys } from "@/lib/migration/api";
import { plural } from "@/lib/migration/center";
import { JOB_STATE_LABELS, JOB_STATES, type JobKind, type JobState, type JobView } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { JobStateBadge, useCanManage } from "./shared";
import { useNames } from "./use-names";

const KIND_LABELS: Record<JobKind, string> = { import: "Migration", sync: "Synchronization", rollback: "Rollback", export_bundle: "Bundle export" };

function JobRow({ job, name, sourceName }: { job: JobView; name: string; sourceName: string | null }) {
  const c = job.counters;
  const outcome = [c.imported ? plural(c.imported, "imported item") : null, c.matched ? plural(c.matched, "match", "matches") : null, c.failed ? plural(c.failed, "failure") : null, job.open_reviews ? `${job.open_reviews} to review` : null].filter(Boolean).join(", ");
  return (
    <li>
      <Link href={`/migration/jobs/${job.id}`} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border bg-card p-3 outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="job-row">
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium">{name}</span>
          <span className="block text-sm text-muted-foreground">
            {KIND_LABELS[job.kind]}
            {sourceName && sourceName !== name ? ` from ${sourceName}` : ""} · {formatDateTime(job.finished_at ?? job.created_at)}
            {outcome ? ` · ${outcome}` : ""}
          </span>
        </span>
        <JobStateBadge state={job.state} waitingFor={job.waiting_for} />
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
      </Link>
    </li>
  );
}

export function JobsList({ mode }: { mode: "active" | "history" }) {
  const canManage = useCanManage();
  const [everyone, setEveryone] = useState(false);
  const [state, setState] = useState<JobState | "any">("any");
  const [kind, setKind] = useState<JobKind | "any">("any");
  const names = useNames(everyone);
  const filters: JobFilters = mode === "active" ? { active: true, everyone: everyone || undefined, limit: 50 } : { everyone: everyone || undefined, state: state === "any" ? undefined : state, kind: kind === "any" ? undefined : kind, limit: 50 };
  const jobs = useInfiniteQuery({
    queryKey: [...migrationKeys.jobs, mode, filters] as const,
    queryFn: ({ pageParam }) => migrationApi.jobs({ ...filters, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: mode === "active" ? 15_000 : false,
  });
  const items = jobs.data?.pages.flatMap((p) => p.items) ?? [];
  const title = mode === "active" ? "Active jobs" : "Migration history";
  return (
    <div className="grid gap-4" data-testid={mode === "active" ? "migration-jobs" : "migration-history"}>
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-muted-foreground">
          {mode === "active" ? "Migrations that are running, waiting, paused or waiting for your approval." : "Every migration, synchronization and rollback, newest first. Open one for its results."}
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        {mode === "history" && (
          <>
            <FormField label="State" className="w-full sm:w-56">
              {(control) => <SelectField {...control} value={state} onValueChange={setState} options={[{ value: "any", label: "Any state" }, ...JOB_STATES.map((s) => ({ value: s, label: JOB_STATE_LABELS[s] }))]} />}
            </FormField>
            <FormField label="Kind" className="w-full sm:w-56">
              {(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={[{ value: "any", label: "Any kind" }, ...(Object.keys(KIND_LABELS) as JobKind[]).map((k) => ({ value: k, label: KIND_LABELS[k] }))]} />}
            </FormField>
          </>
        )}
        {canManage && (
          <label className="ml-auto flex items-center gap-2 text-sm">
            <Switch checked={everyone} onCheckedChange={setEveryone} aria-label="Show everyone’s migrations" />
            Everyone’s migrations
          </label>
        )}
      </div>
      {jobs.isPending ? (
        <LoadingRegion label={`Loading ${title.toLowerCase()}`}>
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : jobs.isError ? (
        <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={mode === "active" ? ArrowRightLeft : History}
          title={mode === "active" ? "No migration is in progress" : "No migrations yet"}
          description={mode === "active" ? "Start one from a source you connect: you see a preview before anything is imported." : undefined}
          action={
            <Button asChild variant="outline">
              <Link href="/migration/new">
                <Plus aria-hidden /> New migration
              </Link>
            </Button>
          }
        />
      ) : (
        <>
          <ul className="grid gap-2">
            {items.map((job) => {
              const plan = names.plan(job.plan_id);
              const source = names.source(job.source_id);
              return <JobRow key={job.id} job={job} name={plan?.name ?? source?.name ?? KIND_LABELS[job.kind]} sourceName={source?.name ?? null} />;
            })}
          </ul>
          {jobs.hasNextPage && (
            <div>
              <Button variant="outline" onClick={() => void jobs.fetchNextPage()} disabled={jobs.isFetchingNextPage}>
                Show more
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
