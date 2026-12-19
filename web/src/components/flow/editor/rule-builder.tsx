"use client";

import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { countComparisons } from "@/lib/flow/editor/condition";
import { conditionPickerTypes, fieldValue, isFieldVisible, missingRequired } from "@/lib/flow/editor/fields";
import { type CatalogIndex, createIdFactory, indexCatalog, unavailableReason } from "@/lib/flow/editor/graph";
import { type RuleModel, type RuleStep, isRuleStepType, ruleToGraph, stepFromType } from "@/lib/flow/editor/rule";
import { availableVariables } from "@/lib/flow/editor/variables";
import { type NumberSource, reportVariables, sourcesIn, withReportVariables } from "@/lib/insights/w4/flow";
import { useNumberParts } from "@/lib/insights/w4/use-flow";
import type { FlowCatalog, FlowNodeType, FlowScope } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { categoryStyle } from "./category";
import { ConditionBuilder } from "./condition-builder";
import { useEntityLists } from "./entity-picker";
import { FieldInput, type FieldEnv } from "./field-input";

/** Fresh step ids for the rule's steps (so each step's expressions can see the ones before it). */
function stepIds(rule: RuleModel): Set<string> {
  return new Set([rule.trigger?.id, rule.conditionId, ...rule.actions.map((a) => a.id)].filter((x): x is string => Boolean(x)));
}

export function ruleProblems(rule: RuleModel, index: CatalogIndex): string[] {
  const out: string[] = [];
  if (!rule.trigger) out.push("Choose what starts the workflow.");
  if (rule.actions.length === 0) out.push("Add at least one action.");
  const steps = [rule.trigger, ...rule.actions].filter((s): s is RuleStep => Boolean(s));
  for (const s of steps) {
    const nt = index.get(s.type);
    if (nt && missingRequired(nt, s.config).length > 0) out.push(`“${nt.label}” has required settings left empty.`);
  }
  return out;
}

function typeOptions(nodes: FlowNodeType[], scope: FlowScope): SelectOption[] {
  return nodes
    .filter((nt) => unavailableReason(nt, scope) === null)
    .map((nt) => ({ value: nt.type, label: nt.label, group: nt.module ? `${nt.group} (${nt.module.name})` : nt.group }))
    .sort((a, b) => (a.group ?? "").localeCompare(b.group ?? "") || a.label.localeCompare(b.label));
}

/**
 * The rule builder: When (one trigger and its settings) → Only if (an optional condition tree) → Then (actions in
 * order). It edits a RuleModel; `ruleToGraph` turns it into a normal workflow graph.
 */
export function RuleBuilderForm({
  catalog,
  rule,
  onChange,
  scope,
  workflowId,
  showErrors = false,
}: {
  catalog: FlowCatalog;
  rule: RuleModel;
  onChange: (rule: RuleModel) => void;
  scope: FlowScope;
  workflowId?: string;
  /** Marks empty required settings (after a save attempt). */
  showErrors?: boolean;
}) {
  const index = useMemo(() => indexCatalog(catalog), [catalog]);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const triggers = useMemo(() => typeOptions(catalog.nodes.filter((nt) => nt.category === "trigger"), scope), [catalog.nodes, scope]);
  const actions = useMemo(() => typeOptions(catalog.nodes.filter((nt) => isRuleStepType(nt, nt.type)), scope), [catalog.nodes, scope]);

  // Ids for steps that don't have one yet, so the graph (and each step's available variables) can be built.
  const withIds = useMemo(() => {
    const newId = createIdFactory(stepIds(rule));
    const fill = (s: RuleStep): RuleStep => (s.id ? s : { ...s, id: newId("n") });
    return { ...rule, trigger: rule.trigger ? fill(rule.trigger) : null, conditionId: rule.conditionId ?? newId("n"), actions: rule.actions.map(fill) };
  }, [rule]);
  const graph = useMemo(() => ruleToGraph(withIds, index, createIdFactory(stepIds(withIds))), [withIds, index]);
  const need = useMemo(() => {
    // The "Only if" conditions can pick items too (fields whose values name playlists, library folders…).
    const types = new Set<string>(conditionPickerTypes(catalog));
    for (const s of [withIds.trigger, ...withIds.actions]) for (const f of (s && index.get(s.type)?.fields) ?? []) types.add(f.type);
    return types;
  }, [catalog, withIds, index]);
  const lists = useEntityLists(need, catalog, workflowId);

  const sourceKey = JSON.stringify(sourcesIn(graph));
  const sources = useMemo(() => JSON.parse(sourceKey) as NumberSource[], [sourceKey]);
  const numbers = useNumberParts(sources).parts;
  const variablesFor = (nodeId: string | null) => withReportVariables(availableVariables(graph, index, nodeId, catalog), reportVariables(graph, index, nodeId, numbers));

  const envFor = (step: RuleStep): FieldEnv => ({
    catalog,
    variables: variablesFor(step.id ?? null),
    graphVariables: graph.variables,
    lists,
    labels,
    onLabel: (id, name) => setLabels((l) => ({ ...l, [id]: name })),
    config: step.config,
    readOnly: false,
    step: { type: step.type, graph },
  });

  const setStep = (which: "trigger" | number, step: RuleStep) => {
    if (which === "trigger") onChange({ ...withIds, trigger: step });
    else onChange({ ...withIds, actions: withIds.actions.map((a, i) => (i === which ? step : a)) });
  };

  const conditionOn = rule.condition !== null;
  const conditionVariables = variablesFor(withIds.conditionId ?? null);

  return (
    <div className="grid gap-5">
      <section className="grid gap-3 rounded-2xl border bg-card p-4" aria-labelledby="rule-when">
        <h3 id="rule-when" className="text-sm font-semibold">
          When
        </h3>
        <SingleSelect
          value={withIds.trigger?.type ?? null}
          onChange={(type) => {
            const nt = index.get(type);
            if (nt) onChange({ ...withIds, trigger: { ...stepFromType(nt), id: withIds.trigger?.id } });
          }}
          options={triggers}
          placeholder="Choose what starts the workflow"
          label="Trigger"
          nameWithValue
          emptyText="No triggers are available."
        />
        {withIds.trigger && <StepFields step={withIds.trigger} index={index} env={envFor(withIds.trigger)} onChange={(s) => setStep("trigger", s)} showErrors={showErrors} />}
      </section>

      <section className="grid gap-3 rounded-2xl border bg-card p-4" aria-labelledby="rule-if">
        <div className="flex items-center justify-between gap-3">
          <h3 id="rule-if" className="text-sm font-semibold">
            Only if <span className="font-normal text-muted-foreground">(optional)</span>
          </h3>
          <label className="flex items-center gap-2 text-sm">
            <Switch checked={conditionOn} onCheckedChange={(on) => onChange({ ...withIds, condition: on ? { all: [] } : null })} aria-label="Only continue when conditions match" />
            {conditionOn ? "Conditions on" : "Always"}
          </label>
        </div>
        {conditionOn ? (
          <ConditionBuilder
            value={withIds.condition}
            onChange={(condition) => onChange({ ...withIds, condition })}
            catalog={catalog}
            variables={conditionVariables}
            entities={{ lists, labels, onLabel: (id, name) => setLabels((l) => ({ ...l, [id]: name })) }}
          />
        ) : (
          <p className="text-sm text-muted-foreground">The actions run every time the trigger fires.</p>
        )}
        {conditionOn && withIds.condition && countComparisons(withIds.condition) === 0 && <p className="text-xs text-muted-foreground">With no conditions it always continues.</p>}
      </section>

      <section className="grid gap-3 rounded-2xl border bg-card p-4" aria-labelledby="rule-then">
        <h3 id="rule-then" className="text-sm font-semibold">
          Then
        </h3>
        {withIds.actions.length === 0 && <p className="text-sm text-muted-foreground">Add the actions to run, in order.</p>}
        <ol className="grid gap-3">
          {withIds.actions.map((step, i) => {
            const nt = index.get(step.type);
            const style = categoryStyle(step.type, nt);
            const Icon = style.icon;
            return (
              <li key={step.id ?? i} className="grid gap-3 rounded-xl border p-3">
                <div className="flex items-center gap-2">
                  <span className="grid size-6 shrink-0 place-items-center rounded-full bg-muted text-xs font-semibold tabular-nums">{i + 1}</span>
                  <span className={cn("grid size-6 shrink-0 place-items-center rounded-md", style.chip)} aria-hidden>
                    <Icon className="size-3.5" />
                  </span>
                  <p className="min-w-0 flex-1 truncate text-sm font-medium">{nt?.label ?? step.type}</p>
                  <Button type="button" size="icon-sm" variant="ghost" disabled={i === 0} onClick={() => onChange({ ...withIds, actions: move(withIds.actions, i, -1) })} aria-label={`Move action ${i + 1} up`}>
                    <ArrowUp aria-hidden />
                  </Button>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    disabled={i === withIds.actions.length - 1}
                    onClick={() => onChange({ ...withIds, actions: move(withIds.actions, i, 1) })}
                    aria-label={`Move action ${i + 1} down`}
                  >
                    <ArrowDown aria-hidden />
                  </Button>
                  <Button type="button" size="icon-sm" variant="ghost" onClick={() => onChange({ ...withIds, actions: withIds.actions.filter((_, j) => j !== i) })} aria-label={`Remove action ${i + 1}`}>
                    <Trash2 aria-hidden />
                  </Button>
                </div>
                {nt?.description && <p className="-mt-1 text-xs text-muted-foreground">{nt.description}</p>}
                <StepFields step={step} index={index} env={envFor(step)} onChange={(s) => setStep(i, s)} showErrors={showErrors} />
              </li>
            );
          })}
        </ol>
        <AddAction
          options={actions}
          onAdd={(type) => {
            const nt = index.get(type);
            if (nt) onChange({ ...withIds, actions: [...withIds.actions, stepFromType(nt)] });
          }}
        />
      </section>
    </div>
  );
}

function move<T>(list: T[], i: number, delta: number): T[] {
  const j = i + delta;
  if (j < 0 || j >= list.length) return list;
  const copy = [...list];
  [copy[i], copy[j]] = [copy[j], copy[i]];
  return copy;
}

function AddAction({ options, onAdd }: { options: SelectOption[]; onAdd: (type: string) => void }) {
  return (
    <div className="flex items-center gap-2">
      <Plus className="size-4 text-muted-foreground" aria-hidden />
      <SingleSelect value={null} onChange={(type) => onAdd(type)} options={options} placeholder="Add an action" label="Add an action" emptyText="No actions are available." className="sm:w-80" />
    </div>
  );
}

function StepFields({ step, index, env, onChange, showErrors }: { step: RuleStep; index: CatalogIndex; env: FieldEnv; onChange: (step: RuleStep) => void; showErrors: boolean }) {
  const nt = index.get(step.type);
  if (!nt) return <p className="text-sm text-destructive">“{step.type}” isn’t available on this server.</p>;
  const visible = nt.fields.filter((f) => isFieldVisible(f, step.config, nt.fields));
  if (visible.length === 0) return null;
  const missing = new Set(missingRequired(nt, step.config));
  return (
    <div className="grid gap-3">
      {visible.map((field) => (
        <FormField
          key={field.key}
          label={
            <>
              {field.label}
              {field.required && <span aria-hidden className="text-destructive"> *</span>}
              {field.required && <span className="sr-only"> (required)</span>}
            </>
          }
          hint={field.help}
          error={showErrors && missing.has(field.key) ? "Required." : null}
        >
          {(control) => (
            <FieldInput
              field={field}
              value={fieldValue(field, step.config)}
              onChange={(v) => {
                const config = { ...step.config };
                if (v === undefined) delete config[field.key];
                else config[field.key] = v;
                onChange({ ...step, config });
              }}
              env={{ ...env, config: step.config }}
              control={control}
            />
          )}
        </FormField>
      ))}
    </div>
  );
}
