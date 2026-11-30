"use client";

import { ArrowDown, ArrowUp, Ban, ListPlus, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { DurationInput } from "@/components/flow/editor/basic-inputs";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import {
  type ConditionPath,
  type Leaf,
  addChild,
  canAddGroup,
  canAddLeaf,
  changeLeafField,
  changeLeafOp,
  groupChildren,
  groupMode,
  isLeaf,
  isListOp,
  isNot,
  isPeriodOp,
  moveChild,
  newLeaf,
  normalizeConditions,
  opLabel,
  opNeedsValue,
  removeAt,
  setGroupMode,
  toggleNot,
  updateAt,
} from "@/lib/storage/conditions";
import type { ConditionNode, RuleField } from "@/lib/storage/types";
import { cn } from "@/lib/utils";

interface Ctx {
  root: ConditionNode;
  set: (tree: ConditionNode) => void;
  fields: RuleField[];
  byId: Map<string, RuleField>;
  problems: Record<string, string>;
  /** Wording for an empty root ("every track matches"). */
  emptyText: string;
}

/**
 * The condition tree builder (contract §10): "all"/"any" groups, "not", and conditions over the storage field
 * catalogue with value inputs that fit each field (sizes with units, periods, choices).
 */
export function ConditionEditor({
  value,
  onChange,
  fields,
  problems = {},
  label = "Conditions",
  emptyText = "No conditions: everything of this type matches.",
}: {
  value: ConditionNode | null | undefined;
  onChange: (tree: ConditionNode) => void;
  fields: RuleField[];
  /** Problems by node path (from validateConditions), shown under their rows. */
  problems?: Record<string, string>;
  label?: string;
  emptyText?: string;
}) {
  const root = normalizeConditions(value);
  const ctx: Ctx = { root, set: onChange, fields, byId: new Map(fields.map((f) => [f.id, f])), problems, emptyText };
  return (
    <div role="group" aria-label={label} className="min-w-0" data-testid="condition-editor">
      <GroupView ctx={ctx} node={root} path={[]} />
    </div>
  );
}

function parentOf(root: ConditionNode, path: ConditionPath): ConditionNode {
  let node = root;
  for (const i of path.slice(0, -1)) node = isNot(node) ? node.not : (groupChildren(node)[i] ?? node);
  return node;
}

function RowButtons({ ctx, path, count }: { ctx: Ctx; path: ConditionPath; count: number }) {
  if (path.length === 0) return null;
  const i = path[path.length - 1];
  return (
    <div className="ml-auto flex shrink-0 items-center">
      <Button type="button" size="icon-sm" variant="ghost" disabled={i === 0} onClick={() => ctx.set(moveChild(ctx.root, path, -1))} aria-label="Move up">
        <ArrowUp aria-hidden />
      </Button>
      <Button type="button" size="icon-sm" variant="ghost" disabled={i >= count - 1} onClick={() => ctx.set(moveChild(ctx.root, path, 1))} aria-label="Move down">
        <ArrowDown aria-hidden />
      </Button>
      <Button type="button" size="icon-sm" variant="ghost" onClick={() => ctx.set(toggleNot(ctx.root, path))} aria-label="Turn into its opposite (not)" title="Turn into its opposite (not)">
        <Ban aria-hidden />
      </Button>
      <Button type="button" size="icon-sm" variant="ghost" onClick={() => ctx.set(removeAt(ctx.root, path))} aria-label="Remove">
        <Trash2 aria-hidden />
      </Button>
    </div>
  );
}

function GroupView({ ctx, node, path }: { ctx: Ctx; node: ConditionNode; path: ConditionPath }) {
  const mode = groupMode(node) ?? "all";
  const children = groupChildren(node);
  const isRoot = path.length === 0;
  const first = ctx.fields[0];
  const problem = ctx.problems[path.join(".")];
  return (
    <div className={cn("grid min-w-0 gap-2", !isRoot && "rounded-lg border border-dashed bg-background/40 p-2")} role={isRoot ? undefined : "group"} aria-label={isRoot ? undefined : `Group: ${mode} of`}>
      <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-sm">
        <span>{isRoot ? "Matches when" : "Where"}</span>
        <SelectField
          aria-label={isRoot ? "Match all or any" : "Group matches all or any"}
          className="h-8 w-20"
          value={mode}
          onValueChange={(m) => ctx.set(setGroupMode(ctx.root, path, m))}
          options={[
            { value: "all", label: "all" },
            { value: "any", label: "any" },
          ]}
        />
        <span>of these are true</span>
        {!isRoot && !isNot(parentOf(ctx.root, path)) && <RowButtons ctx={ctx} path={path} count={groupChildren(parentOf(ctx.root, path)).length} />}
      </div>
      {children.length === 0 ? (
        <p className="rounded-md border border-dashed px-2.5 py-1.5 text-xs text-muted-foreground">{isRoot ? ctx.emptyText : "An empty group is left out when you save."}</p>
      ) : (
        <ul className="grid min-w-0 gap-1.5">
          {children.map((child, i) => (
            <li key={i} className="min-w-0">
              <ChildView ctx={ctx} node={child} path={[...path, i]} count={children.length} />
            </li>
          ))}
        </ul>
      )}
      {problem && isRoot && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {problem}
        </p>
      )}
      <div className="flex flex-wrap gap-1.5">
        <Button type="button" size="sm" variant="outline" disabled={!first || !canAddLeaf(ctx.root)} onClick={() => ctx.set(addChild(ctx.root, path, newLeaf(first)))}>
          <Plus aria-hidden /> Add condition
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={!first || !canAddGroup(ctx.root, path)}
          onClick={() => ctx.set(addChild(ctx.root, path, mode === "all" ? { any: [newLeaf(first)] } : { all: [newLeaf(first)] }))}
        >
          <ListPlus aria-hidden /> Add group
        </Button>
      </div>
    </div>
  );
}

function ChildView({ ctx, node, path, count }: { ctx: Ctx; node: ConditionNode; path: ConditionPath; count: number }) {
  if (isNot(node)) {
    return (
      <div className="grid min-w-0 gap-1.5 rounded-lg border border-warning/40 bg-warning/5 p-2" role="group" aria-label="Not">
        <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold tracking-wide uppercase">
          Not
          <Button type="button" size="xs" variant="ghost" className="ml-auto tracking-normal normal-case" onClick={() => ctx.set(toggleNot(ctx.root, path))}>
            Remove “not”
          </Button>
        </div>
        <ChildView ctx={ctx} node={node.not} path={[...path, 0]} count={1} />
      </div>
    );
  }
  if (isLeaf(node)) return <LeafRow ctx={ctx} leaf={node} path={path} count={count} />;
  return <GroupView ctx={ctx} node={node} path={path} />;
}

function LeafRow({ ctx, leaf, path, count }: { ctx: Ctx; leaf: Leaf; path: ConditionPath; count: number }) {
  const field = ctx.byId.get(leaf.field);
  const update = (next: Leaf) => ctx.set(updateAt(ctx.root, path, () => next));
  const problem = ctx.problems[path.join(".")];
  const inNot = isNot(parentOf(ctx.root, path));
  const fieldOptions = ctx.fields.map((f) => ({ value: f.id, label: f.label }));
  if (leaf.field && !field) fieldOptions.push({ value: leaf.field, label: `${leaf.field} (not offered any more)` });
  return (
    <div className={cn("grid min-w-0 gap-1.5 rounded-lg border bg-card p-2", problem && "border-destructive/50")} data-testid="storage-condition">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <SelectField
          aria-label="Field"
          className="w-full min-w-0 basis-40 sm:w-48"
          value={leaf.field}
          placeholder="Choose a field"
          onValueChange={(id) => {
            const next = ctx.byId.get(id);
            if (next) update(changeLeafField(leaf, next));
          }}
          options={fieldOptions}
        />
        {field && (
          <SelectField
            aria-label="Comparison"
            className="w-full min-w-0 basis-36 sm:w-48"
            value={leaf.op}
            onValueChange={(op) => update(changeLeafOp(leaf, op, field))}
            options={field.ops.map((op) => ({ value: op, label: opLabel(op) }))}
          />
        )}
        {!inNot && <RowButtons ctx={ctx} path={path} count={count} />}
      </div>
      {field && opNeedsValue(leaf.op) && <ValueInput field={field} leaf={leaf} onValue={(value) => update({ ...leaf, value })} invalid={Boolean(problem)} />}
      {problem && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {problem}
        </p>
      )}
    </div>
  );
}

function ValueInput({ field, leaf, onValue, invalid }: { field: RuleField; leaf: Leaf; onValue: (v: unknown) => void; invalid: boolean }) {
  if (isListOp(leaf.op)) return <ListValue field={field} value={leaf.value} onValue={onValue} />;
  const one = (value: unknown, set: (v: unknown) => void, label: string) => {
    if (isPeriodOp(leaf.op)) return <DurationInput value={value} onChange={set} label={label} min={1} />;
    switch (field.type) {
      case "enum":
        return <SelectField aria-label={label} value={typeof value === "string" ? value : ""} onValueChange={set} options={field.options ?? []} placeholder="Choose" />;
      case "boolean":
        return (
          <SelectField
            aria-label={label}
            value={value === false ? "false" : "true"}
            onValueChange={(v) => set(v === "true")}
            options={[
              { value: "true", label: "yes" },
              { value: "false", label: "no" },
            ]}
          />
        );
      case "bytes":
        return <BytesInput value={value} onChange={set} label={label} invalid={invalid} />;
      case "number":
        return (
          <Input
            type="number"
            inputMode="decimal"
            min={0}
            aria-label={label}
            aria-invalid={invalid || undefined}
            value={typeof value === "number" ? String(value) : ""}
            onChange={(e) => set(e.target.value === "" ? null : Number(e.target.value))}
            className="tabular-nums"
          />
        );
      case "date":
        return <Input type="date" aria-label={label} aria-invalid={invalid || undefined} value={typeof value === "string" ? value : ""} onChange={(e) => set(e.target.value)} />;
      default:
        return <Input aria-label={label} aria-invalid={invalid || undefined} value={typeof value === "string" ? value : ""} onChange={(e) => set(e.target.value)} maxLength={200} />;
    }
  };
  if (leaf.op === "between") {
    const pair = Array.isArray(leaf.value) ? (leaf.value as unknown[]) : [null, null];
    return (
      <div className="grid grid-cols-1 items-center gap-1.5 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">
        {one(pair[0], (v) => onValue([v, pair[1]]), "From")}
        <span className="text-xs text-muted-foreground">and</span>
        {one(pair[1], (v) => onValue([pair[0], v]), "To")}
      </div>
    );
  }
  return one(leaf.value, onValue, "Value");
}

/** "is one of": toggles for a field's choices, or comma-separated text. */
function ListValue({ field, value, onValue }: { field: RuleField; value: unknown; onValue: (v: unknown) => void }) {
  const list = Array.isArray(value) ? (value as unknown[]).map(String) : [];
  const [text, setText] = useState(list.join(", "));
  if (field.type === "enum" && field.options?.length) {
    return (
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Values">
        {field.options.map((o) => {
          const on = list.includes(o.value);
          return (
            <Button key={o.value} type="button" size="xs" variant={on ? "secondary" : "outline"} aria-pressed={on} onClick={() => onValue(on ? list.filter((v) => v !== o.value) : [...list, o.value])}>
              {o.label}
            </Button>
          );
        })}
      </div>
    );
  }
  return (
    <Input
      aria-label="Values, separated by commas"
      placeholder="Separate values with commas"
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        onValue(
          e.target.value
            .split(",")
            .map((v) => v.trim())
            .filter(Boolean),
        );
      }}
    />
  );
}

const BYTE_UNITS = [
  { value: String(1024 ** 2), label: "MB" },
  { value: String(1024 ** 3), label: "GB" },
  { value: String(1024 ** 4), label: "TB" },
];

/** A size in bytes, typed as an amount and a unit (binary multiples, as sizes are shown elsewhere). */
export function BytesInput({ value, onChange, label, invalid }: { value: unknown; onChange: (bytes: number | null) => void; label: string; invalid?: boolean }) {
  const bytes = typeof value === "number" && Number.isFinite(value) ? value : null;
  const [unit, setUnit] = useState(() => {
    if (bytes === null || bytes <= 0) return BYTE_UNITS[0].value;
    return [...BYTE_UNITS].reverse().find((u) => bytes >= Number(u.value))?.value ?? BYTE_UNITS[0].value;
  });
  const amount = bytes === null ? "" : String(Math.round((bytes / Number(unit)) * 100) / 100);
  return (
    <div className="flex min-w-0 gap-1.5">
      <Input
        type="number"
        inputMode="decimal"
        min={0}
        step="any"
        value={amount}
        onChange={(e) => onChange(e.target.value === "" ? null : Math.round(Number(e.target.value) * Number(unit)))}
        aria-label={`${label}: amount`}
        aria-invalid={invalid || undefined}
        className="min-w-0 flex-1 tabular-nums"
      />
      <SelectField
        aria-label={`${label}: unit`}
        className="w-20 shrink-0"
        value={unit}
        onValueChange={(u) => {
          setUnit(u);
          if (bytes !== null) onChange(Math.round((bytes / Number(unit)) * Number(u)));
        }}
        options={BYTE_UNITS}
      />
    </div>
  );
}
