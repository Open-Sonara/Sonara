import { FlaskConical } from "lucide-react";
import { ToneBadge } from "@/components/ui/tone-badge";
import { cn } from "@/lib/utils";
import { executionStateLabel, executionStateTone, stepStateLabel, stepStateTone, type FlowTone } from "@/lib/flow/run-states";
import type { FlowExecutionState, FlowStepState } from "@/lib/flow/types";

function Chip({ tone, children, className, testId }: { tone: FlowTone; children: string; className?: string; testId?: string }) {
  if (tone === "active") {
    return (
      <span
        className={cn("inline-flex items-center gap-1.5 rounded-full border border-brand/40 bg-brand/10 px-2 py-px text-xs font-medium text-brand-text", className)}
        data-testid={testId}
        data-tone={tone}
      >
        <span className="size-1.5 rounded-full bg-current motion-safe:animate-pulse" aria-hidden />
        {children}
      </span>
    );
  }
  return (
    <span data-testid={testId} data-tone={tone} className="inline-flex">
      <ToneBadge tone={tone} className={className}>
        {children}
      </ToneBadge>
    </span>
  );
}

export function ExecutionStateChip({ state, className }: { state: FlowExecutionState; className?: string }) {
  return (
    <Chip tone={executionStateTone(state)} className={className} testId="execution-state">
      {executionStateLabel(state)}
    </Chip>
  );
}

export function StepStateChip({ state, className }: { state: FlowStepState; className?: string }) {
  return (
    <Chip tone={stepStateTone(state)} className={className} testId="step-state">
      {stepStateLabel(state)}
    </Chip>
  );
}

/** Test runs change nothing: simulated actions only describe what they would do. */
export function TestBadge({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full border border-dashed px-2 py-px text-xs font-medium text-muted-foreground", className)} title="A test run: actions were simulated, nothing was changed">
      <FlaskConical className="size-3" aria-hidden /> Test
    </span>
  );
}
