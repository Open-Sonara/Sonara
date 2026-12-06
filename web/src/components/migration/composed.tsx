"use client";

/**
 * Sonara Migration (Phase 38), MX: the pages made of another builder's parts: Synchronization (`/migration/sync`: MP's
 * synchronization settings and cutover checklist per plan, with the state of each plan's source), Reports
 * (`/migration/reports`: MP's durable report per migration) and Rollback (`/migration/rollback`: MP's rollback preview
 * per migration). Administrators pick from everyone's migrations, each labelled with whose it is.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { usersApi } from "@/lib/api/endpoints";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { JOB_ACTIVE, JOB_STATE_LABELS, type JobView, type SourceView } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { availableParts, PLAN_PARTS } from "./parts";
import { Cutover, Report, Rollback, Sync } from "./parts/portable";
import type { JobPartProps, MigrationPart } from "./parts/types";
import { PartPanel, useCanManage } from "./shared";
import { useNames, usePlansList, useSourcesList } from "./use-names";

function Intro({ title, children }: { title: string; children: string }) {
  return (
    <div className="grid gap-1">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      <p className="text-sm text-muted-foreground">{children}</p>
    </div>
  );
}

/** Where a plan's data comes from, and what to do when its source is disconnected or has a connection problem. */
function SourceLine({ source }: { source: SourceView | null }) {
  // a removed source is explained by the synchronization part itself
  if (!source) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground" data-testid="sync-source">
      <span className="min-w-0 break-words">From {source.name}</span>
      {source.state === "disconnected" && (
        <>
          <ToneBadge tone="neutral">Disconnected</ToneBadge>
          <span>
            Nothing can be synchronized until it’s connected again.{" "}
            <Link href={`/migration/sources/${source.id}`} className="font-medium text-foreground underline underline-offset-4">
              Connect it again
            </Link>
          </span>
        </>
      )}
      {source.state === "error" && (
        <>
          <ToneBadge tone="bad">Connection problem</ToneBadge>
          <Link href={`/migration/sources/${source.id}`} className="font-medium text-foreground underline underline-offset-4">
            Check the connection
          </Link>
        </>
      )}
    </p>
  );
}

export function SyncPage() {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const plans = usePlansList(canManage);
  // disconnected sources too: their plans show how to connect them again instead of reading as removed
  const sources = useSourcesList(canManage, true);
  const parts = availableParts(PLAN_PARTS, user).filter((p) => p === Sync || p === Cutover);
  return (
    <div className="grid gap-4" data-testid="migration-sync-page">
      <Intro title="Incremental synchronization">Keep importing what changes in a source you’re moving away from, then switch over when you’re ready.</Intro>
      {plans.isPending || sources.isPending ? (
        <ListSkeleton rows={2} />
      ) : plans.isError || sources.isError ? (
        <ErrorState
          error={plans.error ?? sources.error}
          onRetry={() => {
            void plans.refetch();
            void sources.refetch();
          }}
        />
      ) : (
        (() => {
          const ready = plans.data.items.filter((p) => p.state === "ready");
          if (ready.length === 0) return <EmptyState title="No finished configurations" description="Run a migration first; its configuration can then be synchronized." />;
          return (
            <ul className="grid gap-4">
              {ready.map((plan) => {
                const source = sources.data.items.find((s) => s.id === plan.source_id) ?? null;
                return (
                  <li key={plan.id} className="grid gap-3" data-testid="sync-plan">
                    <div className="grid gap-1">
                      <h3 className="font-semibold">{plan.name}</h3>
                      <SourceLine source={source} />
                    </div>
                    {parts.map((part) => (
                      <PartPanel key={part.heading} heading={part.heading}>
                        <part.Component plan={plan} source={source} canManage={canManage} />
                      </PartPanel>
                    ))}
                  </li>
                );
              })}
            </ul>
          );
        })()
      )}
    </div>
  );
}

/** "by Sam" for someone else's migration (the name when the person may list accounts), nothing for one's own. */
export function ownerLabel(job: Pick<JobView, "owner_id">, me: UUID, names: ReadonlyMap<UUID, string>): string | null {
  if (job.owner_id === me) return null;
  if (job.owner_id === null) return "by an account that was removed";
  return `by ${names.get(job.owner_id) ?? "someone else"}`;
}

function JobPicker({ part, title, intro }: { part: MigrationPart<JobPartProps>; title: string; intro: string }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const names = useNames(canManage);
  const [chosen, setChosen] = useState<string>("");
  const jobs = useQuery({
    queryKey: [...migrationKeys.jobs, "finished-picker", { everyone: canManage }] as const,
    queryFn: () => migrationApi.jobs({ limit: 100, everyone: canManage || undefined }),
  });
  const finished = (jobs.data?.items ?? []).filter((j: JobView) => (j.kind === "import" || j.kind === "sync") && !JOB_ACTIVE.includes(j.state));
  const othersShown = finished.some((j) => j.owner_id !== null && j.owner_id !== user.id);
  // account names need users.manage; without it someone else's migration says so without a name
  const people = useQuery({
    queryKey: ["users", "list", "migration-job-owners"] as const,
    queryFn: () => usersApi.list({ limit: 200 }),
    enabled: canManage && othersShown && hasPermission(user, "users.manage"),
    staleTime: 60_000,
  });
  const owners = new Map((people.data?.items ?? []).map((p) => [p.id, p.display_name || p.username] as const));
  const job = finished.find((j) => j.id === chosen) ?? null;
  const label = (j: JobView) => {
    const owner = ownerLabel(j, user.id, owners);
    return `${names.plan(j.plan_id)?.name ?? names.source(j.source_id)?.name ?? "Migration"}, ${formatDateTime(j.finished_at ?? j.created_at)} (${JOB_STATE_LABELS[j.state]})${owner ? `, ${owner}` : ""}`;
  };
  return (
    <div className="grid gap-4">
      <Intro title={title}>{intro}</Intro>
      {jobs.isPending ? (
        <LoadingRegion label="Loading migrations">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : jobs.isError ? (
        <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
      ) : finished.length === 0 ? (
        <EmptyState title={canManage ? "Nobody has finished a migration yet" : "No finished migrations"} />
      ) : (
        <>
          <FormField label="Migration" className="max-w-md">
            {(control) => <SelectField {...control} value={chosen} onValueChange={setChosen} placeholder="Choose a migration" options={finished.map((j) => ({ value: j.id, label: label(j) }))} />}
          </FormField>
          {job && (
            <PartPanel heading={part.heading}>
              <part.Component job={job} canManage={canManage} />
            </PartPanel>
          )}
        </>
      )}
    </div>
  );
}

export function ReportsPage() {
  return (
    <div data-testid="migration-reports">
      <JobPicker part={Report} title="Reports" intro="What each migration imported, matched, skipped and couldn’t import, with downloads." />
    </div>
  );
}

export function RollbackPage() {
  return (
    <div data-testid="migration-rollback">
      <JobPicker part={Rollback} title="Rollback" intro="Undo a migration: what it created is removed unless it was changed or used since. The source is never touched." />
    </div>
  );
}
