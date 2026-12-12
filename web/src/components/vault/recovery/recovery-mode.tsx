"use client";

/**
 * Sonara Vault (Phase 40), W2: recovery mode after `sonara vault restore`. The banner tells everyone with `vault.use`
 * while the server is in recovery mode (Vault managers get a link to the page). The page (`/vault/recovery-mode`,
 * `vault.manage`) shows the restore's checklist, runs the checks again, says what is held and what approval
 * releases, and approves production activation after a confirmation.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { LifeBuoy, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { isConflict } from "@/lib/vault/protected-action";
import { COUNT_LABELS, HELD, checkLabel, recoveryModeApi, recoveryModeKeys, stepStatus, type RecoveryMode, type RecoveryStep } from "@/lib/vault/recovery";
import { formatDateTime } from "@/lib/utils/format";
import { RecoveryPage, RecoverySection, Refusal, When, useVaultAccess } from "./shared";

/** The shared query: the banner and the page read the same answer. */
function useRecoveryMode(enabled: boolean) {
  return useQuery({ queryKey: recoveryModeKeys.state, queryFn: recoveryModeApi.get, enabled, staleTime: 60_000, refetchInterval: enabled ? 5 * 60_000 : false });
}

/** Shown on every page while the server is in recovery mode (for people with `vault.use`). */
export function RecoveryModeBanner() {
  const access = useVaultAccess();
  const state = useRecoveryMode(access.use);
  if (!access.use || !state.data?.active) return null;
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-warning/40 bg-warning/10 px-4 py-2 text-sm" data-testid="vault-recovery-banner">
      <ShieldAlert className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 flex-1 basis-60 text-pretty">
        <span className="font-medium">Sonara was restored from a backup and is in recovery mode.</span> Scheduled tasks, Flow, downloads and outward deliveries wait until an administrator approves going back to normal.
      </span>
      {access.manage && (
        <Button asChild size="sm" variant="outline">
          <Link href="/vault/recovery-mode">Review recovery mode</Link>
        </Button>
      )}
    </div>
  );
}

function StepDetails({ step }: { step: RecoveryStep }) {
  const counts = Object.entries(step.counts ?? {});
  const results = Object.entries(step.results ?? {});
  return (
    <>
      {step.items && step.items.length > 0 && <p className="text-xs text-muted-foreground">{step.items.join(", ")}</p>}
      {counts.length > 0 && (
        <dl className="grid gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
          {counts.map(([key, value]) => (
            <div key={key} className="flex justify-between gap-2">
              <dt className="text-muted-foreground">{COUNT_LABELS[key] ?? key.replace(/_/g, " ")}</dt>
              <dd className="font-medium tabular-nums">{value.toLocaleString("en-US")}</dd>
            </div>
          ))}
        </dl>
      )}
      {results.length > 0 && (
        <ul className="grid gap-1 text-xs">
          {results.map(([name, result]) => {
            const status = stepStatus(result.status);
            return (
              <li key={name} className="flex flex-wrap items-center gap-2">
                <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
                <span className="font-medium">{checkLabel(name)}</span>
                {typeof result.message === "string" && result.message && <span className="text-muted-foreground">{result.message}</span>}
              </li>
            );
          })}
        </ul>
      )}
      {step.files && step.files.length > 0 && (
        <ul className="grid gap-1 text-xs">
          {step.files.map((file) => {
            const status = stepStatus(file.status);
            return (
              <li key={file.audio_file_id} className="flex flex-wrap items-center gap-2">
                <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
                <span className="text-muted-foreground">{file.message ?? "A sample file"}</span>
              </li>
            );
          })}
        </ul>
      )}
      {step.checked_at && (
        <p className="text-xs text-muted-foreground">
          <When at={step.checked_at} prefix="Checked" />
        </p>
      )}
    </>
  );
}

function Checklist({ state }: { state: RecoveryMode }) {
  return (
    <ol className="grid gap-2" data-testid="vault-recovery-steps">
      {(state.steps ?? []).map((step) => {
        const status = stepStatus(step.status);
        return (
          <li key={step.key} className="grid gap-1.5 rounded-xl border p-3 text-sm">
            <span className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{step.label}</span>
              <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
            </span>
            {step.message && <span className="text-muted-foreground text-pretty">{step.message}</span>}
            <StepDetails step={step} />
          </li>
        );
      })}
    </ol>
  );
}

export function RecoveryModePage() {
  const access = useVaultAccess();
  const queryClient = useQueryClient();
  const state = useRecoveryMode(access.manage);
  const [checking, setChecking] = useState(false);
  const [approving, setApproving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const runChecks = async () => {
    setChecking(true);
    setError(null);
    try {
      const next = await recoveryModeApi.checks();
      queryClient.setQueryData(recoveryModeKeys.state, next);
      toast.success("Checks finished.");
    } catch (caught) {
      setError(caught);
    } finally {
      setChecking(false);
    }
  };
  const approve = async () => {
    setError(null);
    try {
      const next = await recoveryModeApi.approve();
      queryClient.setQueryData(recoveryModeKeys.state, next);
      toast.success("Recovery mode is off. Sonara is back to normal.");
    } catch (caught) {
      setError(caught);
      if (isConflict(caught, "not_in_recovery")) void state.refetch();
    }
  };
  const data = state.data;
  return (
    <RecoveryPage
      title="Recovery mode"
      permission="vault.manage"
      testId="vault-recovery-mode"
      description="After a whole-server restore, Sonara starts in recovery mode so nothing reaches outside or runs on its own before you’ve checked the restored server."
    >
      {state.isPending ? (
        <LoadingRegion label="Loading recovery mode">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : state.isError ? (
        <ErrorState error={state.error} title="Couldn’t load recovery mode" onRetry={() => void state.refetch()} />
      ) : data ? (
        <div className="grid gap-5">
          {data.active ? (
            <Refusal title="This server is in recovery mode" tone="warning">
              <p>
                It was restored
                {data.restored_at ? ` ${formatDateTime(data.restored_at)}` : ""}. Check the list below, turn off what shouldn’t run yet, then approve going back to normal.
              </p>
            </Refusal>
          ) : (
            <EmptyState
              icon={LifeBuoy}
              title="Recovery mode is off"
              description={
                data.approved_at
                  ? `Going back to normal was approved ${formatDateTime(data.approved_at)}. The checklist of the last restore stays below.`
                  : "Sonara is running normally. Recovery mode starts after a whole-server restore with sonara vault restore."
              }
            />
          )}

          <RecoverySection
            id="vault-recovery-held"
            title={data.active ? "Held while recovery mode is on" : "What recovery mode holds"}
            description={data.active ? "Approving releases all of it: schedules and Flow run again from their next tick, and waiting deliveries and notifications are sent." : undefined}
          >
            <ul className="grid list-disc gap-1 ps-5 text-sm">
              {HELD.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </RecoverySection>

          {(data.steps ?? []).length > 0 && (
            <RecoverySection
              id="vault-recovery-checklist"
              title="Checklist"
              description="What the restore did, and what waits for your review."
              action={
                <Button variant="outline" size="sm" onClick={() => void runChecks()} disabled={checking} data-testid="vault-recovery-checks">
                  {checking ? "Checking…" : "Run the checks"}
                </Button>
              }
            >
              <Checklist state={data} />
            </RecoverySection>
          )}

          {error !== null && <Refusal title="That didn’t work">{errorMessage(error)}</Refusal>}

          {data.active && (
            <div className="grid gap-2">
              <p className="text-sm text-muted-foreground">Approve only when the restored server looks right: once approved, webhooks, modules, notifications, downloads and Flow reach outside again.</p>
              <div>
                <Button onClick={() => setApproving(true)} data-testid="vault-recovery-approve">
                  Approve going back to normal…
                </Button>
              </div>
            </div>
          )}
        </div>
      ) : null}
      <ConfirmDialog
        open={approving}
        onOpenChange={setApproving}
        title="Go back to normal?"
        description={
          <span>
            Recovery mode turns off. Scheduled tasks, backups and Flow run again, downloads start, and held webhook deliveries and notifications are sent. This can’t be put back into recovery mode from here.
          </span>
        }
        confirmLabel="Approve"
        onConfirm={approve}
      />
    </RecoveryPage>
  );
}
