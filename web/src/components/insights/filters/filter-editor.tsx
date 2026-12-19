"use client";

/**
 * Sonara Insights (Phase 43, 58.37): editing a filter. One condition is one line; groups ("all of these", "any of these",
 * "none of these") come only when somebody asks for them. What it means is said in a sentence below, and what is wrong at
 * the condition it's about.
 */
import { ListPlus, Plus, Trash2 } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { SingleSelect } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { MAX_CONDITIONS, nodeText, opText } from "@/lib/insights/filters";
import type { DatasetInfo, FieldInfo, FilterNode, FilterOp } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import {
  addTo,
  canNest,
  countConditions,
  type EditCondition,
  type EditGroup,
  editTree,
  firstField,
  type Match,
  newCondition,
  newGroup,
  opsFor,
  problemsOf,
  refusedAt,
  removePart,
  sentTree,
  setMatch,
  updateCondition,
  valueFor,
} from "@/lib/insights/w4/filter-tree";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { cn } from "@/lib/utils";
import { WrittenValue } from "./value-inputs";
import { ValuePicker } from "./value-picker";

const MATCHES: { value: Match; label: string }[] = [
  { value: "all", label: "All of these are true" },
  { value: "any", label: "At least one of these is true" },
  { value: "none", label: "None of these is true" },
];

export interface FilterDraft {
  tree: EditGroup;
  setTree: (tree: EditGroup) => void;
  /** The filter as it would be sent; null for none. */
  filter: FilterNode | null;
  /** Conditions with nothing to say yet, or with something impossible. */
  problems: ReadonlyMap<string, string>;
  /** Show the problems (after the first attempt to use it), and whether there are none. */
  check: () => boolean;
  checked: boolean;
  /** What the server said about it, put at its conditions; the rest comes back to be shown elsewhere. */
  refuse: (error: unknown, path?: string) => string[];
  refused: ReadonlyMap<string, string>;
  /** Start again with another filter. */
  reset: (filter: FilterNode | null) => void;
  changed: boolean;
}

const NONE: ReadonlyMap<string, string> = new Map();

/** A filter being edited, kept by the dialog or form around `FilterEditor`. */
export function useFilterDraft(initial: FilterNode | null, fields: readonly FieldInfo[]): FilterDraft {
  const [tree, setTreeState] = useState(() => editTree(initial, fields));
  const [start, setStart] = useState(() => JSON.stringify(sentTree(tree).filter));
  const [checked, setChecked] = useState(false);
  const [refused, setRefused] = useState<ReadonlyMap<string, string>>(NONE);
  const problems = useMemo(() => problemsOf(tree, fields), [tree, fields]);
  const { filter } = useMemo(() => sentTree(tree), [tree]);
  return {
    tree,
    setTree: (next) => {
      setTreeState(next);
      setRefused(NONE);
    },
    filter,
    problems,
    checked,
    check: () => {
      setChecked(true);
      return problems.size === 0;
    },
    refused,
    refuse: (error, path = "filters") => {
      const { at, rest } = refusedAt(error, sentTree(tree, path).places, path);
      setRefused(at);
      return rest;
    },
    reset: (next) => {
      const fresh = editTree(next, fields);
      setTreeState(fresh);
      setStart(JSON.stringify(sentTree(fresh).filter));
      setChecked(false);
      setRefused(NONE);
    },
    changed: JSON.stringify(filter) !== start,
  };
}

interface Context {
  dataset: DatasetInfo;
  draft: FilterDraft;
  weekStarts: string;
  /** Where the focus goes after something was added or removed. */
  focusNext: (id: string) => void;
}

/** More than this many choices get a search. */
export const MANY = 15;

/** The fields of a dataset, in their groups when they have some. */
function FieldSelect({ fields, value, onChange, label }: { fields: readonly FieldInfo[]; value: string; onChange: (key: string) => void; label: string }) {
  const groups = [...new Set(fields.map((f) => f.group))];
  if (fields.length > MANY)
    return <SingleSelect label={label} nameWithValue placeholder="Choose" value={value} onChange={onChange} options={groups.flatMap((g) => fields.filter((f) => f.group === g)).map((f) => ({ value: f.key, label: f.label, group: f.group || undefined }))} emptyText="Nothing with this name." className="sm:w-48" />;
  const items = (list: readonly FieldInfo[]) =>
    list.map((f) => (
      <SelectItem key={f.key} value={f.key}>
        {f.label}
      </SelectItem>
    ));
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="w-full min-w-0 sm:w-48" aria-label={label} data-testid="filter-field">
        <SelectValue placeholder="Choose" />
      </SelectTrigger>
      <SelectContent className="max-h-80">
        {groups.length < 2
          ? items(fields)
          : groups.map((g) => (
              <SelectGroup key={g}>
                {g && <SelectLabel>{g}</SelectLabel>}
                {items(fields.filter((f) => f.group === g))}
              </SelectGroup>
            ))}
      </SelectContent>
    </Select>
  );
}

const WRITTEN: ReadonlySet<string> = new Set(["number", "text", "time"]);

function ConditionLine({ ctx, condition, number, onRemove }: { ctx: Context; condition: EditCondition; number: string; onRemove: () => void }) {
  const { dataset, draft } = ctx;
  const errorId = useId();
  const field = dataset.fields.find((f) => f.key === condition.field);
  const error = draft.refused.get(condition.id) ?? (draft.checked ? draft.problems.get(condition.id) : undefined);
  const set = (patch: Partial<Pick<EditCondition, "field" | "op" | "value">>) => draft.setTree(updateCondition(draft.tree, condition.id, patch));
  const { op, value } = condition;
  const common = { invalid: Boolean(error), describedBy: error ? errorId : undefined };
  const list = op === "in" || op === "not_in";
  const known = op === "empty" || op === "not_empty";
  return (
    <li className="grid min-w-0 gap-1.5" data-testid="filter-condition" data-node={condition.id}>
      <div className="flex min-w-0 flex-wrap items-start gap-2" role="group" aria-label={`Condition ${number}`}>
        <FieldSelect
          fields={field ? dataset.fields : [...dataset.fields, { key: condition.field, label: "Not available here", group: "" } as FieldInfo]}
          value={condition.field}
          label="What"
          onChange={(key) => {
            const next = dataset.fields.find((f) => f.key === key);
            if (next) set({ field: key, op: newCondition(next).op, value: newCondition(next).value });
          }}
        />
        {field && (
          <SelectField
            aria-label="How"
            className="w-full min-w-0 sm:w-40"
            value={op}
            onValueChange={(next: FilterOp) => set({ op: next, value: valueFor(next, value) })}
            options={opsFor(field, op).map((o) => ({ value: o, label: opText(o, field) }))}
          />
        )}
        {field && !known && (field.kind === "choice" || field.kind === "entity") && (
          <ValuePicker
            dataset={dataset}
            field={field}
            multiple={list}
            value={value === null ? [] : Array.isArray(value) ? value.map(String) : [String(value)]}
            onChange={(next) => set({ value: next.length === 0 ? null : list ? next : next[0] })}
            {...common}
          />
        )}
        {field?.kind === "bool" && !known && (
          <SelectField
            aria-label={field.label}
            className="w-24"
            value={value === false ? "no" : "yes"}
            onValueChange={(next) => set({ value: next === "yes" })}
            options={[
              { value: "yes", label: "Yes" },
              { value: "no", label: "No" },
            ]}
          />
        )}
        {field && WRITTEN.has(field.kind) && !known && !list && op !== "between" && (
          <WrittenValue
            key={field.key}
            field={field}
            value={value === null || Array.isArray(value) || typeof value === "boolean" ? null : value}
            onChange={(next) => set({ value: next })}
            label={field.label}
            weekStarts={ctx.weekStarts}
            {...common}
          />
        )}
        {field && op === "between" && <Between key={`${field.key}-between`} field={field} pair={Array.isArray(value) ? value : [null, null]} onChange={(next) => set({ value: next })} weekStarts={ctx.weekStarts} {...common} />}
        {/* Several days or numbers come with a link or a saved filter; they're shown, and replaced by choosing another way to compare. */}
        {field && WRITTEN.has(field.kind) && list && Array.isArray(value) && (
          <p className="min-w-0 flex-1 self-center text-sm">{value.map((v) => nodeText({ field: field.key, op: "eq", value: v }, [field]).slice(`${field.label} is `.length)).join(", ")}</p>
        )}
        <Button type="button" variant="ghost" size="icon" className="ml-auto" aria-label={`Remove condition ${number}`} onClick={onRemove}>
          <Trash2 aria-hidden />
        </Button>
      </div>
      {error && (
        <p id={errorId} role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
    </li>
  );
}

/** Two ends. Each is kept while the other is still missing. */
function Between({ field, pair, onChange, ...common }: { field: FieldInfo; pair: (string | number | null)[]; onChange: (value: (string | number)[] | null) => void; weekStarts: string; invalid?: boolean; describedBy?: string }) {
  const [ends, setEnds] = useState(pair);
  const set = (index: 0 | 1, next: string | number | null) => {
    const both = index === 0 ? [next, ends[1]] : [ends[0], next];
    setEnds(both);
    onChange(both[0] === null || both[1] === null ? null : (both as (string | number)[]));
  };
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <WrittenValue field={field} value={ends[0]} onChange={(v) => set(0, v)} label={`${field.label} from`} {...common} />
      <span className="text-sm text-muted-foreground">and</span>
      <WrittenValue field={field} value={ends[1]} onChange={(v) => set(1, v)} label={`${field.label} to`} {...common} />
    </div>
  );
}

function GroupBox({ ctx, group, root, number }: { ctx: Context; group: EditGroup; root: boolean; number?: string }) {
  const { draft, dataset } = ctx;
  const conditions = countConditions(draft.tree);
  // One condition is one line: how several belong together only matters once there are several.
  const matters = !root || group.parts.length > 1 || group.match !== "all" || group.parts.some((p) => p.type === "group");
  const error = draft.refused.get(group.id) ?? draft.problems.get(group.id);
  const numberOf = (index: number) => (number ? `${number}.${index + 1}` : String(index + 1));
  const add = () => {
    // The next one starts with the field of the one before: the same question about another value is common.
    const last = [...group.parts].reverse().find((p): p is EditCondition => p.type === "condition");
    const fresh = newCondition(dataset.fields.find((f) => f.key === last?.field) ?? firstField(dataset.fields));
    draft.setTree(addTo(draft.tree, group.id, fresh));
    ctx.focusNext(fresh.id);
  };
  const remove = (id: string, index: number) => {
    const next = group.parts[index + 1] ?? group.parts[index - 1];
    draft.setTree(removePart(draft.tree, id));
    ctx.focusNext(next?.id ?? group.id);
  };
  return (
    <div role="group" aria-label={root ? "Conditions" : `Group ${number}`} className={cn("grid min-w-0 gap-3", !root && "rounded-lg border p-3")} data-testid={root ? "filter-root" : "filter-group"} data-node={group.id}>
      {matters && (
        <div className="flex min-w-0 items-center gap-2">
          <SelectField
            aria-label="How these belong together"
            className="w-full min-w-0 sm:w-64"
            value={group.match}
            onValueChange={(match: Match) => draft.setTree(setMatch(draft.tree, group.id, match))}
            options={MATCHES}
          />
          {!root && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="ml-auto"
              aria-label={`Remove group ${number}`}
              onClick={() => {
                draft.setTree(removePart(draft.tree, group.id));
                ctx.focusNext(draft.tree.id);
              }}
            >
              <Trash2 aria-hidden />
            </Button>
          )}
        </div>
      )}
      {group.parts.length > 0 && (
        <ul className="grid min-w-0 gap-3">
          {group.parts.map((part, index) =>
            part.type === "group" ? (
              <li key={part.id} className="min-w-0">
                <GroupBox ctx={ctx} group={part} root={false} number={numberOf(index)} />
              </li>
            ) : (
              <ConditionLine key={part.id} ctx={ctx} condition={part} number={numberOf(index)} onRemove={() => remove(part.id, index)} />
            ),
          )}
        </ul>
      )}
      {error && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={add} disabled={conditions >= MAX_CONDITIONS} data-testid="filter-add">
          <Plus aria-hidden /> {group.parts.length ? "Add a condition" : "Filter by something"}
        </Button>
        {conditions > 0 && canNest(draft.tree, group.id) && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              const fresh = newCondition(firstField(dataset.fields));
              draft.setTree(addTo(draft.tree, group.id, newGroup(group.match === "any" ? "all" : "any", [fresh])));
              ctx.focusNext(fresh.id);
            }}
          >
            <ListPlus aria-hidden /> Add a group
          </Button>
        )}
      </div>
    </div>
  );
}

/** What the filter means, in a sentence. */
export function FilterSentence({ dataset, filter, incomplete = false }: { dataset: DatasetInfo; filter: FilterNode | null; incomplete?: boolean }) {
  const { names, waiting } = useFilterNames(dataset, incomplete ? null : filter);
  return (
    <p className="text-sm text-pretty text-muted-foreground" data-testid="filter-sentence" aria-live="polite">
      {incomplete ? "Finish the conditions to see what the filter means." : filter === null ? "Nothing is filtered: everything counts." : `Only what matches counts: ${nodeText(filter, dataset.fields, names, waiting ? "…" : undefined)}.`}
    </p>
  );
}

export function FilterEditor({ dataset, draft }: { dataset: DatasetInfo; draft: FilterDraft }) {
  const weekStarts = useInsightsStatus().data?.week_starts ?? "monday";
  const box = useRef<HTMLDivElement>(null);
  const [focus, setFocus] = useState<{ id: string } | null>(null);
  useEffect(() => {
    if (!focus) return;
    const place = box.current?.querySelector<HTMLElement>(`[data-node="${focus.id}"]`);
    (place?.querySelector<HTMLElement>("button") ?? box.current?.querySelector<HTMLElement>('[data-testid="filter-add"]'))?.focus();
  }, [focus]);
  if (dataset.fields.length === 0) return <p className="text-sm text-muted-foreground">“{dataset.label}” can’t be filtered.</p>;
  return (
    <div ref={box} className="grid min-w-0 gap-4" data-testid="filter-editor">
      <GroupBox ctx={{ dataset, draft, weekStarts, focusNext: (id) => setFocus({ id }) }} group={draft.tree} root />
      <FilterSentence dataset={dataset} filter={draft.filter} incomplete={draft.problems.size > 0} />
    </div>
  );
}
