"use client";

/**
 * Sonara Vault (Phase 40), W2: pieces the recovery pages share (Explorer, Restore Center, Recycle Bin, Revision
 * History, Restore Tests, recovery mode). Each page renders inside the Vault shell (W1's `app/(app)/vault/layout.tsx`,
 * which carries the page title) and also works on its own: its own section heading and its own permission check.
 */
import { useQuery } from "@tanstack/react-query";
import { KeyRound, LoaderCircle, ShieldCheck } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import type { Permission } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { cn } from "@/lib/utils";
import { JOB_FINAL, jobViewApi, jobViewKey, progressPercent } from "@/lib/vault/job-progress";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";

export interface VaultAccess {
  /** `vault.use`: one's own recycle bin, revisions and restores. */
  use: boolean;
  /** `vault.restore`: library items (recordings, albums, artists, audio files, metadata), recovery points. */
  restore: boolean;
  /** `vault.manage`: everything, everyone's. */
  manage: boolean;
  /** `library.manage`: moving library items to the recycle bin. */
  libraryManage: boolean;
  /** A demo guest: Vault answers `403 demo_restricted`. */
  demo: boolean;
}

export function useVaultAccess(): VaultAccess {
  const user = useCurrentUser();
  const demo = useDemoRestriction("vault") !== null;
  return {
    use: !demo && hasPermission(user, "vault.use"),
    restore: !demo && hasPermission(user, "vault.restore"),
    manage: !demo && hasPermission(user, "vault.manage"),
    libraryManage: hasPermission(user, "library.manage"),
    demo,
  };
}

const PERMISSION_WORDS: Partial<Record<Permission, string>> = {
  "vault.use": "the vault.use permission (your recycle bin, revision history and restores)",
  "vault.restore": "the vault.restore permission (restoring library items)",
  "vault.manage": "the vault.manage permission (managing Sonara Vault)",
};

/** Shown instead of a recovery page to people without its permission (or to demo guests). */
export function VaultAccessNeeded({ permission, what, demo }: { permission: Permission; what: string; demo?: boolean }) {
  return (
    <EmptyState
      icon={KeyRound}
      title={demo ? `${what} isn’t available in the demo` : `${what} isn’t available for your account`}
      description={demo ? "Sonara Vault is turned off for demo guests." : `It needs ${PERMISSION_WORDS[permission] ?? permission}. Ask an administrator to add it to your role.`}
      className="mt-4"
    />
  );
}

/**
 * A recovery page: its heading (a section heading under the Vault shell's title), a description and actions, and
 * the permission check. `testId` marks the page for e2e.
 */
export function RecoveryPage({
  title,
  description,
  permission,
  actions,
  testId,
  children,
}: {
  title: string;
  description?: ReactNode;
  permission: Permission;
  actions?: ReactNode;
  testId: string;
  children: ReactNode;
}) {
  const user = useCurrentUser();
  const demo = useDemoRestriction("vault") !== null;
  const allowed = !demo && hasPermission(user, permission);
  return (
    <div className="grid min-w-0 gap-5 pt-2" data-testid={testId}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <h2 className="text-xl font-semibold tracking-tight text-balance">{title}</h2>
          {description && <p className="max-w-3xl text-sm text-muted-foreground text-pretty">{description}</p>}
        </div>
        {allowed && actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {allowed ? children : <VaultAccessNeeded permission={permission} what={title} demo={demo} />}
    </div>
  );
}

/** A part of a recovery page, headed one level below the page heading. */
export function RecoverySection({
  id,
  title,
  description,
  action,
  children,
  className,
}: {
  id: string;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 gap-3", className)}>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <h3 id={id} className="text-base font-semibold">
            {title}
          </h3>
          {description && <p className="text-sm text-muted-foreground text-pretty">{description}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** A time as "3 hours ago", with the full date on hover and for screen readers through `dateTime`. */
export function When({ at, prefix }: { at: string | null | undefined; prefix?: string }) {
  if (!at) return null;
  return (
    <time dateTime={at} title={formatDateTime(at)}>
      {prefix ? `${prefix} ` : ""}
      {formatRelativeTime(at)}
    </time>
  );
}

/** "Protecting first…": Vault is backing up what the change would delete or overwrite before it goes ahead. */
export function ProtectingNote({ active, className }: { active: boolean; className?: string }) {
  if (!active) return null;
  return (
    <p role="status" className={cn("flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm", className)} data-testid="vault-protecting">
      <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin motion-reduce:animate-none" aria-hidden />
      <span>Protecting first… Sonara Vault is backing up what this changes before it goes ahead. This can take a few minutes; you can leave this page open.</span>
    </p>
  );
}

/** A refusal explained in a box (409 answers and the like), with an optional way out. */
export function Refusal({ title, children, action, tone = "bad" }: { title: string; children?: ReactNode; action?: ReactNode; tone?: "bad" | "warning" }) {
  return (
    <div role="alert" className={cn("grid gap-2 rounded-xl border p-3 text-sm", tone === "bad" ? "border-destructive/30 bg-destructive/5" : "border-warning/40 bg-warning/10")}>
      <p className="font-medium">{title}</p>
      {children && <div className="grid gap-1 text-muted-foreground text-pretty">{children}</div>}
      {action && <div className="flex flex-wrap gap-2">{action}</div>}
    </div>
  );
}

const JOB_STATUS: Record<string, { label: string; tone: Tone }> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "neutral" },
  waiting: { label: "Waiting", tone: "warning" },
  paused: { label: "Paused", tone: "warning" },
  completed: { label: "Finished", tone: "good" },
  failed: { label: "Failed", tone: "bad" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

const WAITING_FOR: Record<string, string> = {
  slot: "Waiting for another Vault job to finish",
  transfer: "Waiting for the transfer window",
  quota: "Waiting: a storage or transfer limit was reached",
  retry: "Waiting to try again",
  approval: "Waiting for approval",
  key_not_exported: "Waiting for a key’s recovery kit",
};

/** A Vault job's state as a chip ("Running", "Waiting to try again"…). */
export function JobChip({ status, waitingFor }: { status: string | null | undefined; waitingFor?: string | null }) {
  if (!status) return null;
  const known = JOB_STATUS[status] ?? { label: status, tone: "neutral" as Tone };
  const label = status === "waiting" && waitingFor ? (WAITING_FOR[waitingFor] ?? `Waiting (${waitingFor})`) : known.label;
  return <ToneBadge tone={known.tone}>{label}</ToneBadge>;
}

/** A link to the Vault's protected operations (W1's page) when a refusal named an operation. */
export function OperationLink({ operationId }: { operationId: string | null }) {
  if (!operationId) return null;
  return (
    <Button asChild size="sm" variant="outline">
      <Link href="/vault/operations">
        <ShieldCheck aria-hidden /> Protected operations
      </Link>
    </Button>
  );
}

/** A "Show more" button for cursor-paged lists (no automatic loading: keyboard and screen reader friendly). */
export function ShowMore({ hasMore, loading, onLoad, label = "Show more" }: { hasMore: boolean; loading: boolean; onLoad: () => void; label?: string }) {
  if (!hasMore) return null;
  return (
    <div className="flex justify-center py-2">
      <Button variant="outline" onClick={onLoad} disabled={loading}>
        {loading ? "Loading…" : label}
      </Button>
    </div>
  );
}

/** A labelled value in a definition list. */
export function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-0.5">
      <dt className="text-xs text-muted-foreground">{term}</dt>
      <dd className="min-w-0 text-sm font-medium break-words tabular-nums">{children}</dd>
    </div>
  );
}

/**
 * A job someone is waiting on (an index being read, a preview being prepared): its state and progress, refreshed by
 * `vault.job` events and, as a fallback, every few seconds until it ends. The waiting query refreshes itself.
 */
export function JobProgress({ jobId, label, message, className }: { jobId: string | null | undefined; label: string; message?: string | null; className?: string }) {
  const job = useQuery({
    queryKey: jobViewKey(jobId ?? ""),
    queryFn: () => jobViewApi.get(jobId ?? ""),
    enabled: Boolean(jobId),
    refetchInterval: (query) => (query.state.data && JOB_FINAL.has(query.state.data.status) ? false : 4000),
  });
  const percent = progressPercent(job.data?.progress);
  return (
    <div role="status" className={cn("grid gap-2 rounded-xl border bg-muted/40 p-3 text-sm", className)} data-testid="vault-job-progress">
      <p className="flex items-start gap-2">
        <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin motion-reduce:animate-none" aria-hidden />
        <span className="grid gap-0.5">
          <span className="font-medium">{label}</span>
          {message && <span className="text-muted-foreground text-pretty">{message}</span>}
        </span>
      </p>
      {job.data && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <JobChip status={job.data.status} waitingFor={job.data.waiting_for} />
          {job.data.step && <span>Step: {job.data.step.replace(/_/g, " ")}</span>}
          {job.data.error && <span className="text-destructive">{job.data.error}</span>}
        </div>
      )}
      {percent !== null && <Progress value={percent} aria-label={`${label}: ${percent}%`} />}
    </div>
  );
}
