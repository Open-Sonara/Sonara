"use client";

/**
 * Sonara Time Machine (Phase 41): picks one period spec in the API's grammar (`lib/timemachine/periods.ts`): a kind
 * (year, month, season, week, day, decade, dates, years ago, your first year, your earliest month, a random month, a
 * listening era, a life chapter) and its fields. Eras and chapters come from `GET /timemachine/periods` (`extra`) and
 * are offered only when there are some. `onChange` gets only complete specs the API accepts; the period's name, days
 * and coverage are the server's (`GET /timemachine/periods/resolve`), shown below the fields as they change. Plain
 * labelled controls in a fieldset: keyboard-operable, and the fields wrap on a 360 px phone.
 */
import { useQuery } from "@tanstack/react-query";
import { Shuffle } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { SelectField, type Option } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { formatDay } from "@/lib/timemachine/format";
import {
  buildPeriodSpec,
  defaultDraft,
  isoWeekOf,
  MAX_YEAR,
  MIN_YEAR,
  MONTH_NAMES,
  newSeed,
  parseDay,
  parsePeriodSpec,
  PERIOD_KINDS,
  type PeriodDraft,
  type PeriodKind,
  SEASON_LABELS,
  SEASONS,
  type Season,
} from "@/lib/timemachine/periods";
import type { ResolvedPeriod } from "@/lib/timemachine/types";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { cn } from "@/lib/utils";
import { CoverageNote } from "./coverage-note";

export interface PeriodPickerProps {
  /** The chosen spec (null: none yet; the picker starts from the current year). */
  value: string | null;
  /** Called with each complete spec the person picks. */
  onChange: (spec: string) => void;
  /** The fieldset's legend (default "Period"). */
  label?: string;
  /** The kinds to offer (default every kind the API resolves; eras and chapters only when there are some). */
  kinds?: PeriodKind[];
  /** Show the server's name, days and coverage for the value (default true). */
  showResolved?: boolean;
  /** The resolved period (with its coverage) once the server answered, null when it couldn't. */
  onResolved?: (period: ResolvedPeriod | null) => void;
  disabled?: boolean;
  className?: string;
  testId?: string;
}

const MONTHS: Option[] = MONTH_NAMES.map((name, i) => ({ value: String(i + 1), label: name }));
const SEASON_OPTIONS: Option<Season>[] = SEASONS.map((s) => ({ value: s, label: SEASON_LABELS[s] }));

/** The 1970s up to today's decade, newest first. */
function decadeOptions(today: string | undefined): Option[] {
  const year = Math.min(MAX_YEAR, Number((today ?? "").slice(0, 4)) || new Date().getFullYear());
  const options: Option[] = [];
  for (let start = year - (year % 10); start >= MIN_YEAR; start -= 10) options.push({ value: String(start), label: `${start}s` });
  return options;
}

type Listed = { spec: string; label: string; start_day: string; end_day: string };

function listedOptions(list: Listed[] | undefined, kind: "era" | "chapter", current: PeriodDraft): Option[] {
  const options = (list ?? []).map((e) => ({ value: e.spec.slice(kind.length + 1), label: `${e.label} (${formatDay(e.start_day)} – ${formatDay(e.end_day)})` }));
  if (current.kind === kind && current.id && !options.some((o) => o.value === current.id)) options.unshift({ value: current.id, label: kind === "era" ? "This listening era" : "This life chapter" });
  return options;
}

function YearField({ value, onChange, label = "Year" }: { value: string; onChange: (v: string) => void; label?: string }) {
  return (
    <FormField label={label} className="w-28">
      {(control) => <Input {...control} inputMode="numeric" autoComplete="off" maxLength={4} value={value} onChange={(e) => onChange(e.target.value.replace(/\D/g, ""))} />}
    </FormField>
  );
}

function DateField({ label, value, onChange, hint }: { label: string; value: string; onChange: (v: string) => void; hint?: string }) {
  return (
    <FormField label={label} hint={hint} className="w-44">
      {(control) => <Input {...control} type="date" min={`${MIN_YEAR}-01-01`} max={`${MAX_YEAR}-12-31`} value={value} onChange={(e) => onChange(e.target.value)} />}
    </FormField>
  );
}

function Resolved({ spec, onResolved }: { spec: string; onResolved?: (period: ResolvedPeriod | null) => void }) {
  const query = useQuery({
    queryKey: timeMachineKeys.resolve(spec),
    queryFn: () => timeMachineApi.resolve(spec),
    // An invalid spec (422) or a missing era or chapter (404) won't change by asking again.
    retry: (failures, error) => !(isApiError(error) && error.status >= 400 && error.status < 500) && retryUnlessDisabled(failures, error),
    staleTime: 60_000,
  });
  const period = query.data?.items[0] ?? null;
  // The latest callback, so a parent's inline function doesn't make the effect run on every render.
  const callback = useRef(onResolved);
  useEffect(() => {
    callback.current = onResolved;
  });
  useEffect(() => {
    if (query.isSuccess) callback.current?.(period);
    else if (query.isError) callback.current?.(null);
  }, [period, query.isSuccess, query.isError]);
  let body: ReactNode;
  if (query.isPending) body = <span className="text-muted-foreground">Finding the period…</span>;
  else if (query.isError) {
    const error = query.error;
    const message =
      isApiError(error) && error.status === 404
        ? "That listening era or life chapter isn’t there any more."
        : isApiError(error)
          ? (error.fieldErrors.period ?? error.message)
          : errorMessage(error, "Couldn’t check that period.");
    body = (
      <span className="text-destructive" data-testid="timemachine-period-error">
        {message.charAt(0).toUpperCase() + message.slice(1)}
      </span>
    );
  } else if (period) {
    const single = period.start_day === period.end_day;
    body = (
      <span className="grid gap-1">
        <span>
          <strong className="font-semibold" data-testid="timemachine-period-label">
            {period.label}
          </strong>
          <span className="text-muted-foreground">
            {" "}
            · {single ? formatDay(period.start_day, "long") : `${formatDay(period.start_day)} – ${formatDay(period.end_day)}`}
          </span>
        </span>
        {period.partial_reasons.includes("future") && <span className="text-muted-foreground">Days after today aren’t counted.</span>}
        {period.partial_reasons.includes("before_history") && <span className="text-muted-foreground">It starts before your first known listen.</span>}
        <CoverageNote coverage={period.coverage} />
      </span>
    );
  } else body = <span className="text-muted-foreground">Sonara couldn’t find that period.</span>;
  return (
    <div role="status" aria-live="polite" className="min-w-0 text-sm" data-testid="timemachine-period-resolved">
      {body}
    </div>
  );
}

export function PeriodPicker({ value, onChange, label = "Period", kinds, showResolved = true, onResolved, disabled, className, testId = "timemachine-period-picker" }: PeriodPickerProps) {
  const periods = useQuery({ queryKey: timeMachineKeys.periods, queryFn: timeMachineApi.periods, retry: retryUnlessDisabled, staleTime: 60_000 });
  const today = periods.data?.today;
  const [draft, setDraft] = useState<PeriodDraft>(() => {
    const parsed = parsePeriodSpec(value, today);
    return value === null && kinds?.length && !kinds.includes(parsed.kind) ? defaultDraft(kinds[0], today) : parsed;
  });
  const [synced, setSynced] = useState(value);
  if (value !== synced) {
    // The value changed from outside (a link, a reset): show it, unless it's the spec these fields already make.
    setSynced(value);
    if (value && buildPeriodSpec(draft).spec !== value) setDraft(parsePeriodSpec(value, today));
  }
  const built = buildPeriodSpec(draft);
  // Without a value the picker starts from the current year: report it, so what the fields show is what's chosen.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    if (value === null && built.spec) onChange(built.spec);
  }, [value, built.spec, onChange]);
  const shownError = useDebouncedValue(built.error ?? null, 600);
  const resolvedSpec = useDebouncedValue(value, 300);
  const hintId = useId();

  const extra = periods.data?.extra ?? {};
  const eraOptions = listedOptions(extra.eras, "era", draft);
  const chapterOptions = listedOptions(extra.chapters, "chapter", draft);
  const offered = PERIOD_KINDS.filter((k) => (!kinds || kinds.includes(k.kind)) && (k.kind === "era" ? eraOptions.length > 0 : k.kind === "chapter" ? chapterOptions.length > 0 : true));
  const kindOptions: Option<PeriodKind>[] = offered.map((k) => ({ value: k.kind, label: k.label }));
  if (!offered.some((k) => k.kind === draft.kind)) kindOptions.unshift({ value: draft.kind, label: PERIOD_KINDS.find((k) => k.kind === draft.kind)?.label ?? draft.kind });
  const hint = PERIOD_KINDS.find((k) => k.kind === draft.kind)?.hint;

  const update = (changes: Partial<PeriodDraft>) => {
    const next = { ...draft, ...changes };
    setDraft(next);
    const spec = buildPeriodSpec(next).spec;
    if (spec && spec !== value) onChange(spec);
  };
  const changeKind = (kind: PeriodKind) => {
    const fresh = defaultDraft(kind, today);
    // Keep what carries over (the year, the days); eras and chapters start with the first one listed.
    const id = kind === "era" ? (eraOptions[0]?.value ?? "") : kind === "chapter" ? (chapterOptions[0]?.value ?? "") : "";
    update({ ...fresh, year: draft.year || fresh.year, day: draft.day || fresh.day, from: draft.from || fresh.from, to: draft.to || fresh.to, kind, id });
  };

  const weekDay = draft.kind === "week" ? parseDay(draft.day) : null;
  const week = weekDay ? isoWeekOf(weekDay) : null;

  return (
    <fieldset className={cn("min-w-0", className)} disabled={disabled} data-testid={testId}>
      <legend className="mb-2 text-sm font-medium">{label}</legend>
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <FormField label="Kind of period" className="w-full min-[400px]:w-52">
          {(control) => <SelectField {...control} aria-describedby={hint ? hintId : undefined} value={draft.kind} onValueChange={changeKind} options={kindOptions} />}
        </FormField>
        {draft.kind === "year" && <YearField value={draft.year} onChange={(year) => update({ year })} />}
        {draft.kind === "month" && (
          <>
            <FormField label="Month" className="w-40">
              {(control) => <SelectField {...control} value={draft.month} onValueChange={(month) => update({ month })} options={MONTHS} />}
            </FormField>
            <YearField value={draft.year} onChange={(year) => update({ year })} />
          </>
        )}
        {draft.kind === "season" && (
          <>
            <FormField label="Season" className="w-36">
              {(control) => <SelectField {...control} value={draft.season} onValueChange={(season) => update({ season })} options={SEASON_OPTIONS} />}
            </FormField>
            <YearField value={draft.year} onChange={(year) => update({ year })} />
          </>
        )}
        {draft.kind === "week" && <DateField label="A day in the week" value={draft.day} onChange={(day) => update({ day })} hint={week ? `Week ${week.week} of ${week.year}` : undefined} />}
        {draft.kind === "day" && <DateField label="Day" value={draft.day} onChange={(day) => update({ day })} />}
        {draft.kind === "decade" && (
          <FormField label="Decade" className="w-36">
            {(control) => <SelectField {...control} value={draft.decade} onValueChange={(decade) => update({ decade })} options={decadeOptions(today)} />}
          </FormField>
        )}
        {draft.kind === "range" && (
          <>
            <DateField label="From" value={draft.from} onChange={(from) => update({ from })} />
            <DateField label="To" value={draft.to} onChange={(to) => update({ to })} />
          </>
        )}
        {draft.kind === "ago" && (
          <FormField label="Years ago" className="w-28">
            {(control) => <Input {...control} inputMode="numeric" autoComplete="off" maxLength={3} value={draft.ago} onChange={(e) => update({ ago: e.target.value.replace(/\D/g, "") })} aria-describedby={[control["aria-describedby"], hintId].filter(Boolean).join(" ") || undefined} />}
          </FormField>
        )}
        {draft.kind === "random" && (
          <Button type="button" variant="outline" className="mt-6" onClick={() => update({ seed: newSeed() })} data-testid="timemachine-period-reroll">
            <Shuffle aria-hidden /> Pick another month
          </Button>
        )}
        {draft.kind === "era" && (
          <FormField label="Listening era" className="w-full sm:w-80">
            {(control) => <SelectField {...control} value={draft.id} onValueChange={(id) => update({ id })} options={eraOptions} placeholder="Choose an era" />}
          </FormField>
        )}
        {draft.kind === "chapter" && (
          <FormField label="Life chapter" className="w-full sm:w-80">
            {(control) => <SelectField {...control} value={draft.id} onValueChange={(id) => update({ id })} options={chapterOptions} placeholder="Choose a chapter" />}
          </FormField>
        )}
      </div>
      {hint && (
        <p id={hintId} className="mt-2 text-xs text-muted-foreground">
          {hint}
        </p>
      )}
      {built.error && shownError && (
        <p className="mt-2 text-[0.8rem] text-destructive" role="alert" data-testid="timemachine-period-invalid">
          {built.error}
        </p>
      )}
      {showResolved && resolvedSpec && !built.error && (
        <div className="mt-2">
          <Resolved spec={resolvedSpec} onResolved={onResolved} />
        </div>
      )}
    </fieldset>
  );
}
