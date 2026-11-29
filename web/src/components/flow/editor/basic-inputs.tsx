"use client";

import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { hasExpression } from "@/lib/flow/editor/fields";
import type { VariableSuggestion } from "@/lib/flow/editor/variables";
import { TemplateInput } from "./template-input";

interface ControlProps {
  id: string;
  "aria-invalid": boolean | undefined;
  "aria-describedby": string | undefined;
}

/** A number (or empty). With `allowTemplate`, text that isn't a number is kept as is (a `{{ … }}` template). */
export function NumberField({
  value,
  onChange,
  min,
  max,
  control,
  placeholder,
  label,
  allowTemplate,
  variables,
  filters,
}: {
  value: unknown;
  onChange: (value: number | string | null) => void;
  min?: number | null;
  max?: number | null;
  control?: Partial<ControlProps>;
  placeholder?: string | null;
  label?: string;
  allowTemplate?: boolean;
  variables?: VariableSuggestion[];
  filters?: string[];
}) {
  if (allowTemplate && typeof value === "string" && hasExpression(value)) {
    return (
      <TemplateInput
        id={control?.id}
        value={value}
        onChange={(v) => onChange(v)}
        variables={variables ?? []}
        filters={filters ?? []}
        invalid={control?.["aria-invalid"]}
        describedBy={control?.["aria-describedby"]}
        label={label}
      />
    );
  }
  const text = typeof value === "number" ? String(value) : typeof value === "string" ? value : "";
  const n = Number(text);
  const outOfRange = text !== "" && Number.isFinite(n) && ((min !== null && min !== undefined && n < min) || (max !== null && max !== undefined && n > max));
  return (
    <Input
      {...control}
      type="number"
      inputMode="decimal"
      value={text}
      min={min ?? undefined}
      max={max ?? undefined}
      placeholder={placeholder ?? undefined}
      aria-label={label}
      aria-invalid={control?.["aria-invalid"] || outOfRange || undefined}
      onChange={(e) => {
        const raw = e.target.value;
        if (raw === "") onChange(null);
        else if (Number.isFinite(Number(raw))) onChange(Number(raw));
      }}
      className="tabular-nums"
    />
  );
}

const DURATION_UNITS = [
  { value: "1", label: "seconds" },
  { value: "60", label: "minutes" },
  { value: "3600", label: "hours" },
  { value: "86400", label: "days" },
  { value: "604800", label: "weeks" },
];

function bestUnit(seconds: number): number {
  for (const u of [604_800, 86_400, 3_600, 60]) if (seconds > 0 && seconds % u === 0) return u;
  return 1;
}

/** A duration stored in seconds, typed as an amount and a unit. */
export function DurationInput({
  value,
  onChange,
  min,
  max,
  control,
  label = "Duration",
}: {
  value: unknown;
  onChange: (seconds: number | null) => void;
  min?: number | null;
  max?: number | null;
  control?: Partial<ControlProps>;
  label?: string;
}) {
  const seconds = typeof value === "number" && Number.isFinite(value) ? value : null;
  const [unit, setUnit] = useState(() => String(bestUnit(seconds ?? 0)));
  const amount = seconds === null ? "" : String(Math.round((seconds / Number(unit)) * 1000) / 1000);
  const tooSmall = seconds !== null && min !== null && min !== undefined && seconds < min;
  const tooBig = seconds !== null && max !== null && max !== undefined && seconds > max;
  return (
    <div className="flex min-w-0 gap-2">
      <Input
        {...control}
        type="number"
        inputMode="decimal"
        min={0}
        value={amount}
        aria-label={`${label}: amount`}
        aria-invalid={control?.["aria-invalid"] || tooSmall || tooBig || undefined}
        onChange={(e) => {
          const raw = e.target.value;
          onChange(raw === "" ? null : Math.round(Number(raw) * Number(unit)));
        }}
        className="min-w-0 flex-1 tabular-nums"
      />
      <SelectField
        aria-label={`${label}: unit`}
        className="w-28 shrink-0"
        value={unit}
        onValueChange={(u) => {
          setUnit(u);
          if (seconds !== null) onChange(Math.round((seconds / Number(unit)) * Number(u)));
        }}
        options={DURATION_UNITS}
      />
    </div>
  );
}

