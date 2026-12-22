"use client";

/**
 * Sonara Visualizer (Phase 44): pieces of the person's settings page: a slider row, a choice of a few, saving at once
 * (sliders a moment after the last move).
 */
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { errorMessage } from "@/lib/api/errors";
import { cn } from "@/lib/utils";
import type { VizSettingsChanges } from "@/lib/viz-app/types";
import { useSaveVizSettings } from "@/lib/viz-app/use-visualizer";

/** Saves a change of the person's settings; says so when it couldn't. */
export function useSaveSettings() {
  const save = useSaveVizSettings();
  const { mutate } = save;
  const apply = useCallback(
    (changes: VizSettingsChanges) => mutate(changes, { onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")) }),
    [mutate],
  );
  return { apply, pending: save.isPending };
}

/** A value shown at once and handed on a moment after the last change. */
export function useDraft(value: number, onCommit: (value: number) => void, ms = 450) {
  const [draft, setDraft] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(onCommit);
  useEffect(() => {
    latest.current = onCommit;
  });
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const change = useCallback(
    (next: number) => {
      setDraft(next);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => {
        timer.current = null;
        latest.current(next);
        setDraft(null);
      }, ms);
    },
    [ms],
  );
  return [draft ?? value, change] as const;
}

export function SliderRow({
  label,
  hint,
  value,
  min,
  max,
  step,
  format,
  onCommit,
  disabled,
  testId,
}: {
  label: string;
  hint?: string;
  value: number;
  min: number;
  max: number;
  step: number;
  format: (value: number) => string;
  onCommit: (value: number) => void;
  disabled?: boolean;
  testId?: string;
}) {
  const id = useId();
  const [shown, change] = useDraft(value, onCommit);
  return (
    <div className={cn("grid gap-2", disabled && "opacity-60")}>
      <div className="flex items-baseline justify-between gap-3">
        <Label id={`${id}-label`} className="text-sm font-medium">
          {label}
        </Label>
        <span className="text-sm tabular-nums text-muted-foreground" aria-hidden>
          {format(shown)}
        </span>
      </div>
      <Slider
        min={min}
        max={max}
        step={step}
        value={[shown]}
        disabled={disabled}
        onValueChange={([v]) => change(v)}
        thumbProps={{ "aria-labelledby": `${id}-label`, "aria-valuetext": format(shown), "aria-describedby": hint ? `${id}-hint` : undefined }}
        className="max-w-md"
        data-testid={testId}
      />
      {hint && (
        <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

export interface Choice<T extends string> {
  value: T;
  label: string;
  description?: string;
}

/** A few choices, each with a sentence. */
export function ChoiceRow<T extends string>({
  label,
  value,
  choices,
  onChange,
  disabled,
  testId,
}: {
  label: string;
  value: T;
  choices: readonly Choice<T>[];
  onChange: (value: T) => void;
  disabled?: boolean;
  testId?: string;
}) {
  const id = useId();
  return (
    <fieldset className="grid gap-2" disabled={disabled} data-testid={testId}>
      <legend className="pb-2 text-sm font-medium">{label}</legend>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} className="grid gap-2">
        {choices.map((c) => (
          <div key={c.value} className="flex items-start gap-2.5">
            <RadioGroupItem value={c.value} id={`${id}-${c.value}`} aria-describedby={c.description ? `${id}-${c.value}-d` : undefined} className="mt-0.5" />
            <div className="grid gap-0.5">
              <Label htmlFor={`${id}-${c.value}`} className="text-sm font-normal">
                {c.label}
              </Label>
              {c.description && (
                <p id={`${id}-${c.value}-d`} className="text-[0.8rem] text-muted-foreground">
                  {c.description}
                </p>
              )}
            </div>
          </div>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

export const percent = (v: number) => `${Math.round(v * 100)} %`;
export const times = (v: number) => `${(Math.round(v * 100) / 100).toLocaleString()}×`;
