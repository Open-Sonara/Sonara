"use client";

/**
 * Sonara Migration (Phase 38), MX: small pieces the Migration center's pages share: state badges, the progress line
 * with the measured speed and time left, the capability level chip, section headings, "not built yet" notices and
 * the composition slots' frame.
 */
import type { LucideIcon } from "lucide-react";
import { Hammer } from "lucide-react";
import type { ReactNode } from "react";
import { Progress } from "@/components/ui/progress";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { etaText, type JobMetrics, jobTone, speedText, WAITING_LABELS } from "@/lib/migration/center";
import type { JobState, JobWaitingFor, SupportLevel } from "@/lib/migration/types";
import { JOB_STATE_LABELS, SUPPORT_LABELS } from "@/lib/migration/types";
import { formatBytes } from "@/lib/utils/format";
import { cn } from "@/lib/utils";

/** Whether the signed-in person administers migrations (`migration.manage`). */
export function useCanManage(): boolean {
  return hasPermission(useCurrentUser(), "migration.manage");
}

export function JobStateBadge({ state, waitingFor }: { state: JobState; waitingFor?: JobWaitingFor | null }) {
  const label = state === "waiting" && waitingFor ? WAITING_LABELS[waitingFor] : JOB_STATE_LABELS[state];
  return <ToneBadge tone={jobTone(state)}>{label}</ToneBadge>;
}

const SUPPORT_TONES: Record<SupportLevel, "good" | "warning" | "bad" | "neutral"> = {
  full: "good",
  partial: "warning",
  unsupported: "bad",
  needs_permission: "warning",
  needs_export: "warning",
  needs_setup: "warning",
  unknown: "neutral",
};

export function SupportBadge({ level }: { level: SupportLevel }) {
  return <ToneBadge tone={SUPPORT_TONES[level]}>{SUPPORT_LABELS[level]}</ToneBadge>;
}

/** A page section with a heading the region is labelled by. */
export function Section({ id, title, description, action, children, className }: { id: string; title: ReactNode; description?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 gap-3", className)}>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid min-w-0 gap-1">
          <h2 id={id} className="text-lg font-semibold tracking-tight">
            {title}
          </h2>
          {description && <p className="text-sm text-muted-foreground">{description}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** Progress, measured speed and the time left (only once measured), for a running job. */
export function JobProgress({ metrics, label }: { metrics: JobMetrics; label: string }) {
  const fraction = metrics.progress.fraction;
  const eta = etaText(metrics);
  const speed = speedText(metrics.speed);
  return (
    <div className="grid gap-1.5" data-testid="job-progress">
      {fraction !== null ? (
        <Progress value={Math.round(fraction * 100)} aria-label={`${label}: ${Math.round(fraction * 100)}% done`} className="h-1.5" />
      ) : (
        <p className="text-sm text-muted-foreground">{metrics.processed.toLocaleString("en-US")} records so far; the source didn’t say how many there are.</p>
      )}
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
        {fraction !== null && (
          <span>
            {metrics.progress.processed.toLocaleString("en-US")} of {metrics.progress.expected?.toLocaleString("en-US")} records
          </span>
        )}
        {metrics.current && (
          <span>
            Now: {metrics.current.label}
            {metrics.current.stage ? ` (${metrics.current.stage})` : ""}
          </span>
        )}
        {speed && <span>{speed}</span>}
        {metrics.speed?.bytes_per_s ? <span>{formatBytes(metrics.speed.bytes_per_s)}/s transferred</span> : null}
        {eta && <span data-testid="job-eta">{eta}</span>}
      </div>
    </div>
  );
}

/** The counters the dashboard shows for a job. */
export function JobCounters({ metrics }: { metrics: Pick<JobMetrics, "processed" | "imported" | "matched" | "duplicates_prevented" | "review" | "failed" | "bytes"> }) {
  const items: [string, string][] = [
    ["Processed", metrics.processed.toLocaleString("en-US")],
    ["Imported", metrics.imported.toLocaleString("en-US")],
    ["Matched", metrics.matched.toLocaleString("en-US")],
    ["Duplicates prevented", metrics.duplicates_prevented.toLocaleString("en-US")],
    ["Waiting for review", metrics.review.toLocaleString("en-US")],
    ["Failed", metrics.failed.toLocaleString("en-US")],
  ];
  if (metrics.bytes > 0) items.push(["Transferred", formatBytes(metrics.bytes)]);
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3 lg:grid-cols-4">
      {items.map(([term, value]) => (
        <div key={term} className="grid min-w-0">
          <dt className="text-muted-foreground">{term}</dt>
          <dd className="font-medium tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Says plainly that something isn't available on this server yet (never an empty or fake control). */
export function NotBuilt({ title, children, icon: Icon = Hammer }: { title: ReactNode; children?: ReactNode; icon?: LucideIcon }) {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-dashed p-4 text-sm" data-testid="not-built">
      <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="grid gap-1">
        <p className="font-medium">{title}</p>
        {children && <div className="text-muted-foreground">{children}</div>}
      </div>
    </div>
  );
}

/**
 * A composition slot's panel (another builder's part), headed by the part's heading. A part with nothing to say for
 * what it's given renders nothing, and then the whole panel is hidden (no heading over an empty box).
 */
export function PartPanel({ heading, children }: { heading: string; children: ReactNode }) {
  const id = `part-${heading.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  return (
    <section aria-labelledby={id} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4 has-[>[data-part-body]:empty]:hidden">
      <h3 id={id} className="scroll-mt-6 font-semibold">
        {heading}
      </h3>
      <div data-part-body className="grid min-w-0 gap-3">
        {children}
      </div>
    </section>
  );
}

/** A labelled number in the overview's tiles. */
export function StatTile({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-0.5 rounded-2xl border bg-card p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold tabular-nums">{value}</p>
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
