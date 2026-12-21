"use client";

/**
 * Sonara Visualizer (Phase 44), U2: the "When" of a rule: conditions in groups ("all of these" / "any of these"), each a
 * field the server offers, how it compares and a value of the field's kind. Things (songs, artists, genres, playlists …)
 * are chosen with the same pickers as in Flow; Time Machine eras from one's own.
 */
import { useQuery } from "@tanstack/react-query";
import { FolderPlus, Plus, X } from "lucide-react";
import { useId } from "react";
import { EntityPicker, type EntityLists } from "@/components/flow/editor/entity-picker";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { FlowFieldType } from "@/lib/flow/types";
import { eraKeys, erasApi } from "@/lib/timemachine/eras";
import { cn } from "@/lib/utils";
import { conditionProblem, countNodes, groupItems, groupMode, isGroup, makeGroup, newCondition, OP_WORDS, withOp } from "@/lib/viz-app/center/rules";
import type { RuleCondition, RuleField, RuleGroup, RuleLimits, RuleNode, RuleOp } from "@/lib/viz-app/center/types";

export interface Names {
  names: Readonly<Record<string, string>>;
  onName: (id: string, name: string) => void;
}

interface Shared extends Names {
  fields: readonly RuleField[];
  limits: RuleLimits;
  lists: EntityLists;
  /** Whether problems are shown (after "Save" was pressed once). */
  showProblems: boolean;
  /** Conditions in the whole rule, for the limit. */
  total: number;
}

export function GroupEditor({ group, onChange, depth = 1, onRemove, ...shared }: Omit<Shared, "total"> & { group: RuleGroup; onChange: (group: RuleGroup) => void; depth?: number; onRemove?: () => void }) {
  return <Group group={group} onChange={onChange} depth={depth} onRemove={onRemove} {...shared} total={countNodes(group)} />;
}

function Group({ group, onChange, depth, onRemove, ...shared }: Shared & { group: RuleGroup; onChange: (group: RuleGroup) => void; depth: number; onRemove?: () => void }) {
  const id = useId();
  const mode = groupMode(group);
  const items = groupItems(group);
  const full = shared.total >= shared.limits.conditions;
  const set = (next: RuleNode[]) => onChange(makeGroup(mode, next));
  const first = shared.fields[0];
  return (
    <div className={cn("grid gap-3", depth > 1 && "rounded-lg border bg-muted/30 p-3")} data-testid="viz-rule-group">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={`${id}-mode`} className="text-sm">
          {depth > 1 ? "A group that fits when" : "It fits when"}
        </label>
        <Select value={mode} onValueChange={(v) => onChange(makeGroup(v as "all" | "any", items))}>
          <SelectTrigger id={`${id}-mode`} className="h-8 w-auto">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">all of these fit</SelectItem>
            <SelectItem value="any">any of these fits</SelectItem>
          </SelectContent>
        </Select>
        {onRemove && (
          <Button type="button" variant="ghost" size="sm" className="ml-auto" onClick={onRemove}>
            <X aria-hidden />
            Take the group out
          </Button>
        )}
      </div>
      {items.length === 0 && depth === 1 && <p className="text-sm text-muted-foreground">Without conditions it always fits.</p>}
      <ul className="grid gap-3">
        {items.map((node, index) => (
          <li key={index} className="min-w-0">
            {isGroup(node) ? (
              <Group group={node} depth={depth + 1} onChange={(g) => set(items.map((n, i) => (i === index ? g : n)))} onRemove={() => set(items.filter((_, i) => i !== index))} {...shared} />
            ) : (
              <ConditionRow condition={node} onChange={(c) => set(items.map((n, i) => (i === index ? c : n)))} onRemove={() => set(items.filter((_, i) => i !== index))} {...shared} />
            )}
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" disabled={full || !first} onClick={() => set([...items, newCondition(first)])} data-testid="viz-rule-add-condition">
          <Plus aria-hidden />
          Add a condition
        </Button>
        {depth < shared.limits.depth && (
          <Button type="button" variant="ghost" size="sm" disabled={full || !first} onClick={() => set([...items, makeGroup(mode === "all" ? "any" : "all", [newCondition(first)])])}>
            <FolderPlus aria-hidden />
            Add a group
          </Button>
        )}
        {full && <span className="self-center text-xs text-muted-foreground">At most {shared.limits.conditions} in a rule.</span>}
      </div>
    </div>
  );
}

function ConditionRow({ condition, onChange, onRemove, ...shared }: Shared & { condition: RuleCondition; onChange: (c: RuleCondition) => void; onRemove: () => void }) {
  const id = useId();
  const field = shared.fields.find((f) => f.field === condition.field);
  const problem = shared.showProblems ? conditionProblem(condition, field, shared.limits) : null;
  return (
    <div className="grid gap-2 rounded-lg border p-3" data-testid="viz-rule-condition">
      <div className="flex flex-wrap items-start gap-2">
        <div className="grid min-w-40 flex-1 gap-1 sm:flex-none">
          <label htmlFor={`${id}-field`} className="sr-only">
            What it asks
          </label>
          <SelectField
            id={`${id}-field`}
            aria-invalid={undefined}
            aria-describedby={field?.help ? `${id}-help` : undefined}
            value={condition.field}
            onValueChange={(v) => {
              const next = shared.fields.find((f) => f.field === v);
              if (next) onChange(newCondition(next));
            }}
            options={[...(field ? [] : [{ value: condition.field, label: "Something Sonara doesn’t know any more" }]), ...shared.fields.map((f) => ({ value: f.field, label: f.label }))]}
            className="sm:w-48"
          />
        </div>
        {field && field.ops.length > 1 ? (
          <div className="grid gap-1">
            <label htmlFor={`${id}-op`} className="sr-only">
              How it compares
            </label>
            <SelectField id={`${id}-op`} aria-invalid={undefined} aria-describedby={undefined} value={condition.op} onValueChange={(op) => onChange(withOp(condition, op as RuleOp, field))} options={field.ops.map((op) => ({ value: op, label: OP_WORDS[op] }))} className="w-auto min-w-28" />
          </div>
        ) : field ? (
          <span className="self-center text-sm text-muted-foreground">{OP_WORDS[condition.op]}</span>
        ) : null}
        <div className="min-w-0 flex-[2_1_14rem]">{field && <ValueEditor condition={condition} field={field} onChange={onChange} labelledBy={`${id}-field`} {...shared} />}</div>
        <Button type="button" variant="ghost" size="icon-sm" onClick={onRemove} aria-label={`Take out: ${field?.label ?? "this condition"}`}>
          <X aria-hidden />
        </Button>
      </div>
      {field?.help && (
        <p id={`${id}-help`} className="text-xs text-muted-foreground">
          {field.help}
        </p>
      )}
      {problem && (
        <p className="text-xs text-destructive" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}

function Chips({ values, label, nameOf, onRemove }: { values: string[]; label: string; nameOf: (v: string) => string; onRemove: (v: string) => void }) {
  if (!values.length) return null;
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label={`${label}: chosen`}>
      {values.map((v) => (
        <li key={v} className="inline-flex items-center gap-1 rounded-full border bg-muted/50 py-0.5 pr-0.5 pl-2.5 text-sm">
          {nameOf(v)}
          <Button type="button" size="icon-sm" variant="ghost" className="size-6 rounded-full" onClick={() => onRemove(v)} aria-label={`Take out ${nameOf(v)}`}>
            <X aria-hidden />
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** Flow's pickers know these kinds of things; eras are the person's own from Time Machine. */
const PICKED: ReadonlySet<string> = new Set(["track", "artist", "album", "genre", "mood", "playlist", "collection", "blend", "device"]);

function ValueEditor({ condition, field, onChange, lists, names, onName, labelledBy }: Shared & { condition: RuleCondition; field: RuleField; onChange: (c: RuleCondition) => void; labelledBy: string }) {
  const id = useId();
  const value = condition.value;
  const set = (v: RuleCondition["value"]) => onChange({ ...condition, value: v });
  switch (field.kind) {
    case "things": {
      const chosen = Array.isArray(value) ? (value as string[]) : [];
      const nameOf = (v: string) => names[v] ?? "Something that is gone";
      const add = (v: string | null) => v && !chosen.includes(v) && set([...chosen, v]);
      return (
        <div className="grid gap-1.5">
          <Chips values={chosen} label={field.label} nameOf={nameOf} onRemove={(v) => set(chosen.filter((x) => x !== v))} />
          {field.of === "era" ? (
            <EraPicker value={chosen} onAdd={(eraId, title) => (onName(eraId, title), add(eraId))} label={field.label} />
          ) : field.of && PICKED.has(field.of) ? (
            <EntityPicker type={field.of as FlowFieldType} value={null} onChange={add} label={chosen.length ? `Add another: ${field.label.toLowerCase()}` : field.label} lists={lists} labels={names} onLabel={onName} />
          ) : (
            <p className="text-xs text-muted-foreground">These can be chosen in a newer version of Sonara.</p>
          )}
        </div>
      );
    }
    case "choices": {
      const chosen = Array.isArray(value) ? (value as string[]) : [];
      const options = (field.choices ?? []).filter((c) => !chosen.includes(c.value));
      const nameOf = (v: string) => field.choices?.find((c) => c.value === v)?.label ?? v;
      return (
        <div className="grid gap-1.5">
          <Chips values={chosen} label={field.label} nameOf={nameOf} onRemove={(v) => set(chosen.filter((x) => x !== v))} />
          {options.length > 0 && (
            <Select value="" onValueChange={(v) => set([...chosen, v])}>
              <SelectTrigger aria-labelledby={labelledBy} aria-label={chosen.length ? `Add another: ${field.label.toLowerCase()}` : field.label} className="w-full">
                <SelectValue placeholder={chosen.length ? "Add another…" : "Choose…"} />
              </SelectTrigger>
              <SelectContent>
                {options.map((c) => (
                  <SelectItem key={c.value} value={c.value}>
                    {c.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>
      );
    }
    case "number": {
      const step = (field.max ?? 100) <= 1 ? 0.05 : 1;
      const numbers = Array.isArray(value) ? (value as number[]) : [value as number];
      const input = (n: number, i: number, label: string) => (
        <Input
          type="number"
          aria-label={label}
          min={field.min ?? undefined}
          max={field.max ?? undefined}
          step={step}
          value={Number.isFinite(n) ? n : ""}
          onChange={(e) => {
            const next = e.target.value === "" ? Number.NaN : Number(e.target.value);
            set(condition.op === "between" ? (numbers.map((x, j) => (j === i ? next : x)) as [number, number]) : next);
          }}
          className="w-24"
        />
      );
      return (
        <div className="flex flex-wrap items-center gap-2">
          {input(numbers[0], 0, condition.op === "between" ? `${field.label}: from` : field.label)}
          {condition.op === "between" && (
            <>
              <span className="text-sm text-muted-foreground">and</span>
              {input(numbers[1], 1, `${field.label}: to`)}
            </>
          )}
          {field.unit && <span className="text-sm text-muted-foreground">{field.unit}</span>}
        </div>
      );
    }
    case "yes_no":
      return (
        <Select value={value === false ? "no" : "yes"} onValueChange={(v) => set(v === "yes")}>
          <SelectTrigger aria-label={field.label} className="w-28">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="yes">Yes</SelectItem>
            <SelectItem value="no">No</SelectItem>
          </SelectContent>
        </Select>
      );
    case "time": {
      const [from, to] = Array.isArray(value) ? (value as [string, string]) : ["22:00", "06:00"];
      return (
        <div className="flex flex-wrap items-center gap-2">
          <Input id={`${id}-from`} type="time" aria-label={`${field.label}: from`} value={from} onChange={(e) => set([e.target.value, to])} className="w-28" />
          <span className="text-sm text-muted-foreground">and</span>
          <Input id={`${id}-to`} type="time" aria-label={`${field.label}: to`} value={to} onChange={(e) => set([from, e.target.value])} className="w-28" />
        </div>
      );
    }
  }
}

function EraPicker({ value, onAdd, label }: { value: string[]; onAdd: (id: string, title: string) => void; label: string }) {
  const eras = useQuery({ queryKey: eraKeys.list(["accepted"]), queryFn: () => erasApi.list(["accepted"]), staleTime: 60_000, retry: false });
  const options = (eras.data?.items ?? []).filter((e) => !value.includes(e.id));
  if (eras.isError) return <p className="text-xs text-muted-foreground">Your eras couldn’t be loaded. Time Machine may be off for you.</p>;
  if (eras.isSuccess && !eras.data.items.length) return <p className="text-xs text-muted-foreground">You have no eras in Time Machine yet.</p>;
  return (
    <Select
      value=""
      onValueChange={(v) => {
        const era = eras.data?.items.find((e) => e.id === v);
        if (era) onAdd(era.id, era.title);
      }}
      disabled={!options.length}
    >
      <SelectTrigger aria-label={label} className="w-full">
        <SelectValue placeholder={eras.isPending ? "Loading your eras…" : value.length ? "Add another era…" : "Choose an era…"} />
      </SelectTrigger>
      <SelectContent>
        {options.map((e) => (
          <SelectItem key={e.id} value={e.id}>
            {e.title}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
