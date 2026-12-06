"use client";

/**
 * Sonara Migration (Phase 38), MX: a migration draft in the wizard (§54.5). The draft is a plan saved on the server
 * (`GET/POST /migration/plans/{id}/wizard`), so it resumes at the next step in any session or browser. The steps that
 * don't apply to this draft are listed with why; a finished step can be opened again (completing it again makes it
 * the last one done, and changing the configuration before the preview means making the preview again). Every step
 * is validated by the server, and its refusals are shown next to the step.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Check, Circle, Minus, Plug } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { type ApiError, errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { centerApi, centerKeys, type WizardState, type WizardStepState } from "@/lib/migration/center";
import { CATEGORY_LABELS, type MigrationCategory, type PlanView, type SourceView, type WizardStep } from "@/lib/migration/types";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { Section } from "../shared";
import { ConfirmStep, createPreviewJob, PreviewStep, ProgressStep, ResultsStep, ReviewStep, type RunStepProps, SyncStep, WarningsStep } from "./run-steps";
import { CategoriesStep, DiscoveryStep, LibrariesStep, MatchingStep, type StepProps, UsersStep } from "./setup-steps";
import { StartMigration } from "./start";

/** The server's refusal of a step, as lines a person can read (field paths become what they're about). */
export function problemLines(error: unknown): string[] {
  if (!isApiError(error)) return [errorMessage(error)];
  const entries = Object.entries((error as ApiError).fields);
  if (entries.length === 0) return [error.message];
  return entries.flatMap(([field, messages]) => {
    const key = field.replace(/^data\./, "").replace(/^categories\./, "").split(".")[0];
    const label = CATEGORY_LABELS[key as MigrationCategory];
    return messages.map((m) => (label ? `${label}: ${m}` : m));
  });
}

function SourceStep({ source, advance, busy }: StepProps) {
  return (
    <div className="grid gap-4">
      <p className="text-sm">{source ? <>This migration reads from <span className="font-medium">{source.name}</span>. To migrate from somewhere else, start a new migration.</> : "Choose where you’re coming from."}</p>
      <div>
        <Button onClick={() => advance(source ? { adapter: source.adapter } : {})} disabled={busy || !source}>
          Continue
        </Button>
      </div>
    </div>
  );
}

function ConnectionStep({ source, advance, busy }: StepProps) {
  const queryClient = useQueryClient();
  const test = useMutation({
    mutationFn: () => migrationApi.testSource((source as SourceView).id),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.source((source as SourceView).id) });
      if (result.ok) toast.success("The connection works.");
      else toast.error(result.detail ?? "Sonara couldn’t reach the source.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (!source) return null;
  const broken = source.state === "error" || source.state === "disconnected";
  return (
    <div className="grid gap-4">
      <dl className="grid gap-1 text-sm sm:grid-cols-[10rem_1fr]">
        <dt className="text-muted-foreground">Source</dt>
        <dd className="min-w-0 break-words font-medium">{source.name}</dd>
        {source.base_url && (
          <>
            <dt className="text-muted-foreground">Address</dt>
            <dd className="min-w-0 break-all">{source.base_url}</dd>
          </>
        )}
        {source.detected_version && (
          <>
            <dt className="text-muted-foreground">Version</dt>
            <dd>{source.detected_version}</dd>
          </>
        )}
        {source.last_tested_at && (
          <>
            <dt className="text-muted-foreground">Last checked</dt>
            <dd>{formatDateTime(source.last_tested_at)}</dd>
          </>
        )}
      </dl>
      {broken && (
        <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
          {source.state === "disconnected" ? "This source is disconnected. If it signs in with a credential, give it a new one on its page; otherwise start a new migration." : (source.last_error ?? "The last check of this source failed.")}{" "}
          <Link href={`/migration/sources/${source.id}`} className="underline-offset-4 hover:underline">
            Open the source
          </Link>
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => test.mutate()} disabled={test.isPending || source.state === "disconnected"}>
          <Plug aria-hidden /> {test.isPending ? "Checking…" : "Check the connection"}
        </Button>
        <Button onClick={() => advance({ source_id: source.id })} disabled={busy || source.state === "disconnected"}>
          Continue
        </Button>
      </div>
    </div>
  );
}

const PANELS: Record<WizardStep, (props: RunStepProps) => ReactNode> = {
  source: SourceStep,
  connection: ConnectionStep,
  discovery: DiscoveryStep,
  categories: CategoriesStep,
  users: UsersStep,
  libraries: LibrariesStep,
  matching: MatchingStep,
  preview: PreviewStep,
  warnings: WarningsStep,
  confirm: ConfirmStep,
  progress: ProgressStep,
  results: ResultsStep,
  review: ReviewStep,
  sync: SyncStep,
};

/** Which steps can be opened: those done, and the next one (later ones need it first). */
export function openable(state: Pick<WizardState, "steps" | "next">, key: WizardStep): boolean {
  const step = state.steps.find((s) => s.key === key);
  return Boolean(step?.applies && (step.done || key === state.next));
}

function StepIcon({ step, shown }: { step: WizardStepState; shown: boolean }) {
  if (!step.applies) return <Minus className="size-4 shrink-0" aria-hidden />;
  if (step.done) return <Check className="size-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden />;
  return <Circle className={cn("size-4 shrink-0", shown && "fill-current")} aria-hidden />;
}

function StepNav({ state, shown, onOpen }: { state: WizardState; shown: WizardStep | null; onOpen: (key: WizardStep) => void }) {
  const applicable = state.steps.filter((s) => s.applies);
  return (
    <nav aria-label="Migration steps" className="min-w-0">
      <ol className="grid gap-1" data-testid="wizard-steps">
        {state.steps.map((step) => {
          const number = applicable.indexOf(step) + 1;
          const current = step.key === shown;
          const status = !step.applies ? "doesn’t apply" : step.done ? "done" : step.key === state.next ? "next" : "not yet";
          const body = (
            <>
              <StepIcon step={step} shown={current} />
              <span className="min-w-0 flex-1">
                <span className={cn("block", current && "font-semibold")}>
                  {step.applies ? `${number}. ` : ""}
                  {step.label}
                </span>
                {!step.applies && step.reason && <span className="block text-xs text-muted-foreground">{step.reason}</span>}
              </span>
              <span className="sr-only">({status})</span>
            </>
          );
          return (
            <li key={step.key} aria-current={current ? "step" : undefined}>
              {openable(state, step.key) ? (
                <button type="button" onClick={() => onOpen(step.key)} className={cn("flex min-h-10 w-full items-start gap-2 rounded-lg px-2 py-2 text-left text-sm outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring", current && "bg-accent")}>
                  {body}
                </button>
              ) : (
                <div className={cn("flex min-h-10 items-start gap-2 px-2 py-2 text-sm", step.applies ? "text-muted-foreground" : "text-muted-foreground/80")}>{body}</div>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** The step list: beside the step on wide screens; folded under a summary on narrow ones (360 px), so the step comes first. */
function Steps({ state, shown, onOpen, position }: { state: WizardState; shown: WizardStep | null; onOpen: (key: WizardStep) => void; position: string }) {
  const wide = useMediaQuery("(min-width: 64rem)");
  const [unfolded, setUnfolded] = useState(false);
  if (wide) return <StepNav state={state} shown={shown} onOpen={onOpen} />;
  return (
    <details className="rounded-xl border px-3" open={unfolded} onToggle={(e) => setUnfolded(e.currentTarget.open)}>
      <summary className="flex min-h-11 cursor-pointer items-center text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">{position} · all steps</summary>
      <div className="pb-2">
        <StepNav
          state={state}
          shown={shown}
          onOpen={(key) => {
            setUnfolded(false);
            onOpen(key);
          }}
        />
      </div>
    </details>
  );
}

function Complete({ state }: { state: WizardState }) {
  return (
    <div className="grid gap-3" data-testid="wizard-complete">
      <p className="text-sm">This migration is done. Its configuration is saved: run it again from Saved configurations to import what changed since.</p>
      <div className="flex flex-wrap gap-2">
        {state.job_id && (
          <Button asChild variant="outline">
            <Link href={`/migration/jobs/${state.job_id}`}>Open the migration</Link>
          </Button>
        )}
        <Button asChild variant="outline">
          <Link href={`/migration/plans/${state.plan_id}`}>The configuration</Link>
        </Button>
        <Button asChild>
          <Link href="/migration">Back to the Migration center</Link>
        </Button>
      </div>
    </div>
  );
}

function Draft({ plan, state, source }: { plan: PlanView; state: WizardState; source: SourceView | null }) {
  const queryClient = useQueryClient();
  const [active, setActive] = useState<WizardStep | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  const shown: WizardStep | null = active && openable(state, active) ? active : state.next;
  const step = state.steps.find((s) => s.key === shown) ?? null;

  useEffect(() => {
    if (!moved.current) return;
    heading.current?.focus();
  }, [shown]);

  const advance = useMutation({
    mutationFn: async ({ key, data }: { key: WizardStep; data: Record<string, unknown> }) => {
      const next = await centerApi.advance(plan.id, key, data);
      if (key === "preview") {
        // a preview made before an earlier step changed is made again: drop what this page holds of it
        const jobId = await createPreviewJob(plan.id);
        void queryClient.invalidateQueries({ queryKey: migrationKeys.job(jobId) });
        void queryClient.invalidateQueries({ queryKey: migrationKeys.preview(jobId) });
      }
      return next;
    },
    onSuccess: async (next) => {
      queryClient.setQueryData(migrationKeys.plan(plan.id), next);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      // the next step is the server's: wait for it, so the step just done isn't shown again meanwhile
      await queryClient.invalidateQueries({ queryKey: centerKeys.wizard(plan.id) });
      setProblems([]);
      moved.current = true;
      setActive(null);
    },
    onError: (error, { key }) => {
      // a preview that couldn't be started still completed the step: the wizard shows it again with the reason
      void queryClient.invalidateQueries({ queryKey: centerKeys.wizard(plan.id) });
      setActive(key);
      if (isApiError(error) && (error.status === 422 || error.status === 409)) setProblems(problemLines(error));
      else toast.error(errorMessage(error));
    },
  });

  const open = (key: WizardStep) => {
    moved.current = true;
    setProblems([]);
    setActive(key);
  };

  const applicable = state.steps.filter((s) => s.applies);
  const Panel = shown ? PANELS[shown] : null;
  return (
    <div className="grid gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
      <Steps state={state} shown={shown} onOpen={open} position={step ? `Step ${applicable.indexOf(step) + 1} of ${applicable.length}: ${step.label}` : "Done"} />
      <section aria-labelledby="wizard-step-heading" className="grid min-w-0 content-start gap-4 rounded-2xl border bg-card p-4 sm:p-6" data-testid="wizard-step">
        {step && Panel ? (
          <>
            <div className="grid gap-1">
              <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                Step {applicable.indexOf(step) + 1} of {applicable.length}
              </p>
              <h2 id="wizard-step-heading" ref={heading} tabIndex={-1} className="text-xl font-semibold tracking-tight outline-none">
                {step.label}
              </h2>
            </div>
            {problems.length > 0 && (
              <div role="alert" className="grid gap-1 rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="wizard-problems">
                <p className="font-medium">This step can’t be completed yet:</p>
                <ul className="grid list-disc gap-0.5 pl-5">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </div>
            )}
            <Panel key={shown} plan={plan} source={source} jobId={state.job_id} busy={advance.isPending} advance={(data = {}) => advance.mutate({ key: step.key, data })} />
          </>
        ) : (
          <>
            <h2 id="wizard-step-heading" ref={heading} tabIndex={-1} className="text-xl font-semibold tracking-tight outline-none">
              Done
            </h2>
            <Complete state={state} />
          </>
        )}
      </section>
    </div>
  );
}

export function WizardDraft({ planId }: { planId: UUID }) {
  const plan = useQuery({ queryKey: migrationKeys.plan(planId), queryFn: () => migrationApi.plan(planId) });
  const wizard = useQuery({ queryKey: centerKeys.wizard(planId), queryFn: () => centerApi.wizard(planId) });
  const sourceId = plan.data?.source_id ?? null;
  const source = useQuery({ queryKey: migrationKeys.source(sourceId ?? ""), queryFn: () => migrationApi.source(sourceId as string), enabled: Boolean(sourceId) });
  if (plan.isPending || wizard.isPending || (sourceId && source.isPending)) {
    return (
      <LoadingRegion label="Loading the migration">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (plan.isError) {
    if (isApiError(plan.error) && plan.error.status === 404) return <EmptyState title="This migration wasn’t found" description="It may have been removed, or it belongs to someone else." />;
    return <ErrorState error={plan.error} onRetry={() => void plan.refetch()} />;
  }
  if (wizard.isError) return <ErrorState error={wizard.error} onRetry={() => void wizard.refetch()} />;
  if (plan.data.state === "archived") {
    return (
      <EmptyState
        icon={Archive}
        title="This configuration is archived"
        description="Archived configurations can’t be changed or run. Start a new migration instead."
        action={
          <Button asChild>
            <Link href="/migration/new">New migration</Link>
          </Button>
        }
      />
    );
  }
  return (
    <div className="grid gap-4" data-testid="wizard-draft">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="min-w-0 break-words text-lg font-semibold tracking-tight">{plan.data.name}</h2>
        <ToneBadge tone="neutral">{wizard.data.mode === "advanced" ? "Advanced" : "Simple"}</ToneBadge>
        <span className="text-sm text-muted-foreground">Saved as you go: continue later from any device.</span>
      </div>
      {!sourceId ? (
        <Section id="wizard-template-source" title="Choose the source" description="This configuration doesn’t have a source yet. Connect one to continue.">
          <StartMigration planId={planId} />
        </Section>
      ) : source.isError ? (
        <ErrorState error={source.error} onRetry={() => void source.refetch()} />
      ) : (
        <Draft plan={plan.data} state={wizard.data} source={source.data ?? null} />
      )}
    </div>
  );
}
