"use client";

/**
 * Sonara Vault (Phase 40), W1: small pieces the Vault center's operations pages share: the per-page permission check,
 * section headings, stat tiles, state badges, the "estimate" label, query states and the job progress line.
 */
import { KeyRound } from "lucide-react";
import type { ComponentProps, HTMLAttributes, ReactNode } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import type { Permission } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { jobCounters, jobFraction, waitingDetail } from "@/lib/vault/format";
import { JOB_KIND_LABELS, jobStatusText, jobTone, label } from "@/lib/vault/labels";
import type { VaultJob } from "@/lib/vault/types";
import { cn } from "@/lib/utils";

/** Whether the signed-in person holds `permission`. */
export function useVaultPermission(permission: Permission): boolean {
  return hasPermission(useCurrentUser(), permission);
}

const PERMISSION_TEXT: Partial<Record<Permission, string>> = {
  "vault.manage": "This page is for people who manage backups (the vault.manage permission).",
  "vault.restore": "This page is for people who restore library items (the vault.restore permission).",
  "vault.use": "This page needs the vault.use permission.",
};

/** Renders a page only for people with its permission; otherwise says which one it needs. */
export function VaultPage({ permission, children }: { permission: Permission; children: ReactNode }) {
  const allowed = useVaultPermission(permission);
  if (allowed) return <>{children}</>;
  return (
    <EmptyState
      icon={KeyRound}
      title="You don’t have access to this page"
      description={`${PERMISSION_TEXT[permission] ?? `It needs the ${permission} permission.`} Ask an administrator if you need it.`}
    />
  );
}

/** A page section with a heading the region is labelled by. */
export function Section({ id, title, description, action, children, className }: { id: string; title: ReactNode; description?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className={cn("grid min-w-0 scroll-mt-6 gap-3", className)}>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid min-w-0 gap-1">
          <h2 id={`${id}-title`} className="text-lg font-semibold tracking-tight">
            {title}
          </h2>
          {description && <div className="text-sm text-muted-foreground">{description}</div>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** A bordered panel. */
export function Panel({ children, className, ...rest }: { children: ReactNode; className?: string } & HTMLAttributes<HTMLDivElement>) {
  return (
    <div {...rest} className={cn("grid min-w-0 gap-3 rounded-2xl border bg-card p-4", className)}>
      {children}
    </div>
  );
}

/** A labelled value in the overview's tiles. */
export function StatTile({ label: title, value, hint, testId }: { label: string; value: ReactNode; hint?: ReactNode; testId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-0.5 rounded-2xl border bg-card p-4" data-testid={testId}>
      <p className="text-sm text-muted-foreground">{title}</p>
      <div className="text-xl font-semibold tabular-nums">{value}</div>
      {hint && <div className="text-xs text-muted-foreground">{hint}</div>}
    </div>
  );
}

/** Terms and values in a responsive grid. */
export function Facts({ items, className }: { items: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-3", className)}>
      {items.map(([term, value], index) => (
        <div key={index} className="grid min-w-0">
          <dt className="text-muted-foreground">{term}</dt>
          <dd className="min-w-0 font-medium break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Badge({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <ToneBadge tone={tone}>{children}</ToneBadge>;
}

/** The chip every estimated number carries. */
export function EstimateLabel({ children = "Estimate" }: { children?: ReactNode }) {
  return <ToneBadge tone="neutral">{children}</ToneBadge>;
}

/** Loading, error and loaded states of a query, with the page's own words. */
export function QueryState<T>({
  query,
  label: loadingLabel,
  errorTitle,
  rows = 3,
  children,
}: {
  query: { data: T | undefined; isPending: boolean; isError: boolean; error: unknown; refetch: () => unknown };
  label: string;
  errorTitle: string;
  rows?: number;
  children: (data: T) => ReactNode;
}) {
  if (query.isPending)
    return (
      <LoadingRegion label={loadingLabel}>
        <ListSkeleton rows={rows} />
      </LoadingRegion>
    );
  if (query.isError || query.data === undefined) return <ErrorState error={query.error} title={errorTitle} onRetry={() => void query.refetch()} />;
  return <>{children(query.data)}</>;
}

export function JobStatusBadge({ job }: { job: Pick<VaultJob, "status" | "waiting_for" | "cancel_requested" | "pause_requested"> }) {
  return <ToneBadge tone={jobTone(job.status)}>{jobStatusText(job)}</ToneBadge>;
}

/** What a job reported: a bar only when a backup knows how many files there are, else its counters. */
export function JobProgress({ job }: { job: VaultJob }) {
  const fraction = jobFraction(job);
  const counters = jobCounters(job);
  const detail = job.status === "waiting" ? waitingDetail(job) : null;
  const name = label(JOB_KIND_LABELS, job.kind);
  return (
    <div className="grid gap-1.5" data-testid="vault-job-progress">
      {fraction !== null && <Progress value={Math.round(fraction * 100)} aria-label={`${name}: ${Math.round(fraction * 100)}% of the files handled`} className="h-1.5" />}
      {detail && <p className="text-sm text-muted-foreground">{detail}</p>}
      {counters.length > 0 && (
        <dl className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
          {counters.map((c) => (
            <div key={c.key} className="flex gap-1">
              <dt>{c.label}:</dt>
              <dd className="font-medium text-foreground tabular-nums">{c.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export interface CheckOption {
  value: string;
  label: ReactNode;
  hint?: ReactNode;
  disabled?: boolean;
}

/** A labelled group of checkboxes (each option's label is its accessible name). */
export function CheckList({ legend, options, chosen, onChange, error, hint, testId }: { legend: ReactNode; options: CheckOption[]; chosen: readonly string[]; onChange: (next: string[]) => void; error?: string | null; hint?: ReactNode; testId?: string }) {
  const toggle = (value: string, on: boolean) => onChange(on ? [...chosen.filter((v) => v !== value), value] : chosen.filter((v) => v !== value));
  return (
    <fieldset className="grid gap-2" data-testid={testId} aria-invalid={error ? true : undefined}>
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      {hint && <div className="text-[0.8rem] text-muted-foreground">{hint}</div>}
      {options.map((o) => (
        <label key={o.value} className={cn("flex min-h-6 items-start gap-2 text-sm", o.disabled && "opacity-60")}>
          <Checkbox className="mt-0.5" checked={chosen.includes(o.value)} disabled={o.disabled} onCheckedChange={(v) => toggle(o.value, v === true)} />
          <span className="grid gap-0.5">
            <span>{o.label}</span>
            {o.hint && <span className="text-[0.8rem] text-muted-foreground">{o.hint}</span>}
          </span>
        </label>
      ))}
      {error && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {error}
        </p>
      )}
    </fieldset>
  );
}

/** A whole-number field that allows an empty value (NaN) and negative numbers. */
export function IntInput({ value, onValueChange, ...props }: Omit<ComponentProps<typeof Input>, "value" | "onChange" | "type"> & { value: number | null | undefined; onValueChange: (value: number) => void }) {
  return (
    <Input
      {...props}
      type="number"
      inputMode="numeric"
      step={1}
      value={typeof value === "number" && Number.isFinite(value) ? String(value) : ""}
      onChange={(e) => onValueChange(e.target.value === "" ? Number.NaN : Math.trunc(Number(e.target.value)))}
      className="max-w-40 tabular-nums"
    />
  );
}
