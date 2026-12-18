"use client";

/**
 * Sonara Insights (Phase 43): above a page's numbers: the period, what it's compared with, and the filter, all kept in the
 * address (`useInsightsView`). Filters on fields with a short list of values can be added here; what came from a link or a
 * row is shown in words and can be taken out.
 */
import { CalendarDays, ListFilter, X } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { allOf, isCondition, nodeText, partsOf, withoutPart } from "@/lib/insights/filters";
import { COMPARE_LABELS, comparable, isDay, isPreset, periodText, PRESET_GROUPS, PRESET_LABELS } from "@/lib/insights/period";
import type { CompareTo, FieldInfo, FilterNode, Period } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { cn } from "@/lib/utils";
import type { InsightsView } from "./use-view";

const YEARS_SHOWN = 30;
const DATES = "dates";

export function PeriodPicker({ period, onChange, className }: { period: Period; onChange: (period: Period) => void; className?: string }) {
  const status = useInsightsStatus().data;
  const [choosing, setChoosing] = useState(false);
  const today = status?.today;
  const first = status?.history.first_day;
  const thisYear = Number(today?.slice(0, 4) ?? 0);
  const years = first && thisYear ? Array.from({ length: Math.min(YEARS_SHOWN, thisYear - Number(first.slice(0, 4)) + 1) }, (_, i) => `year:${thisYear - i}`) : [];
  const value = "preset" in period ? period.preset : "spec" in period ? period.spec : DATES;
  const listed = isPreset(value) || years.includes(value) || value === DATES;
  const pick = (next: string) => {
    if (next === DATES) setChoosing(true);
    else onChange(isPreset(next) ? { preset: next } : { spec: next });
  };
  return (
    <>
      <Select value={value} onValueChange={pick}>
        <SelectTrigger className={cn("h-9 w-full sm:w-52", className)} aria-label="Period" data-testid="insights-period">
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
            {/* The dates in the address are this item's value; choosing it again has to open the dialog too. */}
            <SelectItem value={DATES} disabled={"from" in period}>
              {"from" in period ? periodText(period) : "Choose dates…"}
            </SelectItem>
            {!listed && <SelectItem value={value}>{periodText(period)}</SelectItem>}
          </SelectGroup>
        </SelectContent>
      </Select>
      {"from" in period && (
        <Button variant="outline" size="icon-lg" aria-label="Change the dates" onClick={() => setChoosing(true)}>
          <CalendarDays aria-hidden />
        </Button>
      )}
      {choosing && <DatesDialog period={period} first={first ?? null} today={today ?? null} onClose={() => setChoosing(false)} onChange={onChange} />}
    </>
  );
}

function DatesDialog({ period, first, today, onClose, onChange }: { period: Period; first: string | null; today: string | null; onClose: () => void; onChange: (period: Period) => void }) {
  const [from, setFrom] = useState("from" in period ? period.from : "");
  const [to, setTo] = useState("from" in period ? period.to : (today ?? ""));
  const [tried, setTried] = useState(false);
  const problems = {
    from: isDay(from) ? null : "Choose the first day.",
    to: !isDay(to) ? "Choose the last day." : isDay(from) && to < from ? "The last day is before the first." : null,
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-sm">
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
      className={cn("h-9 sm:w-48", className)}
    />
  );
}

/** Fields that can be added here: the server lists all their values. */
export function quickFields(fields: readonly FieldInfo[]): FieldInfo[] {
  return fields.filter((f) => f.kind === "choice" && f.values.length > 1 && f.ops.includes("in"));
}

function AddFilter({ fields, filter, onChange }: { fields: FieldInfo[]; filter: FilterNode | null; onChange: (filter: FilterNode | null) => void }) {
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState(fields[0].key);
  const [chosen, setChosen] = useState<string[]>([]);
  const group = useId();
  const field = fields.find((f) => f.key === key) ?? fields[0];
  // One condition per field: choosing values again replaces what was chosen before.
  const others = partsOf(filter).filter((p) => !(isCondition(p) && p.field === field.key && p.op === "in"));
  const current = (of: string) => {
    const part = partsOf(filter).find((p) => isCondition(p) && p.field === of && p.op === "in");
    return part && isCondition(part) && Array.isArray(part.value) ? part.value.map(String) : [];
  };
  const add = () => {
    onChange(allOf(chosen.length ? [...others, { field: field.key, op: "in", value: chosen }] : others));
    setOpen(false);
  };
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (next) setChosen(current(field.key));
        setOpen(next);
      }}
    >
      <PopoverTrigger asChild>
        <Button variant="outline" size="lg" data-testid="insights-add-filter">
          <ListFilter aria-hidden /> Filter
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="grid w-72 gap-3">
        <FormField label="Filter by">
          {(c) => (
            <SelectField
              {...c}
              value={field.key}
              onValueChange={(next) => {
                setKey(next);
                setChosen(current(next));
              }}
              options={fields.map((f) => ({ value: f.key, label: f.label }))}
            />
          )}
        </FormField>
        <fieldset className="grid max-h-64 gap-1 overflow-y-auto">
          <legend className="sr-only">{field.label}</legend>
          {field.values.map((v) => {
            const id = `${group}-${v.id}`;
            return (
              <div key={v.id} className="flex min-h-8 items-center gap-2">
                <Checkbox id={id} checked={chosen.includes(v.id)} onCheckedChange={(on) => setChosen(on === true ? [...chosen, v.id] : chosen.filter((c) => c !== v.id))} />
                <Label htmlFor={id} className="flex-1 font-normal">
                  {v.label}
                </Label>
              </div>
            );
          })}
        </fieldset>
        <Button onClick={add} disabled={chosen.length === 0 && current(field.key).length === 0} className="justify-self-start">
          {chosen.length === 0 && current(field.key).length > 0 ? "Remove this filter" : "Use this filter"}
        </Button>
      </PopoverContent>
    </Popover>
  );
}

/** What is filtered, in words. `labels`: the names an answer gives (`result.labels`). */
export function FilterChips({ view, labels }: { view: InsightsView; labels?: Record<string, string> }) {
  const parts = partsOf(view.filter);
  const fields = view.dataset?.fields ?? [];
  if (parts.length === 0 || !view.dataset) return null;
  const unused = new Set(view.unused.map((p) => JSON.stringify(p)));
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid="insights-filters">
      <ul aria-label="Filters" className="contents">
        {parts.map((part, index) => {
          const off = unused.has(JSON.stringify(part));
          const text = off ? "A filter this page can’t use" : nodeText(part, fields, labels);
          return (
            <li key={JSON.stringify(part)} className={cn("flex max-w-full items-center gap-1 rounded-full border bg-card py-0.5 pr-0.5 pl-3 text-sm", off && "border-dashed text-muted-foreground")}>
              <span className="min-w-0 truncate" title={text}>
                {text}
              </span>
              <Button variant="ghost" size="icon-xs" className="rounded-full" aria-label={`Remove: ${text}`} onClick={() => view.setFilter(withoutPart(view.filter, index))}>
                <X aria-hidden />
              </Button>
            </li>
          );
        })}
      </ul>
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
  const quick = filters ? quickFields(view.dataset?.fields ?? []) : [];
  const setFilter = (filter: FilterNode | null) => {
    if (!view.setFilter(filter)) toast.error("This filter is too long for an address.");
  };
  return (
    <div className="grid min-w-0 gap-3" data-testid="insights-toolbar">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <PeriodPicker period={view.period} onChange={view.setPeriod} className="min-w-0 flex-1 sm:flex-none" />
        {compare && <ComparePicker period={view.period} compare={view.compare} onChange={view.setCompare} className="min-w-0" />}
        {quick.length > 0 && <AddFilter fields={quick} filter={view.filter} onChange={setFilter} />}
      </div>
      {filters && <FilterChips view={view} labels={labels} />}
    </div>
  );
}
