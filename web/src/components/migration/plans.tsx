"use client";

/**
 * Sonara Migration (Phase 38), MX: Saved configurations (`/migration/plans`) and a plan's page
 * (`/migration/plans/[id]`): what it imports and how, its account mappings (administrators, server sources) with claim
 * links, the other builders' plan panels once they work, its migrations, and starting a new run from it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArrowLeft, ChevronRight, FileCog, Pencil, Play, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { wizardHref } from "@/lib/migration/center";
import { CATEGORY_LABELS, JOB_ACTIVE, type MigrationCategory, type PlanState, type PlanView } from "@/lib/migration/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { availableParts, PLAN_PARTS } from "./parts";
import { JobStateBadge, PartPanel, Section, useCanManage } from "./shared";
import { usePlansList } from "./use-names";
import { UserMappingsEditor } from "./user-mappings";

const PLAN_STATE_LABELS: Record<PlanState, string> = { draft: "Unfinished", ready: "Ready", archived: "Archived" };

export function enabledCategories(plan: Pick<PlanView, "categories">): MigrationCategory[] {
  return (Object.entries(plan.categories) as [MigrationCategory, { enabled?: boolean } | undefined][]).filter(([, c]) => c && c.enabled !== false).map(([k]) => k);
}

export function PlansList() {
  const canManage = useCanManage();
  const [everyone, setEveryone] = useState(false);
  const plans = usePlansList(everyone);
  return (
    <div className="grid gap-4" data-testid="migration-plans">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Saved configurations</h2>
          <p className="text-sm text-muted-foreground">What to import from a source and how. Unfinished ones continue where you left off, on any device.</p>
        </div>
        <Button asChild variant="outline">
          <Link href="/migration/new">
            <Plus aria-hidden /> New migration
          </Link>
        </Button>
      </div>
      {canManage && (
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={everyone} onCheckedChange={setEveryone} aria-label="Show everyone’s configurations" />
          Everyone’s configurations
        </label>
      )}
      {plans.isPending ? (
        <LoadingRegion label="Loading configurations">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : plans.isError ? (
        <ErrorState error={plans.error} onRetry={() => void plans.refetch()} />
      ) : plans.data.items.length === 0 ? (
        <EmptyState icon={FileCog} title="No saved configurations" description="A configuration is saved as soon as you start a migration." />
      ) : (
        <ul className="grid gap-2">
          {plans.data.items.map((p) => {
            const cats = enabledCategories(p);
            return (
              <li key={p.id}>
                <Link href={p.state === "draft" ? wizardHref(p.id) : `/migration/plans/${p.id}`} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border bg-card p-3 outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="plan-row">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{p.name}</span>
                    <span className="block text-sm text-muted-foreground">
                      {cats.length ? cats.map((c) => CATEGORY_LABELS[c]).join(", ") : "Nothing chosen yet"} · changed {formatRelativeTime(p.updated_at)}
                    </span>
                  </span>
                  <ToneBadge tone={p.state === "ready" ? "good" : "neutral"}>{p.state === "draft" ? "Continue" : PLAN_STATE_LABELS[p.state]}</ToneBadge>
                  <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function PlanDetail({ id }: { id: string }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [archiving, setArchiving] = useState(false);
  const plan = useQuery({ queryKey: migrationKeys.plan(id), queryFn: () => migrationApi.plan(id) });
  const sourceId = plan.data?.source_id ?? null;
  const source = useQuery({ queryKey: migrationKeys.source(sourceId ?? ""), queryFn: () => migrationApi.source(sourceId as string), enabled: Boolean(sourceId) });
  const jobs = useQuery({ queryKey: [...migrationKeys.jobs, "plan", id] as const, queryFn: () => migrationApi.jobs({ plan_id: id, limit: 20 }) });
  const start = useMutation({
    mutationFn: () => migrationApi.createJob(id),
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.jobs });
      router.push(`/migration/jobs/${job.id}`);
    },
    onError: (error) => {
      const running = isApiError(error) ? error.details?.job_id : null;
      if (typeof running === "string") {
        toast.error("A migration from this source is already in progress.");
        router.push(`/migration/jobs/${running}`);
        return;
      }
      toast.error(errorMessage(error));
    },
  });
  const archive = useMutation({
    mutationFn: () => migrationApi.archivePlan(id),
    onSuccess: () => {
      toast.success("Archived. Its migrations stay in the history.");
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      router.push("/migration/plans");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  if (plan.isPending) {
    return (
      <LoadingRegion label="Loading the configuration">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  }
  if (plan.isError) {
    if (isApiError(plan.error) && plan.error.status === 404) return <EmptyState title="Configuration not found" description="It doesn’t exist, or it isn’t yours." />;
    return <ErrorState error={plan.error} onRetry={() => void plan.refetch()} />;
  }
  const p = plan.data;
  const s = source.data ?? null;
  const running = (jobs.data?.items ?? []).some((j) => JOB_ACTIVE.includes(j.state));
  const parts = availableParts(PLAN_PARTS, user);
  const cats = enabledCategories(p);
  const onSaved = (next: PlanView) => {
    queryClient.setQueryData(migrationKeys.plan(id), next);
    void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(id) });
  };
  return (
    <div className="grid gap-6" data-testid="migration-plan">
      <div className="grid gap-2">
        <Link href="/migration/plans" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
          <ArrowLeft className="size-4" aria-hidden /> Saved configurations
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="min-w-0 flex-1 text-xl font-semibold tracking-tight">{p.name}</h2>
          <ToneBadge tone={p.state === "ready" ? "good" : "neutral"}>{PLAN_STATE_LABELS[p.state]}</ToneBadge>
        </div>
        {p.state !== "archived" && (
          <div className="flex flex-wrap gap-2">
            {p.state === "ready" && (
              <Button onClick={() => start.mutate()} disabled={start.isPending || running}>
                <Play aria-hidden /> Run it again
              </Button>
            )}
            <Button asChild variant="outline">
              <Link href={wizardHref(p.id)}>
                <Pencil aria-hidden /> {p.state === "draft" ? "Continue" : "Change it"}
              </Link>
            </Button>
            <Button variant="ghost" onClick={() => setArchiving(true)} disabled={running}>
              <Archive aria-hidden /> Archive
            </Button>
          </div>
        )}
      </div>

      <Section id="plan-summary" title="What it imports">
        <dl className="grid gap-2 text-sm">
          <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
            <dt className="text-muted-foreground">From</dt>
            <dd>{s ? <Link href={`/migration/sources/${s.id}`} className="underline-offset-4 hover:underline">{s.name}</Link> : "The source was removed"}</dd>
          </div>
          <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
            <dt className="text-muted-foreground">Data</dt>
            <dd>{cats.length ? cats.map((c) => CATEGORY_LABELS[c]).join(", ") : "Nothing chosen yet"}</dd>
          </div>
          <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
            <dt className="text-muted-foreground">Mode</dt>
            <dd>{p.mode === "advanced" ? "Advanced" : "Simple (recommended choices)"}</dd>
          </div>
          <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
            <dt className="text-muted-foreground">Automations</dt>
            <dd>{p.automation_policy?.mode === "defer" ? "Held back, offered for approval afterwards" : p.automation_policy?.mode === "allow_selected" ? "Only the chosen workflows react" : p.automation_policy?.mode === "allow_all" ? "All automations react" : "Held back while importing"}</dd>
          </div>
          <div className="grid gap-0.5 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-3">
            <dt className="text-muted-foreground">Changed</dt>
            <dd>{formatDateTime(p.updated_at)}</dd>
          </div>
        </dl>
      </Section>

      {canManage && s?.scope === "server" && (
        <Section id="plan-users" title="Accounts">
          <UserMappingsEditor plan={p} disabled={running || p.state === "archived"} />
        </Section>
      )}

      {parts.map((part) => (
        <PartPanel key={part.heading} heading={part.heading}>
          <part.Component plan={p} source={s} canManage={canManage} disabled={running || p.state === "archived"} onSaved={onSaved} />
        </PartPanel>
      ))}

      <Section id="plan-jobs" title="Its migrations">
        {jobs.isPending ? (
          <ListSkeleton rows={2} />
        ) : jobs.isError ? (
          <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
        ) : jobs.data.items.length === 0 ? (
          <p className="text-sm text-muted-foreground">Not run yet.</p>
        ) : (
          <ul className="grid gap-2">
            {jobs.data.items.map((j) => (
              <li key={j.id}>
                <Link href={`/migration/jobs/${j.id}`} className="flex flex-wrap items-center gap-3 rounded-xl border p-3 text-sm outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
                  <span className="min-w-0 flex-1">{formatDateTime(j.finished_at ?? j.created_at)}</span>
                  <JobStateBadge state={j.state} waitingFor={j.waiting_for} />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <ConfirmDialog
        open={archiving}
        onOpenChange={setArchiving}
        title={`Archive ${p.name}?`}
        description="It’s no longer listed and can’t be run again. Its migrations, what they imported and their history stay."
        confirmLabel="Archive"
        onConfirm={() => archive.mutateAsync()}
      />
    </div>
  );
}
