"use client";

/** Sonara Insights (Phase 43), W1: which periods stand side by side: the usual pairs, or any two to four. */
import { Plus, X } from "lucide-react";
import { useRef } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { comparable } from "@/lib/insights/period";
import type { Period, Span } from "@/lib/insights/types";
import { type ComparePreset, isPresetShown, MOST_PERIODS, nextOther, type Other, periodOf } from "@/lib/insights/w1/compare";
import { PeriodPicker } from "../toolbar";

const OWN = "own";

export interface ChoosePeriodsProps {
  period: Period;
  others: Other[];
  presets: ComparePreset[];
  /** The second period of the last answer: what "the period before" was. */
  before: Span | null;
  today: string;
  onChange: (period: Period, others: Other[]) => void;
}

/** A period by its name, where "the period before" was one until now. */
function named(before: Span | null, period: Period, today: string): Period {
  return before ? periodOf(before) : nextOther(period, today);
}

export function ChoosePeriods({ period, others, presets, before, today, onChange }: ChoosePeriodsProps) {
  const [to, ...more] = others;
  const add = useRef<HTMLButtonElement>(null);
  const own = typeof to !== "string";
  const last = others[others.length - 1];
  const put = (i: number, other: Other) => onChange(period, others.map((o, n) => (n === i ? other : o)));
  const takeOut = (i: number) => {
    onChange(period, others.filter((_, n) => n !== i));
    // The button is gone with its period; "Add a period" is there again.
    requestAnimationFrame(() => add.current?.focus());
  };
  const beforeIt = comparable(period)
    ? [
        { value: "previous", label: "The period before" },
        { value: "year_before", label: "A year earlier" },
      ]
    : [];
  return (
    <div className="grid min-w-0 gap-3 print:hidden" data-testid="compare-periods">
      <ul className="flex flex-wrap gap-1.5" aria-label="Often compared">
        {presets.map((p) => {
          const shown = isPresetShown(p, period, others);
          return (
            <li key={p.key}>
              <Button variant={shown ? "secondary" : "outline"} size="sm" aria-pressed={shown} onClick={() => onChange(p.period, p.others)}>
                {p.label}
              </Button>
            </li>
          );
        })}
      </ul>
      <div className="flex min-w-0 flex-wrap items-center gap-2" role="group" aria-label="The periods">
        <PeriodPicker period={period} label="First period" onChange={(next) => onChange(next, comparable(next) || own ? others : [named(before, next, today), ...more])} className="min-w-0 flex-1 sm:flex-none" />
        <span className="text-sm text-muted-foreground max-sm:w-full">with</span>
        <SelectField
          aria-label="Compared with"
          className="h-9 w-full sm:w-48"
          value={own ? OWN : comparable(period) ? to : ""}
          placeholder="Choose"
          onValueChange={(next) => onChange(period, [next === OWN ? named(before, period, today) : (next as Other), ...more])}
          options={[...beforeIt, { value: OWN, label: "Another period" }]}
        />
        {own && <PeriodPicker period={to} label="Second period" onChange={(next) => put(0, next)} className="min-w-0 flex-1 sm:flex-none" />}
        {more.map((other, i) => (
          <span key={i} className="flex min-w-0 items-center gap-1 max-sm:w-full">
            <PeriodPicker period={other as Period} label={i === 0 ? "Third period" : "Fourth period"} onChange={(next) => put(i + 1, next)} className="min-w-0 flex-1 sm:flex-none" />
            <Button variant="ghost" size="icon-sm" aria-label={`Take out the ${i === 0 ? "third" : "fourth"} period`} onClick={() => takeOut(i + 1)}>
              <X aria-hidden />
            </Button>
          </span>
        ))}
        {others.length < MOST_PERIODS - 1 && (
          <Button ref={add} variant="ghost" size="sm" onClick={() => onChange(period, [...others, nextOther(typeof last === "string" ? named(before, period, today) : last, today)])}>
            <Plus aria-hidden /> Add a period
          </Button>
        )}
      </div>
    </div>
  );
}
