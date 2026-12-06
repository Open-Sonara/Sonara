"use client";

/**
 * Sonara Migration (Phase 38), MX: the pages made of another builder's parts: Synchronization (`/migration/sync`: MP's
 * synchronization settings and cutover checklist per plan), Reports (`/migration/reports`: MP's durable report per
 * migration) and Rollback (`/migration/rollback`: MP's rollback preview per migration). Each is listed only while its
 * part works (`lib/migration/built/center.ts`); opened directly before that, it says so instead of showing nothing.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { JOB_ACTIVE, JOB_STATE_LABELS, type JobView } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { availableParts, JOB_PARTS, PLAN_PARTS } from "./parts";
import { Cutover, Report, Rollback, Sync } from "./parts/portable";
import type { JobPartProps, MigrationPart } from "./parts/types";
import { NotBuilt, PartPanel, useCanManage } from "./shared";
import { useNames, usePlansList, useSourcesList } from "./use-names";

function Intro({ title, children }: { title: string; children: string }) {
  return (
    <div className="grid gap-1">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      <p className="text-sm text-muted-foreground">{children}</p>
    </div>
  );
}

export function SyncPage() {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const plans = usePlansList(canManage);
  const sources = useSourcesList(canManage, false);
  const parts = availableParts(PLAN_PARTS, user).filter((p) => p === Sync || p === Cutover);
  return (
    <div className="grid gap-4" data-testid="migration-sync">
      <Intro title="Incremental synchronization">Keep importing what changes in a source you’re moving away from, then switch over when you’re ready.</Intro>
      {parts.length === 0 ? (
        <NotBuilt title="Synchronization isn’t available on this server yet">It comes with Sonara Migration (Phase 38) once its synchronization part is built.</NotBuilt>
      ) : plans.isPending || sources.isPending ? (
        <ListSkeleton rows={2} />
      ) : plans.isError ? (
        <ErrorState error={plans.error} onRetry={() => void plans.refetch()} />
      ) : (
        (() => {
          const ready = plans.data.items.filter((p) => p.state === "ready");
          if (ready.length === 0) return <EmptyState title="No finished configurations" description="Run a migration first; its configuration can then be synchronized." />;
          return (
            <ul className="grid gap-4">
              {ready.map((plan) => {
                const source = sources.data?.items.find((s) => s.id === plan.source_id) ?? null;
                return (
                  <li key={plan.id} className="grid gap-3">
                    <h3 className="font-semibold">{plan.name}</h3>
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

function JobPicker({ part, title, intro, missing }: { part: MigrationPart<JobPartProps>; title: string; intro: string; missing: string }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const names = useNames(false);
  const [chosen, setChosen] = useState<string>("");
  const jobs = useQuery({ queryKey: [...migrationKeys.jobs, "finished-picker"] as const, queryFn: () => migrationApi.jobs({ limit: 100 }) });
  const shown = availableParts(JOB_PARTS, user).includes(part);
  const finished = (jobs.data?.items ?? []).filter((j: JobView) => (j.kind === "import" || j.kind === "sync") && !JOB_ACTIVE.includes(j.state));
  const job = finished.find((j) => j.id === chosen) ?? null;
  return (
    <div className="grid gap-4">
      <Intro title={title}>{intro}</Intro>
      {!shown ? (
        <NotBuilt title={missing}>It comes with Sonara Migration (Phase 38) once that part is built.</NotBuilt>
      ) : jobs.isPending ? (
        <LoadingRegion label="Loading migrations">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : jobs.isError ? (
        <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
      ) : finished.length === 0 ? (
        <EmptyState title="No finished migrations" />
      ) : (
        <>
          <FormField label="Migration" className="max-w-md">
            {(control) => (
              <SelectField
                {...control}
                value={chosen}
                onValueChange={setChosen}
                placeholder="Choose a migration"
                options={finished.map((j) => ({ value: j.id, label: `${names.plan(j.plan_id)?.name ?? names.source(j.source_id)?.name ?? "Migration"}, ${formatDateTime(j.finished_at ?? j.created_at)} (${JOB_STATE_LABELS[j.state]})` }))}
              />
            )}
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
      <JobPicker part={Report} title="Reports" intro="What each migration imported, matched, skipped and couldn’t import, with downloads." missing="Migration reports aren’t available on this server yet" />
    </div>
  );
}

export function RollbackPage() {
  return (
    <div data-testid="migration-rollback">
      <JobPicker part={Rollback} title="Rollback" intro="Undo a migration: what it created is removed unless it was changed or used since. The source is never touched." missing="Rolling back migrations isn’t available on this server yet" />
    </div>
  );
}
