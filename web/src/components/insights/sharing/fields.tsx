"use client";

/** Sonara Insights (Phase 43), W5: the fields that shares, links, embeds and the profile have in common. */
import { useState } from "react";
import { Input } from "@/components/ui/input";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { isDay, isPreset, periodText } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { delayOptions, DURATIONS, endOf, OUTSIDE_PRESETS, presetLabel, yearOf } from "@/lib/insights/w5/words";
import type { OutsidePeriod } from "@/lib/insights/w5/types";
import { formatDate } from "@/lib/utils/format";

/** When sharing ends: an instant, or null for "until I stop it" (where that is offered). `problem`: a day still to be chosen. */
export interface Until {
  choice: string;
  day: string;
}

export const FOREVER = "forever";
const ON_A_DAY = "day";

const localDay = (time: number): string => {
  const at = new Date(time);
  return `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, "0")}-${String(at.getDate()).padStart(2, "0")}`;
};

/** The instant a choice means (the end of the chosen day here, at most `maxDays` from now); undefined while there is none. */
export function untilInstant(until: Until, maxDays = 365): string | null | undefined {
  if (until.choice === FOREVER) return null;
  if (until.choice !== ON_A_DAY) return endOf(Math.min(Number(until.choice), maxDays));
  if (!isDay(until.day) || until.day <= localDay(Date.now())) return undefined;
  const [day, last] = [new Date(`${until.day}T23:59:00`).toISOString(), endOf(maxDays)];
  return day < last ? day : last;
}

export function UntilField({ value, onChange, forever, maxDays = 365, label = "Until" }: { value: Until; onChange: (value: Until) => void; forever?: boolean; maxDays?: number; label?: string }) {
  const [now] = useState(Date.now);
  const days = DURATIONS.filter((d) => d.days <= maxDays);
  const listed = days.some((d) => d.days === maxDays) || maxDays > 365 ? days : [...days, { value: String(maxDays), label: `${maxDays} days, the most here`, days: maxDays }];
  const options = [...(forever ? [{ value: FOREVER, label: "Until I stop it" }] : []), ...listed.map((d) => ({ value: d.value, label: `${d.label}, until ${formatDate(new Date(now + d.days * 86_400_000).toISOString())}` })), { value: ON_A_DAY, label: "A day I choose" }];
  // This server may allow less than what a form starts with: then it's as long as it allows.
  const choice = options.some((o) => o.value === value.choice) ? value.choice : String(maxDays);
  return (
    <div className="grid content-start gap-3">
      <FormField label={label}>{(c) => <SelectField {...c} value={choice} onValueChange={(next) => onChange({ ...value, choice: next })} options={options} />}</FormField>
      {value.choice === ON_A_DAY && (
        <FormField label="Last day" error={value.day && untilInstant(value) === undefined ? "Choose a day from tomorrow on." : null}>
          {(c) => <Input {...c} type="date" value={value.day} min={localDay(now + 86_400_000)} max={localDay(now + maxDays * 86_400_000)} onChange={(e) => onChange({ ...value, day: e.target.value })} />}
        </FormField>
      )}
    </div>
  );
}

/** How many of the last days others don't see. */
export function DelayField({ value, onChange, label = "Leave out", hint }: { value: number; onChange: (days: number) => void; label?: string; hint?: string }) {
  return <FormField label={label} hint={hint}>{(c) => <SelectField {...c} value={String(value)} onValueChange={(v) => onChange(Number(v))} options={delayOptions(value)} />}</FormField>;
}

const DATES = "dates";
const YEARS_SHOWN = 15;

/**
 * The time something others see is about: a preset, a year, or dates. Named periods (an era, a season) aren't offered: the
 * server doesn't show others what those are called.
 */
export function OutsidePeriodField({ value, onChange, label = "Time", hint, inherit }: { value: OutsidePeriod | null; onChange: (period: OutsidePeriod | null) => void; label?: string; hint?: string; /** What "as on the page" is, where leaving it out means that. */ inherit?: string }) {
  const status = useInsightsStatus().data;
  const thisYear = Number(status?.today.slice(0, 4) ?? 0);
  const firstYear = Number(status?.history.first_day?.slice(0, 4) ?? thisYear);
  const years = thisYear ? Array.from({ length: Math.max(0, Math.min(YEARS_SHOWN, thisYear - firstYear)) }, (_, i) => thisYear - 1 - i) : [];
  const year = value ? yearOf(value) : null;
  const [own, setOwn] = useState(value !== null && "from" in value && year === null);
  const choice = value === null ? "page" : own ? DATES : "preset" in value ? value.preset : year !== null && years.includes(year) ? `y${year}` : DATES;
  const dates = value && "from" in value ? value : null;
  const [typed, setTyped] = useState({ from: dates?.from ?? "", to: dates?.to ?? "" });
  const write = (next: { from: string; to: string }) => {
    setTyped(next);
    if (isDay(next.from) && isDay(next.to) && next.from <= next.to) onChange(next);
  };
  const pick = (next: string) => {
    setOwn(next === DATES);
    if (next === "page") onChange(null);
    else if (isPreset(next)) onChange({ preset: next });
    else if (next.startsWith("y")) onChange({ from: `${next.slice(1)}-01-01`, to: `${next.slice(1)}-12-31` });
    else if (dates) setTyped({ from: dates.from, to: dates.to });
  };
  const presets = value && "preset" in value && !OUTSIDE_PRESETS.includes(value.preset) ? [value.preset, ...OUTSIDE_PRESETS] : OUTSIDE_PRESETS;
  const options = [
    ...(inherit ? [{ value: "page", label: inherit }] : []),
    ...presets.map((p) => ({ value: p as string, label: presetLabel(p) })),
    ...years.map((y) => ({ value: `y${y}`, label: String(y) })),
    { value: DATES, label: dates && choice === DATES ? periodText(dates) : "Dates I choose" },
  ];
  const wrong = typed.from && typed.to && typed.to < typed.from ? "The last day is before the first." : null;
  return (
    <div className="grid content-start gap-3">
      <FormField label={label} hint={hint}>
        {(c) => <SelectField {...c} value={choice} onValueChange={pick} options={options} />}
      </FormField>
      {choice === DATES && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <FormField label="First day">{(c) => <Input {...c} type="date" value={typed.from} max={status?.today} onChange={(e) => write({ ...typed, from: e.target.value })} />}</FormField>
          <FormField label="Last day" error={wrong}>
            {(c) => <Input {...c} type="date" value={typed.to} max={status?.today} onChange={(e) => write({ ...typed, to: e.target.value })} />}
          </FormField>
        </div>
      )}
    </div>
  );
}
