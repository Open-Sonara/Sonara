"use client";

import { Check } from "lucide-react";
import type { SetupStatus } from "@/lib/api/types";
import { WIZARD_STEPS, isStepReachable, type WizardStep } from "@/lib/auth/gate";
import { cn } from "@/lib/utils";

export const STEP_LABELS: Record<WizardStep, string> = {
  admin: "Administrator",
  library: "Music library",
  audio: "Audio",
  integrations: "Integrations",
  background: "Background",
  complete: "Finish",
};

function isDone(step: WizardStep, setup: SetupStatus): boolean {
  if (step === "complete") return setup.completed;
  return setup.steps[step];
}

export function SetupProgress({
  current,
  setup,
  onSelect,
}: {
  current: WizardStep;
  setup: SetupStatus;
  onSelect: (step: WizardStep) => void;
}) {
  const index = WIZARD_STEPS.indexOf(current);
  return (
    <nav aria-label="Setup progress" className="grid gap-3">
      <div className="flex items-baseline justify-between text-sm sm:hidden">
        <span className="font-medium">{STEP_LABELS[current]}</span>
        <span className="text-muted-foreground">
          Step {index + 1} of {WIZARD_STEPS.length}
        </span>
      </div>
      <div className="h-1 overflow-hidden rounded-full bg-muted sm:hidden" aria-hidden>
        <div className="h-full rounded-full bg-brand transition-[width] duration-200" style={{ width: `${((index + 1) / WIZARD_STEPS.length) * 100}%` }} />
      </div>
      <ol className="hidden grid-cols-6 gap-2 sm:grid">
        {WIZARD_STEPS.map((step, i) => {
          const active = step === current;
          const done = isDone(step, setup) && !active;
          const reachable = isStepReachable(step, current, setup);
          return (
            <li key={step} className="grid gap-2">
              <div className={cn("h-1 rounded-full transition-colors duration-200", i <= index ? "bg-brand" : "bg-muted")} aria-hidden />
              <button
                type="button"
                disabled={!reachable || active}
                onClick={() => onSelect(step)}
                aria-current={active ? "step" : undefined}
                className={cn(
                  "flex items-center gap-1.5 rounded text-left text-xs font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  active ? "text-foreground" : reachable ? "text-muted-foreground hover:text-foreground" : "text-muted-foreground/70",
                  "disabled:cursor-default",
                )}
              >
                <span
                  className={cn(
                    "grid size-4 shrink-0 place-items-center rounded-full text-[0.6rem]",
                    done ? "bg-brand text-brand-foreground" : active ? "border border-brand text-brand-text" : "border border-border",
                  )}
                  aria-hidden
                >
                  {done ? <Check className="size-2.5" strokeWidth={3} /> : i + 1}
                </span>
                <span className="truncate">{STEP_LABELS[step]}</span>
                {done && <span className="sr-only">(completed)</span>}
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
