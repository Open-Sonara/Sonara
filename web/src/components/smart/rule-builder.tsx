"use client";

import { ArrowDown, ArrowUp, History, ListPlus, Plus, Trash2 } from "lucide-react";
import type { Dispatch } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import type { SmartField, SmartFieldCatalog } from "@/lib/api/types";
import { opLabel } from "@/lib/smart/format";
import { canAddCondition, canAddGroup, changeField, changeOp, opNeedsValue, type EditorCondition, type EditorGroup, type RuleAction, type RuleLimits } from "@/lib/smart/rules";
import { cn } from "@/lib/utils";
import { PeriodEditor } from "./period-editor";
import { ValueEditor } from "./value-editor";

interface BuilderContext {
  root: EditorGroup;
  dispatch: Dispatch<RuleAction>;
  catalog: SmartFieldCatalog;
  fields: Map<string, SmartField>;
  limits: RuleLimits;
  errors: Record<string, string>;
  labels: Record<string, string>;
  onLabel: (id: string, label: string) => void;
}

function MoveButtons({ ctx, id, index, count }: { ctx: BuilderContext; id: string; index: number; count: number }) {
  return (
    <>
      <Button type="button" size="icon-sm" variant="ghost" disabled={index === 0} onClick={() => ctx.dispatch({ type: "move", id, delta: -1 })} aria-label="Move up">
        <ArrowUp aria-hidden />
      </Button>
      <Button type="button" size="icon-sm" variant="ghost" disabled={index === count - 1} onClick={() => ctx.dispatch({ type: "move", id, delta: 1 })} aria-label="Move down">
        <ArrowDown aria-hidden />
      </Button>
    </>
  );
}

function ConditionRow({ ctx, condition, index, count }: { ctx: BuilderContext; condition: EditorCondition; index: number; count: number }) {
  const field = ctx.fields.get(condition.field);
  const error = ctx.errors[condition.id];
  const fieldOptions = ctx.catalog.fields.map((f) => ({ value: f.name, label: f.personal ? `${f.label} (your listening)` : f.label }));
  return (
    <li className={cn("grid min-w-0 gap-2 rounded-xl border bg-card p-2.5", error && "border-destructive/50")} data-testid="rule-condition">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <SelectField
          aria-label="Field"
          className="w-full sm:w-52"
          value={condition.field}
          onValueChange={(name) => {
            const next = ctx.fields.get(name);
            if (next) ctx.dispatch({ type: "update", id: condition.id, patch: changeField(condition, next) });
          }}
          options={fieldOptions}
        />
        {field && (
          <SelectField
            aria-label="Operator"
            className="w-full sm:w-48"
            value={condition.op}
            onValueChange={(op) => ctx.dispatch({ type: "update", id: condition.id, patch: changeOp(condition, field, op) })}
            options={field.ops.map((op) => ({ value: op, label: opLabel(op, field) }))}
          />
        )}
        {field && opNeedsValue(condition.op) && (
          <div className="flex min-w-0 flex-1 basis-56">
            <ValueEditor
              field={field}
              condition={condition}
              catalog={ctx.catalog}
              onChange={(patch) => ctx.dispatch({ type: "update", id: condition.id, patch })}
              labels={ctx.labels}
              onLabel={ctx.onLabel}
              invalid={Boolean(error)}
            />
          </div>
        )}
        {field?.period && (
          <PeriodEditor
            needed={field.period === "needed"}
            period={condition.period}
            presets={ctx.catalog.periods ?? []}
            onChange={(period) => ctx.dispatch({ type: "update", id: condition.id, patch: { period } })}
            invalid={Boolean(error)}
          />
        )}
        <div className="ml-auto flex shrink-0 items-center">
          <MoveButtons ctx={ctx} id={condition.id} index={index} count={count} />
          <Button type="button" size="icon-sm" variant="ghost" onClick={() => ctx.dispatch({ type: "remove", id: condition.id })} aria-label="Remove condition">
            <Trash2 aria-hidden />
          </Button>
        </div>
      </div>
      {field?.personal && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <History className="size-3.5" aria-hidden /> Uses your listening history
        </p>
      )}
      {error && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
    </li>
  );
}

function GroupView({ ctx, group, depth, index, count }: { ctx: BuilderContext; group: EditorGroup; depth: number; index: number; count: number }) {
  const isRoot = depth === 1;
  const error = ctx.errors[group.id];
  const addCondition = canAddCondition(ctx.root, ctx.limits);
  const addGroup = canAddGroup(ctx.root, group.id, ctx.limits);
  const firstField = ctx.catalog.fields[0];
  return (
    <div
      className={cn("grid min-w-0 gap-2", !isRoot && "rounded-xl border border-dashed bg-background/40 p-2.5", error && "border-destructive/50")}
      data-testid={isRoot ? "rule-root" : "rule-group"}
      role="group"
      aria-label={isRoot ? "Rules" : `Group ${index + 1}`}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
        <span>Match</span>
        <SelectField
          aria-label="Match"
          className="w-24"
          value={group.match}
          onValueChange={(match) => ctx.dispatch({ type: "set_match", groupId: group.id, match })}
          options={[
            { value: "all", label: "all" },
            { value: "any", label: "any" },
          ]}
        />
        <span>of the following</span>
        {!isRoot && (
          <div className="ml-auto flex items-center">
            <MoveButtons ctx={ctx} id={group.id} index={index} count={count} />
            <Button type="button" size="icon-sm" variant="ghost" onClick={() => ctx.dispatch({ type: "remove", id: group.id })} aria-label="Remove group">
              <Trash2 aria-hidden />
            </Button>
          </div>
        )}
      </div>
      {group.rules.length === 0 ? (
        <p className="rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground">{isRoot ? "No conditions: every track matches." : "An empty group matches nothing extra."}</p>
      ) : (
        <ul className="grid min-w-0 gap-2">
          {group.rules.map((node, i) =>
            node.type === "group" ? (
              <li key={node.id} className="min-w-0">
                <GroupView ctx={ctx} group={node} depth={depth + 1} index={i} count={group.rules.length} />
              </li>
            ) : (
              <ConditionRow key={node.id} ctx={ctx} condition={node} index={i} count={group.rules.length} />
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
        <Button type="button" size="sm" variant="outline" disabled={!addCondition} onClick={() => ctx.dispatch({ type: "add_condition", groupId: group.id, field: firstField })}>
          <Plus aria-hidden /> Add condition
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={!addGroup}
          title={!addGroup ? (addCondition ? `Groups nest up to ${ctx.limits.maxDepth} levels` : undefined) : undefined}
          onClick={() => ctx.dispatch({ type: "add_group", groupId: group.id, field: firstField })}
        >
          <ListPlus aria-hidden /> Add group
        </Button>
      </div>
    </div>
  );
}

/** Nested "match all/any" groups of conditions, built from the server's field catalog. */
export function RuleBuilder(props: Omit<BuilderContext, "fields" | "limits">) {
  const fields = new Map(props.catalog.fields.map((f) => [f.name, f]));
  const limits = { maxDepth: props.catalog.max_depth, maxConditions: props.catalog.max_conditions };
  const ctx: BuilderContext = { ...props, fields, limits };
  return <GroupView ctx={ctx} group={props.root} depth={1} index={0} count={1} />;
}
