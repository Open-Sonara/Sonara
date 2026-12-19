"use client";

/**
 * Sonara Insights (Phase 43): above a page's numbers: the period, what it's compared with, and the filter, all kept in the
 * address (`useInsightsView`). The filter is made and changed in `filters/filter-dialog.tsx`; its parts are shown in words
 * and can be taken out one by one, also the ones that came from a link or a row.
 */
import { CalendarDays, ListFilter, X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useOpener } from "@/components/ui/use-focus-return";
import { allOf, nodeText, partsOf, usableFilter, withoutPart } from "@/lib/insights/filters";
import { COMPARE_LABELS, comparable, isDay, isPreset, periodText, PRESET_GROUPS, PRESET_LABELS } from "@/lib/insights/period";
import type { CompareTo, Period } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { monthName } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { FilterDialog } from "./filters/filter-dialog";
import type { InsightsView } from "./use-view";

const YEARS_SHOWN = 30;
const DATES = "dates";
const MONTH = "month";

/** `label`: what it is called where a page has several of them. */
export function PeriodPicker({ period, onChange, className, label = "Period" }: { period: Period; onChange: (period: Period) => void; className?: string; label?: string }) {
  const status = useInsightsStatus().data;
  const [choosing, setChoosing] = useState(false);
  const [choosingMonth, setChoosingMonth] = useState(false);
  const today = status?.today;
  const first = status?.history.first_day;
  const thisYear = Number(today?.slice(0, 4) ?? 0);
  const years = first && thisYear ? Array.from({ length: Math.min(YEARS_SHOWN, thisYear - Number(first.slice(0, 4)) + 1) }, (_, i) => `year:${thisYear - i}`) : [];
  const value = "preset" in period ? period.preset : "spec" in period ? period.spec : DATES;
  const listed = isPreset(value) || years.includes(value) || value === DATES;
  const pick = (next: string) => {
    if (next === DATES) setChoosing(true);
    else if (next === MONTH) setChoosingMonth(true);
    else onChange(isPreset(next) ? { preset: next } : { spec: next });
  };
  return (
    <>
      <Select value={value} onValueChange={pick}>
        <SelectTrigger className={cn("h-9 w-full sm:w-52", className)} aria-label={label} data-testid="insights-period">
          <SelectValue>{periodText(period)}</SelectValue>
        </SelectTrigger>
        <SelectContent className="max-h-80">
          {PRESET_GROUPS.map((g) => (
            <SelectGroup key={g.label}>
              <SelectLabel>{g.label}</SelectLabel>
              {g.presets.map((p) => (
                <SelectItem key={p} value={p}>
                  {PRESET_LABELS[p]}
                </SelectItem>
              ))}
            </SelectGroup>
          ))}
          {years.length > 0 && (
            <SelectGroup>
              <SelectLabel>Years</SelectLabel>
              {years.map((y) => (
                <SelectItem key={y} value={y}>
                  {periodText({ spec: y })}
                </SelectItem>
              ))}
            </SelectGroup>
          )}
          <SelectGroup>
            <SelectLabel>Your own</SelectLabel>
            {years.length > 0 && <SelectItem value={MONTH}>Choose a month…</SelectItem>}
            {/* The dates in the address are this item's value; choosing it again has to open the dialog too. */}
            <SelectItem value={DATES} disabled={"from" in period}>
              {"from" in period ? periodText(period) : "Choose dates…"}
            </SelectItem>
            {!listed && <SelectItem value={value}>{periodText(period)}</SelectItem>}
          </SelectGroup>
        </SelectContent>
      </Select>
      {"from" in period && (
        <Button variant="outline" size="icon-lg" aria-label={label === "Period" ? "Change the dates" : `Change the dates of “${label}”`} onClick={() => setChoosing(true)}>
          <CalendarDays aria-hidden />
        </Button>
      )}
      {choosingMonth && first && today && <MonthDialog period={period} first={first} today={today} onClose={() => setChoosingMonth(false)} onChange={onChange} />}
      {choosing && <DatesDialog period={period} first={first ?? null} today={today ?? null} onClose={() => setChoosing(false)} onChange={onChange} />}
    </>
  );
}

/** Any month since the first play: the list of periods has only whole years, or it would be endless. */
function MonthDialog({ period, first, today, onClose, onChange }: { period: Period; first: string; today: string; onClose: () => void; onChange: (period: Period) => void }) {
  const shown = /^(?:month:(\d{4})-(\d{2})|year:(\d{4}))$/.exec("spec" in period ? period.spec : "");
  const [year, setYear] = useState(shown?.[1] ?? shown?.[3] ?? today.slice(0, 4));
  const [month, setMonth] = useState(String(Number(shown?.[2] ?? today.slice(5, 7))));
  const newest = Number(today.slice(0, 4));
  const years = Array.from({ length: Math.max(1, newest - Number(first.slice(0, 4)) + 1) }, (_, i) => String(newest - i));
  const at = (m: number) => `${year}-${String(m).padStart(2, "0")}`;
  const months = Array.from({ length: 12 }, (_, i) => i + 1).filter((m) => at(m) >= first.slice(0, 7) && at(m) <= today.slice(0, 7));
  const chosen = months.includes(Number(month)) ? Number(month) : months[months.length - 1];
  const back = useOpener();
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-sm" onCloseAutoFocus={back}>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            if (chosen) onChange({ spec: `month:${at(chosen)}` });
            onClose();
          }}
        >
          <DialogHeader>
            <DialogTitle>Choose a month</DialogTitle>
            <DialogDescription>Your history begins in {periodText({ spec: `month:${first.slice(0, 7)}` })}.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField label="Year">{(c) => <SelectField {...c} value={year} onValueChange={setYear} options={years.map((y) => ({ value: y, label: y }))} />}</FormField>
            <FormField label="Month">
              {(c) => <SelectField {...c} value={String(chosen ?? "")} onValueChange={setMonth} options={months.map((m) => ({ value: String(m), label: monthName(m) }))} />}
            </FormField>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit">Show this month</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DatesDialog({ period, first, today, onClose, onChange }: { period: Period; first: string | null; today: string | null; onClose: () => void; onChange: (period: Period) => void }) {
  const [from, setFrom] = useState("from" in period ? period.from : "");
  const [to, setTo] = useState("from" in period ? period.to : (today ?? ""));
  const [tried, setTried] = useState(false);
  const back = useOpener();
  const problems = {
    from: isDay(from) ? null : "Choose the first day.",
    to: !isDay(to) ? "Choose the last day." : isDay(from) && to < from ? "The last day is before the first." : null,
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-sm" onCloseAutoFocus={back}>
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setTried(true);
            if (problems.from || problems.to) return;
            onChange({ from, to });
            onClose();
          }}
        >
          <DialogHeader>
            <DialogTitle>Choose dates</DialogTitle>
            <DialogDescription>Both days are included.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField label="First day" error={tried ? problems.from : null}>
              {(c) => <Input {...c} type="date" value={from} min={first ?? undefined} max={today ?? undefined} onChange={(e) => setFrom(e.target.value)} />}
            </FormField>
            <FormField label="Last day" error={tried ? problems.to : null}>
              {(c) => <Input {...c} type="date" value={to} min={from || (first ?? undefined)} max={today ?? undefined} onChange={(e) => setTo(e.target.value)} />}
            </FormField>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit">Show these days</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const NOTHING = "none";

export function ComparePicker({ period, compare, onChange, className }: { period: Period; compare: CompareTo | null; onChange: (compare: CompareTo | null) => void; className?: string }) {
  const possible = comparable(period);
  return (
    <SelectField
      aria-label="Compare with"
      value={possible ? (compare ?? NOTHING) : NOTHING}
      disabled={!possible}
      onValueChange={(next) => onChange(next === NOTHING ? null : next)}
      options={[
        { value: NOTHING, label: possible ? "Not compared" : "Nothing to compare with" },
        { value: "previous", label: COMPARE_LABELS.previous },
        { value: "year_before", label: COMPARE_LABELS.year_before },
      ]}
      className={cn("h-9 sm:w-54", className)}
    />
  );
}

/** Opens the filter editor. The filter of the address may have parts this page can't use; they stay as they are. */
function EditFilter({ view, label }: { view: InsightsView; label?: string }) {
  const [open, setOpen] = useState(false);
  const dataset = view.dataset;
  if (!dataset || dataset.fields.length === 0) return null;
  return (
    <>
      {label ? (
        <Button variant="ghost" size="sm" onClick={() => setOpen(true)} aria-label={`${label} the filter`}>
          {label}
        </Button>
      ) : (
        <Button variant="outline" size="lg" onClick={() => setOpen(true)} data-testid="insights-add-filter">
          <ListFilter aria-hidden /> Filter
        </Button>
      )}
      {open && (
        <FilterDialog
          dataset={dataset}
          value={usableFilter(view.filter, dataset.fields).filter}
          canSave={dataset.key !== ""}
          onApply={(filter) => view.setFilter(allOf([...partsOf(filter), ...view.unused]))}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

/** What is filtered, in words. `labels`: the names an answer gives (`result.labels`). */
export function FilterChips({ view, labels }: { view: InsightsView; labels?: Record<string, string> }) {
  const parts = partsOf(view.filter);
  const fields = view.dataset?.fields ?? [];
  const { names, waiting } = useFilterNames(view.dataset, view.filter && usableFilter(view.filter, fields).filter, labels);
  if (parts.length === 0 || !view.dataset) return null;
  const unused = new Set(view.unused.map((p) => JSON.stringify(p)));
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid="insights-filters">
      <ul aria-label="Filters" className="contents">
        {parts.map((part, index) => {
          const off = unused.has(JSON.stringify(part));
          const text = off ? "A filter this page can’t use" : nodeText(part, fields, names, waiting ? "…" : undefined);
          return (
            <li key={JSON.stringify(part)} className={cn("flex max-w-full items-center gap-1 rounded-full border bg-card py-0.5 pr-0.5 pl-3 text-sm", off && "border-dashed text-muted-foreground")}>
              <span className="min-w-0 truncate" title={text} dir="auto">
                {text}
              </span>
              <Button variant="ghost" size="icon-xs" className="rounded-full" aria-label={`Remove: ${text}`} onClick={() => view.setFilter(withoutPart(view.filter, index))}>
                <X aria-hidden />
              </Button>
            </li>
          );
        })}
      </ul>
      <EditFilter view={view} label="Change" />
      {parts.length > 1 && (
        <Button variant="ghost" size="sm" onClick={() => view.setFilter(null)}>
          Remove all
        </Button>
      )}
    </div>
  );
}

/** The row above a page: period, comparison (`compare={false}` leaves it out) and filter. */
export function InsightsToolbar({ view, labels, compare = true, filters = true }: { view: InsightsView; labels?: Record<string, string>; compare?: boolean; filters?: boolean }) {
  return (
    <div className="grid min-w-0 gap-3" data-testid="insights-toolbar">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <PeriodPicker period={view.period} onChange={view.setPeriod} className="min-w-0 flex-1 sm:flex-none" />
        {compare && <ComparePicker period={view.period} compare={view.compare} onChange={view.setCompare} className="min-w-0" />}
        {filters && <EditFilter view={view} />}
      </div>
      {filters && <FilterChips view={view} labels={labels} />}
    </div>
  );
}
