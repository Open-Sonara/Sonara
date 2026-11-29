"use client";

import { ArrowDown, ArrowUp, Ban, Braces, ListPlus, ListRestart, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import {
  type ConditionPath,
  EXPR_PREFIX,
  OPERATOR_LABELS,
  addChild,
  changeField,
  changeOperator,
  groupChildren,
  groupMode,
  isComparison,
  isExpressionField,
  isNot,
  moveChild,
  newComparison,
  normalizeCondition,
  opNeedsValue,
  operatorsFor,
  removeAt,
  setGroupMode,
  toggleNot,
  updateAt,
} from "@/lib/flow/editor/condition";
import { conditionPicker, hasExpression, pickerFitsOperator } from "@/lib/flow/editor/fields";
import type { VariableSuggestion } from "@/lib/flow/editor/variables";
import type { FlowCatalog, FlowCatalogField, FlowComparison, FlowCondition, FlowOperator, FlowValueType } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { DurationInput, NumberField } from "./basic-inputs";
import { EntityPicker, type EntityLists } from "./entity-picker";
import { TemplateInput } from "./template-input";

const MAX_DEPTH = 4;
const EXPR_OPTION = "__expr__";

const BYTE_UNITS = [
  { value: "1", label: "bytes" },
  { value: "1000000", label: "MB" },
  { value: "1000000000", label: "GB" },
  { value: "1000000000000", label: "TB" },
];

interface Ctx {
  root: FlowCondition;
  set: (tree: FlowCondition) => void;
  catalog: FlowCatalog;
  fieldsById: Map<string, FlowCatalogField>;
  fieldOptions: SelectOption[];
  variables: VariableSuggestion[];
  readOnly: boolean;
  entities?: ConditionEntities;
}

/** What the value pickers need: the loaded lists and the names of things picked in this session. */
export interface ConditionEntities {
  lists: EntityLists;
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
}

/**
 * The condition tree editor (contract §5): nested "all"/"any" groups, "not", and comparisons whose field comes from
 * the catalogue (grouped) or is a free expression (`expr:`), with operators limited to the field's type and value
 * inputs that fit it.
 */
export function ConditionBuilder({
  value,
  onChange,
  catalog,
  variables,
  readOnly = false,
  label = "Conditions",
  entities,
}: {
  value: FlowCondition | null | undefined;
  onChange: (tree: FlowCondition) => void;
  catalog: FlowCatalog;
  variables: VariableSuggestion[];
  readOnly?: boolean;
  label?: string;
  /** With these, a field whose values name items (its catalogue `entity`) gets a picker for them. */
  entities?: ConditionEntities;
}) {
  const root = normalizeCondition(value);
  const fieldOptions: SelectOption[] = [
    ...catalog.fields.map((f) => ({ value: f.id, label: f.label, group: f.group, hint: f.type })),
    { value: EXPR_OPTION, label: "An expression…", group: "Advanced", hint: "any value" },
  ];
  const ctx: Ctx = { root, set: onChange, catalog, fieldsById: new Map(catalog.fields.map((f) => [f.id, f])), fieldOptions, variables, readOnly, entities };
  return (
    <div role="group" aria-label={label} className="min-w-0">
      <GroupView ctx={ctx} node={root} path={[]} depth={1} />
    </div>
  );
}

function RowButtons({ ctx, path, count }: { ctx: Ctx; path: ConditionPath; count: number }) {
  if (ctx.readOnly || path.length === 0) return null;
  const i = path[path.length - 1];
  return (
    <div className="ml-auto flex shrink-0 items-center">
      <Button type="button" size="icon-xs" variant="ghost" disabled={i === 0} onClick={() => ctx.set(moveChild(ctx.root, path, -1))} aria-label="Move up">
        <ArrowUp aria-hidden />
      </Button>
      <Button type="button" size="icon-xs" variant="ghost" disabled={i >= count - 1} onClick={() => ctx.set(moveChild(ctx.root, path, 1))} aria-label="Move down">
        <ArrowDown aria-hidden />
      </Button>
      <Button type="button" size="icon-xs" variant="ghost" onClick={() => ctx.set(toggleNot(ctx.root, path))} aria-label="Negate (NOT)" title="Negate (NOT)">
        <Ban aria-hidden />
      </Button>
      <Button type="button" size="icon-xs" variant="ghost" onClick={() => ctx.set(removeAt(ctx.root, path))} aria-label="Remove">
        <Trash2 aria-hidden />
      </Button>
    </div>
  );
}

function GroupView({ ctx, node, path, depth }: { ctx: Ctx; node: FlowCondition; path: ConditionPath; depth: number }) {
  const mode = groupMode(node) ?? "all";
  const children = groupChildren(node);
  const isRoot = path.length === 0;
  const firstField = ctx.catalog.fields[0];
  return (
    <div className={cn("grid min-w-0 gap-2", !isRoot && "rounded-lg border border-dashed bg-background/40 p-2")} role="group" aria-label={isRoot ? undefined : `Group: ${mode === "all" ? "all" : "any"} of`}>
      <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-sm">
        <span>{isRoot ? "Continue when" : "Where"}</span>
        <SelectField
          aria-label="Match"
          className="h-7 w-20"
          value={mode}
          disabled={ctx.readOnly}
          onValueChange={(m) => ctx.set(setGroupMode(ctx.root, path, m))}
          options={[
            { value: "all", label: "all" },
            { value: "any", label: "any" },
          ]}
        />
        <span>of these match</span>
        {!isRoot && <RowButtons ctx={ctx} path={path} count={groupChildren(parentOf(ctx.root, path)).length} />}
      </div>
      {children.length === 0 ? (
        <p className="rounded-md border border-dashed px-2.5 py-1.5 text-xs text-muted-foreground">{isRoot ? "No conditions yet: it always continues." : "An empty group always matches."}</p>
      ) : (
        <ul className="grid min-w-0 gap-1.5">
          {children.map((child, i) => (
            <li key={i} className="min-w-0">
              <ChildView ctx={ctx} node={child} path={[...path, i]} depth={depth} count={children.length} />
            </li>
          ))}
        </ul>
      )}
      {!ctx.readOnly && (
        <div className="flex flex-wrap gap-1.5">
          <Button type="button" size="sm" variant="outline" onClick={() => ctx.set(addChild(ctx.root, path, newComparison(firstField, ctx.catalog)))}>
            <Plus aria-hidden /> Add condition
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={depth >= MAX_DEPTH}
            title={depth >= MAX_DEPTH ? `Groups nest up to ${MAX_DEPTH} levels` : undefined}
            onClick={() => ctx.set(addChild(ctx.root, path, { [mode === "all" ? "any" : "all"]: [newComparison(firstField, ctx.catalog)] } as FlowCondition))}
          >
            <ListPlus aria-hidden /> Add group
          </Button>
        </div>
      )}
    </div>
  );
}

function parentOf(root: FlowCondition, path: ConditionPath): FlowCondition {
  let node = root;
  for (const i of path.slice(0, -1)) node = isNot(node) ? node.not : (groupChildren(node)[i] ?? node);
  return node;
}

function ChildView({ ctx, node, path, depth, count }: { ctx: Ctx; node: FlowCondition; path: ConditionPath; depth: number; count: number }) {
  if (isNot(node)) {
    return (
      <div className="grid min-w-0 gap-1.5 rounded-lg border border-destructive/30 bg-destructive/5 p-2" role="group" aria-label="Not">
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-destructive">
          Not
          {!ctx.readOnly && (
            <Button type="button" size="xs" variant="ghost" className="ml-auto normal-case tracking-normal" onClick={() => ctx.set(toggleNot(ctx.root, path))}>
              Remove “not”
            </Button>
          )}
        </div>
        <ChildView ctx={ctx} node={node.not} path={[...path, 0]} depth={depth} count={1} />
      </div>
    );
  }
  if (isComparison(node)) return <ComparisonRow ctx={ctx} cmp={node} path={path} count={count} />;
  return <GroupView ctx={ctx} node={node} path={path} depth={depth + 1} />;
}

function ComparisonRow({ ctx, cmp, path, count }: { ctx: Ctx; cmp: FlowComparison; path: ConditionPath; count: number }) {
  const expr = isExpressionField(cmp.field);
  const field = expr ? undefined : ctx.fieldsById.get(cmp.field);
  const ops = operatorsFor(field, ctx.catalog, cmp.field);
  const type: FlowValueType | undefined = field?.type;
  const update = (next: FlowComparison) => ctx.set(updateAt(ctx.root, path, () => next));
  const parentIsNot = isNot(parentOf(ctx.root, path));
  return (
    <div className="grid min-w-0 gap-1.5 rounded-lg border bg-card p-2" data-testid="flow-condition">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <div className="min-w-0 flex-1 basis-40">
          <SingleSelect
            value={expr ? EXPR_OPTION : cmp.field}
            onChange={(v) => {
              if (v === EXPR_OPTION) update({ field: EXPR_PREFIX, op: cmp.op, value: cmp.value ?? "" });
              else update(changeField(cmp, v, ctx.fieldsById.get(v), ctx.catalog));
            }}
            options={ctx.fieldOptions}
            selectedLabel={field?.label ?? (expr ? "An expression…" : cmp.field)}
            placeholder="Choose a field"
            label="Field"
            nameWithValue
          />
        </div>
        <SelectField
          aria-label="Comparison"
          className="w-full min-w-0 basis-36 sm:w-44"
          value={cmp.op}
          disabled={ctx.readOnly}
          onValueChange={(op) => update(changeOperator(cmp, op as FlowOperator, type))}
          options={ops.map((op) => ({ value: op, label: OPERATOR_LABELS[op] ?? op }))}
        />
        {!parentIsNot && <RowButtons ctx={ctx} path={path} count={count} />}
      </div>
      {expr && (
        <Input
          value={cmp.field.slice(EXPR_PREFIX.length)}
          onChange={(e) => update({ ...cmp, field: `${EXPR_PREFIX}${e.target.value}` })}
          placeholder="e.g. trigger.track.play_count + 1"
          aria-label="Expression"
          className="font-mono text-[0.8rem]"
          spellCheck={false}
          disabled={ctx.readOnly}
        />
      )}
      {opNeedsValue(cmp.op) && <ValueInput ctx={ctx} cmp={cmp} field={field} type={type} onValue={(value) => update({ ...cmp, value })} />}
      {cmp.op === "matches" && <p className="text-xs text-muted-foreground">A pattern, not case-sensitive: * matches any text, ? one character (for example “*remix*”).</p>}
    </div>
  );
}

/** A picked item (by id), or a value from the workflow instead. */
function PickedValue({ ctx, picker, value, onValue, label }: { ctx: Ctx; picker: NonNullable<ReturnType<typeof conditionPicker>>; value: unknown; onValue: (v: unknown) => void; label: string }) {
  const entities = ctx.entities as ConditionEntities;
  const asTemplate = typeof value === "string" && hasExpression(value);
  return (
    <div className="grid gap-1">
      {asTemplate ? (
        <TemplateInput value={String(value)} onChange={onValue} variables={ctx.variables} filters={ctx.catalog.filters} label={label} disabled={ctx.readOnly} />
      ) : (
        <EntityPicker
          type={picker}
          value={typeof value === "string" && value ? value : null}
          onChange={(v) => onValue(v ?? "")}
          label={label}
          lists={entities.lists}
          labels={entities.labels}
          onLabel={entities.onLabel}
        />
      )}
      {!ctx.readOnly && (
        <button
          type="button"
          className="inline-flex items-center gap-1 justify-self-start text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
          onClick={() => onValue(asTemplate ? "" : "{{ }}")}
        >
          {asTemplate ? <ListRestart className="size-3" aria-hidden /> : <Braces className="size-3" aria-hidden />}
          {asTemplate ? "Choose instead" : "Use a value from the workflow"}
        </button>
      )}
    </div>
  );
}

function ValueInput({ ctx, cmp, field, type, onValue }: { ctx: Ctx; cmp: FlowComparison; field: FlowCatalogField | undefined; type: FlowValueType | undefined; onValue: (v: unknown) => void }) {
  const picker = ctx.entities && pickerFitsOperator(cmp.op) ? conditionPicker(field) : null;
  const one = (value: unknown, set: (v: unknown) => void, label: string) => {
    if (picker) return <PickedValue ctx={ctx} picker={picker} value={value} onValue={set} label={label} />;
    if (cmp.op === "in_last" || cmp.op === "not_in_last" || type === "duration") return <DurationInput value={value} onChange={set} label={label} />;
    if (type === "enum" && field?.options?.length) {
      return <SelectField aria-label={label} value={typeof value === "string" ? value : ""} onValueChange={set} options={field.options} placeholder="Choose" disabled={ctx.readOnly} />;
    }
    if (type === "boolean") {
      return (
        <SelectField
          aria-label={label}
          value={value === false ? "false" : "true"}
          onValueChange={(v) => set(v === "true")}
          options={[
            { value: "true", label: "yes" },
            { value: "false", label: "no" },
          ]}
          disabled={ctx.readOnly}
        />
      );
    }
    if (type === "number") return <NumberField value={value} onChange={set} label={label} allowTemplate variables={ctx.variables} filters={ctx.catalog.filters} />;
    if (type === "bytes") return <BytesInput value={value} onChange={set} label={label} />;
    return (
      <TemplateInput
        value={typeof value === "string" ? value : value === null || value === undefined ? "" : String(value)}
        onChange={set}
        variables={ctx.variables}
        filters={ctx.catalog.filters}
        label={label}
        placeholder={type === "date" ? "YYYY-MM-DD, or a value from the workflow" : "A value, or {{ … }}"}
        disabled={ctx.readOnly}
      />
    );
  };
  if (cmp.op === "between") {
    const pair = Array.isArray(cmp.value) ? cmp.value : [cmp.value, null];
    return (
      <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-1.5">
        {one(pair[0], (v) => onValue([v, pair[1]]), "From")}
        <span className="text-xs text-muted-foreground">and</span>
        {one(pair[1], (v) => onValue([pair[0], v]), "To")}
      </div>
    );
  }
  return one(cmp.value, onValue, "Value");
}

function BytesInput({ value, onChange, label }: { value: unknown; onChange: (v: number | null) => void; label: string }) {
  const bytes = typeof value === "number" ? value : null;
  const [unit, setUnit] = useState(() => (bytes !== null && bytes > 0 ? ([...BYTE_UNITS].reverse().find((u) => bytes % Number(u.value) === 0)?.value ?? "1") : "1000000000"));
  return (
    <div className="flex min-w-0 gap-1.5">
      <Input
        type="number"
        inputMode="decimal"
        min={0}
        value={bytes === null ? "" : String(bytes / Number(unit))}
        onChange={(e) => onChange(e.target.value === "" ? null : Math.round(Number(e.target.value) * Number(unit)))}
        aria-label={`${label}: amount`}
        className="min-w-0 flex-1 tabular-nums"
      />
      <SelectField aria-label={`${label}: unit`} className="w-24 shrink-0" value={unit} onValueChange={(u) => {
          setUnit(u);
          if (bytes !== null) onChange(Math.round((bytes / Number(unit)) * Number(u)));
        }} options={BYTE_UNITS} />
    </div>
  );
}
