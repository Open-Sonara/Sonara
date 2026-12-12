"use client";

/**
 * Sonara Vault (Phase 40), W1: Vault jobs (`/vault/jobs`, vault.use: everyone's with vault.manage, else the ones you
 * started): jobs in progress with live progress (each job refreshes on its own `vault.job` events), why a job waits,
 * cancel, pause and resume, and every job newest first with filters.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { CircleStop, ListChecks, Pause, Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { opsKeys, vaultApi, vaultKeys, type JobFilters } from "@/lib/vault/api";
import { formatSeconds } from "@/lib/vault/format";
import { JOB_KIND_LABELS, JOB_STATUS_LABELS, label, ORIGIN_LABELS } from "@/lib/vault/labels";
import { JOB_KINDS, JOB_STATUSES, type JobKind, type JobStatus, type VaultJob } from "@/lib/vault/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { JobProgress, JobStatusBadge, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

const FINAL = new Set(["completed", "failed", "cancelled"]);
const ANY = "any";

/** Which controls a job offers (the server's rules: cancel until it ends, pause while queued, waiting or running, resume when paused or pausing). */
export function jobControls(job: Pick<VaultJob, "status" | "cancel_requested" | "pause_requested">): { cancel: boolean; pause: boolean; resume: boolean } {
  if (FINAL.has(job.status)) return { cancel: false, pause: false, resume: false };
  return {
    cancel: !job.cancel_requested,
    pause: (job.status === "queued" || job.status === "waiting" || job.status === "running") && !job.pause_requested && !job.cancel_requested,
    resume: job.status === "paused" || (job.status === "running" && job.pause_requested),
  };
}

/** Keeps each job's own query (refreshed by its realtime events) in step with a list that was just fetched. */
export function seed(queryClient: QueryClient, jobs: VaultJob[]): VaultJob[] {
  for (const job of jobs) queryClient.setQueryData(vaultKeys.job(job.id), job);
  return jobs;
}

function JobLinks({ job }: { job: VaultJob }) {
  const manager = useVaultPermission("vault.manage");
  const restorer = useVaultPermission("vault.restore");
  const links: { href: string; text: string }[] = [];
  if (job.point_id && restorer) links.push({ href: `/vault/points/${job.point_id}`, text: "Recovery point" });
  if (job.policy_id && manager) links.push({ href: `/vault/policies/${job.policy_id}`, text: "Policy" });
  if (job.operation_id) links.push({ href: `/vault/operations?id=${job.operation_id}`, text: "Protected operation" });
  if (links.length === 0) return null;
  return (
    <p className="flex flex-wrap gap-3">
      {links.map((l) => (
        <Link key={l.href} href={l.href} className="font-medium text-primary underline-offset-4 hover:underline">
          {l.text}
        </Link>
      ))}
    </p>
  );
}

/** A listed job, kept current by its own `vault.job` events (progress included). */
export function useLiveJob(listed: VaultJob): VaultJob {
  const live = useQuery({ queryKey: vaultKeys.job(listed.id), queryFn: () => vaultApi.job(listed.id), initialData: listed, staleTime: Number.POSITIVE_INFINITY });
  return live.data ?? listed;
}

export function JobCard({ job: listed }: { job: VaultJob }) {
  const queryClient = useQueryClient();
  const job = useLiveJob(listed);
  const [cancelling, setCancelling] = useState(false);
  const control = useMutation({
    mutationFn: (action: "pause" | "resume") => (action === "pause" ? vaultApi.pauseJob(job.id) : vaultApi.resumeJob(job.id)),
    onSuccess: async (next) => {
      queryClient.setQueryData(vaultKeys.job(next.id), next);
      await queryClient.invalidateQueries({ queryKey: [...vaultKeys.jobs, "list"] });
    },
    onError: (error) => toast.error(errorMessage(error, "That didn’t work.")),
  });
  const controls = jobControls(job);
  const name = label(JOB_KIND_LABELS, job.kind);
  const duration = job.started_at && job.finished_at ? (Date.parse(job.finished_at) - Date.parse(job.started_at)) / 1000 : null;
  return (
    <li className="grid gap-2 rounded-lg border p-3 text-sm" data-testid="vault-job">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{name}</span>
        <JobStatusBadge job={job} />
        <span className="text-xs text-muted-foreground">{label(ORIGIN_LABELS, job.origin)}</span>
      </div>
      <p className="text-muted-foreground">
        Created {formatRelativeTime(job.created_at)}
        {job.started_at ? ` · started ${formatDateTime(job.started_at)}` : ""}
        {job.finished_at ? ` · finished ${formatDateTime(job.finished_at)}` : ""}
        {duration !== null && duration >= 0 ? ` · took ${formatSeconds(duration)}` : ""}
        {job.attempts > 1 ? ` · attempt ${job.attempts}` : ""}
      </p>
      {job.status === "waiting" && job.waiting_for === "retry" && job.next_attempt_at && <p className="text-muted-foreground">Tries again {formatRelativeTime(job.next_attempt_at)}.</p>}
      {!FINAL.has(job.status) && <JobProgress job={job} />}
      {job.error && <p className="text-destructive">{job.error}</p>}
      <JobLinks job={job} />
      {(controls.cancel || controls.pause || controls.resume) && (
        <div className="flex flex-wrap gap-2">
          {controls.pause && (
            <Button size="sm" variant="outline" onClick={() => control.mutate("pause")} disabled={control.isPending} aria-label={`Pause the ${name.toLowerCase()} job`}>
              <Pause aria-hidden /> Pause
            </Button>
          )}
          {controls.resume && (
            <Button size="sm" variant="outline" onClick={() => control.mutate("resume")} disabled={control.isPending} aria-label={`Resume the ${name.toLowerCase()} job`}>
              <Play aria-hidden /> Resume
            </Button>
          )}
          {controls.cancel && (
            <Button size="sm" variant="ghost" onClick={() => setCancelling(true)} aria-label={`Cancel the ${name.toLowerCase()} job`}>
              <CircleStop aria-hidden /> Cancel
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={cancelling}
        onOpenChange={setCancelling}
        title={`Cancel this ${name.toLowerCase()} job?`}
        description={job.status === "running" ? "It stops at its next checkpoint. You can start it again later." : "It won’t run. You can start it again later."}
        confirmLabel="Cancel job"
        destructive
        onConfirm={async () => {
          try {
            const next = await vaultApi.cancelJob(job.id);
            queryClient.setQueryData(vaultKeys.job(next.id), next);
          } catch (error) {
            toast.error(errorMessage(error, "The job couldn’t be cancelled."));
            throw error;
          }
          await queryClient.invalidateQueries({ queryKey: [...vaultKeys.jobs, "list"] });
        }}
      />
    </li>
  );
}

function ActiveJobs() {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: opsKeys.jobList({ active: true }),
    queryFn: async () => {
      const page = await vaultApi.jobs({ active: true, limit: 100 });
      return { ...page, items: seed(queryClient, page.items) };
    },
  });
  return (
    <QueryState query={query} label="Loading jobs in progress" errorTitle="Couldn’t load the jobs in progress" rows={2}>
      {(data) =>
        data.items.length === 0 ? (
          <EmptyState icon={ListChecks} title="Nothing is running" description="Backups, verifications, restores and other Vault work show up here while they run." />
        ) : (
          <ul className="grid gap-2" data-testid="vault-active-jobs">
            {data.items.map((job) => (
              <JobCard key={job.id} job={job} />
            ))}
          </ul>
        )
      }
    </QueryState>
  );
}

function History() {
  const queryClient = useQueryClient();
  const [filters, setFilters] = useState<Omit<JobFilters, "cursor">>({});
  const query = useInfiniteQuery({
    queryKey: opsKeys.jobList(filters),
    queryFn: async ({ pageParam }) => {
      const page = await vaultApi.jobs({ ...filters, limit: 25, cursor: pageParam });
      return { ...page, items: seed(queryClient, page.items) };
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  return (
    <div className="grid gap-3">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" role="group" aria-label="Filter jobs">
        <FormField label="Kind">
          {(c) => (
            <SelectField
              {...c}
              value={filters.kind ?? ANY}
              onValueChange={(v) => setFilters((f) => ({ ...f, kind: v === ANY ? undefined : (v as JobKind) }))}
              options={[{ value: ANY, label: "Any kind" }, ...JOB_KINDS.map((k) => ({ value: k, label: label(JOB_KIND_LABELS, k) }))]}
            />
          )}
        </FormField>
        <FormField label="Status">
          {(c) => (
            <SelectField
              {...c}
              value={filters.status ?? ANY}
              onValueChange={(v) => setFilters((f) => ({ ...f, status: v === ANY ? undefined : (v as JobStatus) }))}
              options={[{ value: ANY, label: "Any status" }, ...JOB_STATUSES.map((k) => ({ value: k, label: label(JOB_STATUS_LABELS, k) }))]}
            />
          )}
        </FormField>
      </div>
      <QueryState query={query} label="Loading jobs" errorTitle="Couldn’t load the jobs">
        {(data) => {
          const jobs = data.pages.flatMap((p) => p.items);
          if (jobs.length === 0) return <p className="text-sm text-muted-foreground">No jobs match.</p>;
          return (
            <div className="grid gap-3">
              <ul className="grid gap-2">
                {jobs.map((job) => (
                  <JobCard key={job.id} job={job} />
                ))}
              </ul>
              {query.hasNextPage && (
                <Button variant="outline" className="justify-self-start" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                  {query.isFetchingNextPage ? "Loading…" : "Show more"}
                </Button>
              )}
            </div>
          );
        }}
      </QueryState>
    </div>
  );
}

function JobsBody() {
  const manager = useVaultPermission("vault.manage");
  return (
    <div className="grid gap-8">
      <Section id="active" title="In progress" description={manager ? "Every Vault job that is queued, running, waiting or paused." : "The Vault jobs you started that are queued, running, waiting or paused."}>
        <ActiveJobs />
      </Section>
      <Section id="history" title="All jobs" description="Newest first.">
        <History />
      </Section>
    </div>
  );
}

export function JobsPage() {
  return (
    <VaultPage permission="vault.use">
      <JobsBody />
    </VaultPage>
  );
}
