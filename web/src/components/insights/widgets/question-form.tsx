"use client";

/**
 * Sonara Insights (Phase 43, 58.36): a question as a form: which data, what is counted, split by what, only some of it, in
 * which order and how many. The choices are what this server and this account have (`GET /insights/datasets`).
 */
import { ListFilter, X } from "lucide-react";
import { useId, useRef, useState } from "react";
import { SingleSelect } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { nodeText } from "@/lib/insights/filters";
import { COMPARE_LABELS, DEFAULT_PERIOD, periodText } from "@/lib/insights/period";
import type { CompareTo, DatasetInfo, FilterNode, InsightsVocabulary, Period } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { changeQuestion, datasetGroups, externalOf, orderOf, orders, type Question, startQuestion } from "@/lib/insights/w4/building";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import type { PageFrame } from "@/lib/insights/w4/widget-answers";
import { FilterDialog } from "../filters/filter-dialog";
import { MANY } from "../filters/filter-editor";
import { PeriodPicker } from "../toolbar";

interface Pick {
  key: string;
  label: string;
  description?: string;
}

/** Several things in an order: what is picked, each with a button to take it out, and a list to add one. */
function Picks({ label, hint, add, options, value, most, least = 0, onChange, testId }: { label: string; hint?: string; add: string; options: readonly Pick[]; value: readonly string[]; most: number; least?: number; onChange: (value: string[]) => void; testId: string }) {
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const left = options.filter((o) => !value.includes(o.key));
  const name = (key: string) => options.find((o) => o.key === key);
  return (
    <div ref={box} role="group" aria-labelledby={id} className="grid gap-2" data-testid={testId}>
      <p id={id} className="text-sm font-medium">
        {label}
      </p>
      {value.length > 0 && (
        <ul className="grid gap-1">
          {value.map((key) => (
            <li key={key} className="flex min-w-0 items-start gap-2 rounded-lg border py-1 pr-1 pl-3">
              <div className="grid min-w-0 flex-1 py-0.5">
                <span className="text-sm break-words">{name(key)?.label ?? `${key} (not there any more)`}</span>
                {name(key)?.description && <span className="text-xs text-pretty text-muted-foreground">{name(key)?.description}</span>}
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                disabled={value.length <= least}
                aria-label={`Take out ${name(key)?.label ?? key}`}
                onClick={() => {
                  onChange(value.filter((k) => k !== key));
                  requestAnimationFrame(() => box.current?.querySelector<HTMLElement>("button:not(:disabled)")?.focus());
                }}
              >
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {left.length > MANY && value.length < most && <SingleSelect label={add} placeholder={add} value={null} onChange={(key) => onChange([...value, key])} options={left.map((o) => ({ value: o.key, label: o.label }))} emptyText="Nothing with this name." className="sm:w-64" />}
      {left.length > 0 && left.length <= MANY && value.length < most && (
        // It only adds, so it never holds a value of its own.
        <Select value="" onValueChange={(key) => key && onChange([...value, key])}>
          <SelectTrigger className="w-full min-w-0 sm:w-64" aria-label={add} data-testid={`${testId}-add`}>
            <SelectValue placeholder={add} />
          </SelectTrigger>
          <SelectContent className="max-h-80">
            {left.map((o) => (
              <SelectItem key={o.key} value={o.key}>
                {o.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      {hint && <p className="text-[0.8rem] text-muted-foreground">{hint}</p>}
    </div>
  );
}

const withModule = (info: Pick): Pick => {
  const from = externalOf(info);
  return from ? { key: info.key, label: `${info.label} (from ${from})`, description: info.description } : info;
};

export function QuestionForm({ question, datasets, limits, onChange }: { question: Question; datasets: readonly DatasetInfo[]; limits: InsightsVocabulary["limits"]; onChange: (question: Question) => void }) {
  const dataset = datasets.find((d) => d.key === question.dataset);
  const change = (part: Partial<Question>) => onChange(changeQuestion(question, part, dataset));
  const grouped = question.dimensions.length > 0;
  return (
    <div className="grid gap-5">
      <FormField label="About" hint={dataset?.description}>
        {(c) => (
          <Select
            value={dataset ? question.dataset : ""}
            onValueChange={(key) => {
              const next = datasets.find((d) => d.key === key);
              if (next && key !== question.dataset) onChange(startQuestion(next));
            }}
          >
            <SelectTrigger {...c} className="w-full min-w-0" data-testid="question-dataset">
              <SelectValue placeholder="Choose" />
            </SelectTrigger>
            <SelectContent className="max-h-80">
              {datasetGroups(datasets).map((g) => (
                <SelectGroup key={g.label}>
                  <SelectLabel>{g.label}</SelectLabel>
                  {g.datasets.map((d) => (
                    <SelectItem key={d.key} value={d.key}>
                      {d.label}
                    </SelectItem>
                  ))}
                </SelectGroup>
              ))}
            </SelectContent>
          </Select>
        )}
      </FormField>
      {!dataset ? (
        <p className="text-sm text-muted-foreground">What this was about isn’t there any more. Choose something else.</p>
      ) : (
        <>
          <Picks label="What to count" add="Add a number" options={dataset.metrics.map(withModule)} value={question.metrics} most={limits.metrics} least={1} onChange={(metrics) => change({ metrics })} testId="question-metrics" />
          <Picks
            label="Split by"
            add={grouped ? "Split further" : "Choose how to split it"}
            hint={grouped ? undefined : "Without this, it’s one number for the whole period."}
            options={dataset.dimensions.map(withModule)}
            value={question.dimensions}
            most={limits.dimensions}
            onChange={(dimensions) => change({ dimensions })}
            testId="question-dimensions"
          />
          <FilterPart dataset={dataset} value={question.filters} onChange={(filters) => change({ filters })} label="Only some of it" />
          {grouped && (
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField label="Order">
                {(c) => {
                  const list = orders(question, dataset);
                  const value = question.sort ? `${question.sort.by}:${question.sort.direction}` : "";
                  return <SelectField {...c} value={value || "usual"} onValueChange={(v) => change({ sort: v === "usual" ? null : orderOf(v) })} options={list.map((o) => ({ value: o.value || "usual", label: o.label }))} />;
                }}
              </FormField>
              <FormField label="How many" optional hint={question.dimensions.length > 1 ? "Of the first split." : undefined} error={question.limit !== null && (question.limit < 1 || question.limit > limits.rows) ? `From 1 to ${limits.rows}.` : null}>
                {(c) => <NumberInput {...c} value={question.limit} placeholder="The usual number" onValueChange={(n) => change({ limit: Number.isNaN(n) ? null : Math.round(n) })} data-testid="question-limit" />}
              </FormField>
            </div>
          )}
          {grouped && question.limit !== null && (
            <SwitchRow className="py-0" title="One row for the rest" description="Everything after the last one, added up." control={(c) => <Switch {...c} checked={question.other} onCheckedChange={(other) => change({ other })} />} />
          )}
        </>
      )}
    </div>
  );
}

/** A filter with its sentence and a button to change it. */
export function FilterPart({ dataset, value, onChange, label }: { dataset: DatasetInfo; value: FilterNode | null; onChange: (value: FilterNode | null) => void; label: string }) {
  const [open, setOpen] = useState(false);
  const { names, waiting } = useFilterNames(dataset, value);
  if (dataset.fields.length === 0) return null;
  return (
    <div className="grid gap-2">
      <p className="text-sm font-medium">{label}</p>
      {value && (
        <p className="text-sm text-pretty text-muted-foreground" dir="auto" data-testid="question-filter">
          {nodeText(value, dataset.fields, names, waiting ? "…" : undefined)}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
          <ListFilter aria-hidden /> {value ? "Change the filter" : "Add a filter"}
        </Button>
        {value && (
          <Button type="button" variant="ghost" size="sm" onClick={() => onChange(null)}>
            Remove it
          </Button>
        )}
      </div>
      {open && <FilterDialog dataset={dataset} value={value} onApply={(next) => onChange(next)} onClose={() => setOpen(false)} />}
    </div>
  );
}

const SAME = "same";

/** A period and a comparison of the widget's own, instead of the page's. */
export function OwnTimes({
  what,
  frame,
  period,
  compare,
  timeless,
  onPeriod,
  onCompare,
}: {
  what: "dashboard" | "report";
  frame: PageFrame;
  period: Period | null;
  compare: CompareTo | "none" | null;
  timeless: boolean;
  onPeriod: (period: Period | null) => void;
  onCompare: (compare: CompareTo | "none" | null) => void;
}) {
  const usual = useInsightsStatus().data?.default_period;
  if (timeless) return <p className="text-sm text-muted-foreground">This is how things are now, so it takes no period.</p>;
  const theirs = frame.period ?? (what === "dashboard" ? (usual ? { preset: usual } : DEFAULT_PERIOD) : null);
  return (
    <div className="grid gap-4">
      <SwitchRow
        className="py-0"
        title="A period of its own"
        description={period ? `Whatever the ${what} shows.` : `It follows the ${what}${theirs ? `: ${periodText(theirs)}` : ""}.`}
        control={(c) => <Switch {...c} checked={period !== null} onCheckedChange={(on) => onPeriod(on ? (theirs ?? { preset: "last_30" }) : null)} />}
      />
      {period && (
        <div className="flex items-center gap-2">
          <PeriodPicker period={period} onChange={onPeriod} />
        </div>
      )}
      <FormField label="Compare with">
        {(c) => (
          <SelectField
            {...c}
            value={compare ?? SAME}
            onValueChange={(v) => onCompare(v === SAME ? null : (v as CompareTo | "none"))}
            options={[
              { value: SAME, label: `As the ${what} does` },
              { value: "none", label: "Nothing" },
              { value: "previous", label: COMPARE_LABELS.previous },
              { value: "year_before", label: COMPARE_LABELS.year_before },
            ]}
          />
        )}
      </FormField>
    </div>
  );
}
