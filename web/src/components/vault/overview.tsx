"use client";

/**
 * Sonara Vault (Phase 40), W1: the Vault overview (`/vault`, vault.manage): open alerts, the last good, verified and
 * restore-tested points, the next scheduled run, protection per data category, each policy's 3-2-1 assessment and
 * recovery objectives, storage, encryption and retention, and jobs in progress. People without vault.manage are sent
 * to the first section they can open. Values the server doesn't know are shown as not known, never as zero.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { DatabaseBackup } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount, formatInZone, formatMoney } from "@/lib/vault/format";
import {
  ALERT_LABELS,
  alertLink,
  CHECK_STATUS_LABELS,
  coverageTone,
  COVERAGE_STATE_LABELS,
  HEALTH_LABELS,
  JOB_KIND_LABELS,
  label,
  OBJECTIVE_STATUS_LABELS,
  objectiveTone,
  POINT_KIND_LABELS,
  POINT_STATUS_LABELS,
  PROTECTION_TARGET_LABELS,
  SEVERITY_TONE,
  VERIFICATION_LABELS,
} from "@/lib/vault/labels";
import { vaultLanding, vaultPageBuilt } from "@/lib/vault/nav";
import type { Health, Overview, PointBrief, ScheduleItem, VaultAlert, VaultJob, VaultPolicy } from "@/lib/vault/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { BackUpNowDialog } from "./back-up-now";
import { seed, useLiveJob } from "./jobs";
import { Badge, JobProgress, JobStatusBadge, Panel, QueryState, Section, StatTile } from "./shared";

/** The earliest next run among enabled policies (null: nothing is scheduled). */
export function nextRun(items: readonly ScheduleItem[]): { at: string; item: ScheduleItem } | null {
  let best: { at: string; item: ScheduleItem } | null = null;
  for (const item of items) {
    if (!item.enabled || item.needs_review) continue;
    const at = item.next_runs[0];
    if (at && (!best || Date.parse(at) < Date.parse(best.at))) best = { at, item };
  }
  return best;
}

function PointValue({ point, empty, verified }: { point: PointBrief | null; empty: string; verified?: boolean }) {
  if (!point) return <span className="text-base font-medium text-muted-foreground">{empty}</span>;
  const at = verified ? point.verified_at : (point.completed_at ?? point.created_at);
  return (
    <Link href={`/vault/points/${point.id}`} className="text-base underline-offset-4 hover:underline">
      {formatRelativeTime(at)}
    </Link>
  );
}

export function AlertList({ alerts, restoreTests = vaultPageBuilt("restoreTests") }: { alerts: VaultAlert[]; restoreTests?: boolean }) {
  if (alerts.length === 0) return <p className="text-sm text-muted-foreground">No open alerts.</p>;
  return (
    <ul className="grid gap-2" data-testid="vault-alerts">
      {alerts.map((a) => {
        const link = alertLink(a, restoreTests);
        return (
          <li key={a.id} className="grid gap-1 rounded-lg border p-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={SEVERITY_TONE[a.severity] ?? "neutral"}>{label(ALERT_LABELS, a.kind)}</Badge>
              <span className="text-xs text-muted-foreground">since {formatDateTime(a.opened_at)}</span>
            </div>
            <p>{a.message}</p>
            {link && (
              <Link href={link.href} className="w-fit text-sm font-medium text-primary underline-offset-4 hover:underline">
                {link.label}
              </Link>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function Tiles({ overview, schedule }: { overview: Overview; schedule: ScheduleItem[] | null }) {
  const next = schedule ? nextRun(schedule) : null;
  const rec = overview.protected_recordings;
  const costs = overview.estimated_costs?.totals ?? [];
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3" data-testid="vault-overview-tiles">
      <StatTile
        label="Last successful backup"
        testId="overview-last-backup"
        value={<PointValue point={overview.last_successful_backup} empty="None yet" />}
        hint={overview.last_successful_backup ? `${label(POINT_KIND_LABELS, overview.last_successful_backup.kind)} · ${label(VERIFICATION_LABELS, overview.last_successful_backup.verification)}` : "No complete recovery point yet."}
      />
      <StatTile
        label="Last verified recovery point"
        value={<PointValue point={overview.last_verified_point} empty="None verified yet" verified />}
        hint={overview.last_verified_point ? label(VERIFICATION_LABELS, overview.last_verified_point.verification) : "Verification reads the copies back to check them."}
      />
      <StatTile
        label="Last passed restore test"
        value={overview.last_restore_test ? <span className="text-base">{formatRelativeTime(overview.last_restore_test.finished_at)}</span> : <span className="text-base font-medium text-muted-foreground">None yet</span>}
        hint={overview.last_restore_test ? `Scope: ${overview.last_restore_test.scope.replace("_", " ")}` : "A restore test proves a point can be restored."}
      />
      <StatTile
        label="Next scheduled backup"
        value={
          schedule === null ? (
            <span className="text-base font-medium text-muted-foreground">Not known</span>
          ) : next ? (
            <span className="text-base">{formatInZone(next.at, next.item.timezone)}</span>
          ) : (
            <span className="text-base font-medium text-muted-foreground">Nothing scheduled</span>
          )
        }
        hint={next ? `${next.item.policy_name} · ${next.item.timezone}` : undefined}
      />
      <StatTile
        label="Protected recordings"
        value={`${formatCount(rec.protected)} of ${formatCount(rec.total)}`}
        hint={`${formatCount(rec.protected_independent)} with a copy off this server`}
      />
      <StatTile label="Unprotected files" value={formatCount(overview.unprotected_assets)} hint="Audio, video and artwork without a copy off this server." />
      <StatTile label="Backup storage used" value={formatBytes(overview.storage_usage.stored_bytes)} hint={`${formatCount(overview.storage_usage.object_count)} objects on ${formatCount(overview.storage_usage.destinations.length)} destinations`} />
      <StatTile
        label="Saved by deduplication"
        value={formatBytes(overview.dedup_savings.bytes)}
        hint={overview.dedup_savings.reused_bytes === null ? "Identical files stored once. Reuse across backups isn’t recorded yet." : "Identical files stored once, and data reused across backups."}
      />
      <StatTile label="Recovery points" value={formatCount(overview.recovery_points.total)} hint={Object.entries(overview.recovery_points.by_status).map(([s, n]) => `${formatCount(n ?? 0)} ${label(POINT_STATUS_LABELS, s).toLowerCase()}`).join(" · ") || undefined} />
      <StatTile label="Recoverable deleted items" value={formatCount(overview.recoverable_deleted_items)} hint="In the recycle bin." />
      <StatTile
        label="Storage costs this month"
        value={costs.length === 0 ? <span className="text-base font-medium text-muted-foreground">No prices set</span> : costs.map((c) => formatMoney(c.amount, c.currency)).join(" + ")}
        hint="Estimates from the prices set in Storage."
      />
    </div>
  );
}

function CategoryProtection({ health }: { health: Health }) {
  return (
    <ul className="grid gap-2 sm:grid-cols-2" data-testid="vault-category-protection">
      {health.categories.map((c) => (
        <li key={c.category} className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
          <span className="min-w-0">
            {c.label}
            {c.opt_in && !c.protected ? <span className="text-muted-foreground"> (optional)</span> : null}
          </span>
          <Badge tone={coverageTone(c.status)}>{label(COVERAGE_STATE_LABELS, c.status)}</Badge>
        </li>
      ))}
    </ul>
  );
}

function Assessments({ policies }: { policies: VaultPolicy[] }) {
  const targeted = policies.filter((p) => p.enabled && p.assessment && p.protection_target !== "none");
  return (
    <div className="grid gap-2 text-sm">
      <p className="text-muted-foreground">The whole server isn’t assessed as one; each policy with a target is checked against it.</p>
      {targeted.length === 0 ? (
        <p>No turned-on policy has a 3-2-1 target. Set one in a policy to have its copies checked.</p>
      ) : (
        <ul className="grid gap-2">
          {targeted.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2">
              <Link href={`/vault/policies/${p.id}`} className="min-w-0 font-medium underline-offset-4 hover:underline">
                {p.name}
              </Link>
              <span className="flex flex-wrap items-center gap-2">
                <span className="text-muted-foreground">{label(PROTECTION_TARGET_LABELS, p.protection_target).split(":")[0]}</span>
                <Badge tone={p.assessment?.met === "met" ? "good" : p.assessment?.met === "not_met" ? "bad" : "neutral"}>{label(CHECK_STATUS_LABELS, p.assessment?.met ?? "unknown")}</Badge>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Objectives({ overview }: { overview: Overview }) {
  const { policies } = overview.objectives;
  if (policies.length === 0) return <p className="text-sm text-muted-foreground">No turned-on policies, so there are no objectives to check.</p>;
  return (
    <ul className="grid gap-2 text-sm">
      {policies.map((p) => (
        <li key={p.policy_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2">
          <Link href={`/vault/policies/${p.policy_id}`} className="min-w-0 font-medium underline-offset-4 hover:underline">
            {p.name}
          </Link>
          <span className="flex flex-wrap items-center gap-2 text-muted-foreground">
            {p.rpo && <span>Recovery point: {label(OBJECTIVE_STATUS_LABELS, p.rpo)}</span>}
            {p.rto && <span>Recovery time: {label(OBJECTIVE_STATUS_LABELS, p.rto)}</span>}
            <Badge tone={objectiveTone(p.status)}>{label(OBJECTIVE_STATUS_LABELS, p.status)}</Badge>
          </span>
        </li>
      ))}
    </ul>
  );
}

function ActiveJob({ job: listed }: { job: VaultJob }) {
  const job = useLiveJob(listed);
  return (
    <li className="grid gap-2 rounded-lg border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{label(JOB_KIND_LABELS, job.kind)}</span>
        <JobStatusBadge job={job} />
      </div>
      <JobProgress job={job} />
    </li>
  );
}

function ActiveJobs({ jobs }: { jobs: VaultJob[] }) {
  if (jobs.length === 0) return <p className="text-sm text-muted-foreground">Nothing is running.</p>;
  return (
    <ul className="grid gap-2">
      {jobs.slice(0, 5).map((job) => (
        <ActiveJob key={job.id} job={job} />
      ))}
    </ul>
  );
}

function OverviewBody() {
  const [backUp, setBackUp] = useState(false);
  const overview = useQuery({ queryKey: opsKeys.overview, queryFn: vaultApi.overview });
  const health = useQuery({ queryKey: opsKeys.health, queryFn: vaultApi.health });
  const schedule = useQuery({ queryKey: opsKeys.schedule, queryFn: () => vaultApi.schedule(3) });
  const policies = useQuery({ queryKey: opsKeys.policies, queryFn: vaultApi.policies });
  const queryClient = useQueryClient();
  const jobs = useQuery({
    queryKey: opsKeys.jobList({ active: true }),
    queryFn: async () => {
      const page = await vaultApi.jobs({ active: true, limit: 100 });
      return { ...page, items: seed(queryClient, page.items) };
    },
  });
  const encryption = overview.data?.encryption;
  const retention = overview.data?.retention;
  return (
    <div className="grid gap-8" data-testid="vault-overview">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold tracking-tight">Overview</h2>
        <Button onClick={() => setBackUp(true)} disabled={!policies.data} data-testid="backup-now">
          <DatabaseBackup aria-hidden /> Back up now
        </Button>
      </div>
      {backUp && policies.data && <BackUpNowDialog open={backUp} onOpenChange={setBackUp} policies={policies.data.items} />}
      <QueryState query={overview} label="Loading the overview" errorTitle="Couldn’t load the Vault overview" rows={4}>
        {(data) => (
          <>
            <Section id="alerts" title="Open alerts" description={data.warnings.alerts.length > 0 ? `${formatCount(data.warnings.alerts.length)} shown, newest first.` : undefined}>
              <AlertList alerts={data.warnings.alerts} />
            </Section>
            <Tiles overview={data} schedule={schedule.isError ? null : (schedule.data?.items ?? [])} />
          </>
        )}
      </QueryState>
      <Section id="categories" title="Protection by kind of data" description="Whether a turned-on policy backs up each kind of data, from the newest points.">
        <QueryState query={health} label="Loading protection" errorTitle="Couldn’t load protection by kind of data">
          {(data) => <CategoryProtection health={data} />}
        </QueryState>
      </Section>
      <Section id="three-two-one" title="3-2-1 assessment">
        {policies.isError ? <ErrorState error={policies.error} title="Couldn’t load the policies" onRetry={() => void policies.refetch()} /> : policies.data ? <Assessments policies={policies.data.items} /> : null}
      </Section>
      {overview.data && (
        <>
          <Section id="objectives" title="Recovery objectives" description="How old the newest point may be (recovery point objective) and how long a restore may take (recovery time objective), per policy.">
            <Objectives overview={overview.data} />
          </Section>
          <Section id="storage" title="Destinations, encryption and retention">
            <Panel>
              <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
                <div>
                  <dt className="text-muted-foreground">Destinations</dt>
                  <dd className="font-medium">
                    {formatCount(overview.data.destination_health.total)} ({formatCount(overview.data.destination_health.independent)} independent of this server)
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Health</dt>
                  <dd className="font-medium">
                    {Object.entries(overview.data.destination_health.by_health)
                      .map(([h, n]) => `${formatCount(n ?? 0)} ${label(HEALTH_LABELS, h).toLowerCase()}`)
                      .join(", ") || "No destinations turned on"}
                  </dd>
                </div>
                {encryption && (
                  <div>
                    <dt className="text-muted-foreground">Encrypted destinations</dt>
                    <dd className="font-medium">
                      {formatCount(encryption.destinations_encrypted)} of {formatCount(encryption.destinations_total)}
                    </dd>
                  </div>
                )}
                {encryption && (
                  <div>
                    <dt className="text-muted-foreground">Keys without a recovery copy</dt>
                    <dd className="font-medium">
                      {encryption.without_recovery_path === 0 ? (
                        "None"
                      ) : (
                        <Link href="/vault/settings#keys" className="text-destructive underline-offset-4 hover:underline">
                          {formatCount(encryption.without_recovery_path)}: export a recovery kit
                        </Link>
                      )}
                    </dd>
                  </div>
                )}
                {retention && (
                  <div>
                    <dt className="text-muted-foreground">Expiring within 7 days</dt>
                    <dd className="font-medium">{formatCount(retention.expiring_within_7_days)}</dd>
                  </div>
                )}
                {retention && (
                  <div>
                    <dt className="text-muted-foreground">Pinned or held</dt>
                    <dd className="font-medium">
                      {formatCount(retention.pinned)} pinned, {formatCount(retention.held)} held
                    </dd>
                  </div>
                )}
              </dl>
            </Panel>
          </Section>
        </>
      )}
      <Section id="active-jobs" title="Jobs in progress" action={<Link href="/vault/jobs" className="text-sm font-medium text-primary underline-offset-4 hover:underline">All jobs</Link>}>
        <QueryState query={jobs} label="Loading jobs" errorTitle="Couldn’t load jobs in progress" rows={1}>
          {(data) => <ActiveJobs jobs={data.items} />}
        </QueryState>
      </Section>
    </div>
  );
}

/** `/vault`: the overview for people with vault.manage; others go to the first section they may open. */
export function VaultOverview() {
  const user = useCurrentUser();
  const router = useRouter();
  const manager = hasPermission(user, "vault.manage");
  const landing = manager ? "/vault" : vaultLanding(user);
  useEffect(() => {
    if (!manager && landing) router.replace(landing);
  }, [manager, landing, router]);
  if (manager) return <OverviewBody />;
  if (landing) return null;
  return <EmptyState title="There’s nothing in Vault for your account yet" description="Ask an administrator if you need access to backups or recovery." />;
}
