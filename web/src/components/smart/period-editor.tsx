"use client";

import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import type { RulePeriod } from "@/lib/api/types";

const ALL_TIME = "lifetime";
const DATES = "dates";

const twoDigits = (n: number) => String(n).padStart(2, "0");

/** This year so far, to start choosing two dates from. */
function thisYear(now = new Date()): RulePeriod {
  const year = now.getFullYear();
  return { from: `${year}-01-01`, to: `${year}-${twoDigits(now.getMonth() + 1)}-${twoDigits(now.getDate())}` };
}

/** Which plays a condition goes by: a preset that moves on by itself, or two dates. */
export function PeriodEditor({
  needed,
  period,
  presets,
  onChange,
  invalid,
}: {
  /** Whether the condition means nothing without one; otherwise no period is all time. */
  needed: boolean;
  period: RulePeriod | null;
  presets: { value: string; label: string }[];
  onChange: (period: RulePeriod | null) => void;
  invalid?: boolean;
}) {
  const chosen = period === null ? (needed ? "" : ALL_TIME) : "from" in period ? DATES : period.preset;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" role="group" aria-label="Period" data-testid="rule-period">
      <SelectField
        aria-label="Period"
        className="w-full sm:w-44"
        value={chosen}
        placeholder="Choose a period"
        onValueChange={(value) => {
          if (value === DATES) onChange(thisYear());
          else onChange(value === ALL_TIME && !needed ? null : { preset: value });
        }}
        options={[...presets, { value: DATES, label: "Between two dates" }]}
      />
      {period && "from" in period && (
        <>
          <Input
            type="date"
            value={period.from}
            max={period.to || undefined}
            onChange={(e) => onChange({ from: e.target.value, to: period.to })}
            aria-label="First day"
            aria-invalid={invalid || undefined}
            className="w-40"
          />
          <span className="text-sm text-muted-foreground">to</span>
          <Input
            type="date"
            value={period.to}
            min={period.from || undefined}
            onChange={(e) => onChange({ from: period.from, to: e.target.value })}
            aria-label="Last day"
            aria-invalid={invalid || undefined}
            className="w-40"
          />
        </>
      )}
    </div>
  );
}
