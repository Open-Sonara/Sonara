"use client";

import { Braces, KeyRound, ListRestart, Plus, Trash2 } from "lucide-react";
import { type ReactNode, useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { describeCron, isValidTimeZone, nextRuns, parseCron } from "@/lib/flow/editor/cron";
import { SECRET_SET, hasExpression } from "@/lib/flow/editor/fields";
import type { VariableSuggestion } from "@/lib/flow/editor/variables";
import type { FlowCatalog, FlowCondition, FlowField, FlowGraph, FlowVariable } from "@/lib/flow/types";
import { CARD_STEP, isPartField } from "@/lib/insights/w4/flow";
import { cn } from "@/lib/utils";
import { ConditionBuilder } from "./condition-builder";
import { ENTITY_FIELD_TYPES, EntityPicker, PeoplePicker, type EntityLists } from "./entity-picker";
import { DurationInput, NumberField } from "./basic-inputs";
import { CardDesignPicker, NumberPartPicker } from "./insights-fields";
import { TemplateInput } from "./template-input";
import { useNowMinute } from "./use-now";

export interface FieldEnv {
  catalog: FlowCatalog;
  variables: VariableSuggestion[];
  graphVariables: FlowVariable[];
  lists: EntityLists;
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  /** The node's whole config (the cron preview reads its sibling `timezone`). */
  config: Record<string, unknown>;
  readOnly: boolean;
  /** The kind of step and the whole workflow: some texts are chosen from what another step makes (parts of a report). */
  step?: { type: string; graph: FlowGraph };
}

export interface ControlProps {
  id: string;
  "aria-invalid": boolean | undefined;
  "aria-describedby": string | undefined;
}

/** A cron expression with a plain reading and the next run times (in the trigger's time zone when it has one). */
export function CronField({ value, onChange, timeZone, control }: { value: unknown; onChange: (value: string) => void; timeZone?: unknown; control: ControlProps }) {
  const text = typeof value === "string" ? value : "";
  const now = useNowMinute();
  const zone = typeof timeZone === "string" && isValidTimeZone(timeZone) ? timeZone : undefined;
  const browserZone = useMemo(() => Intl.DateTimeFormat().resolvedOptions().timeZone, []);
  const shownZone = zone ?? browserZone;
  const parsed = useMemo(() => parseCron(text), [text]);
  const runs = useMemo(() => (parsed.ok && now ? nextRuns(parsed.spec, new Date(now), 5, shownZone) : []), [parsed, now, shownZone]);
  const fmt = useMemo(() => new Intl.DateTimeFormat(undefined, { timeZone: shownZone, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }), [shownZone]);
  const previewId = useId();
  return (
    <div className="grid gap-1.5">
      <Input
        {...control}
        aria-describedby={[control["aria-describedby"], previewId].filter(Boolean).join(" ")}
        value={text}
        onChange={(e) => onChange(e.target.value)}
        placeholder="minute hour day month weekday, e.g. 0 8 * * 1"
        className="font-mono"
        spellCheck={false}
        aria-invalid={control["aria-invalid"] || (text.trim() !== "" && !parsed.ok) || undefined}
      />
      <div id={previewId} className="grid gap-1 rounded-lg bg-muted/50 px-2.5 py-2 text-xs" aria-live="polite">
        {text.trim() === "" ? (
          <p className="text-muted-foreground">Five fields: minute (0–59), hour (0–23), day of the month (1–31), month (1–12 or jan–dec), day of the week (0–6 or sun–sat). Use * for “every”, lists (1,15), ranges (1-5) and steps (*/15).</p>
        ) : !parsed.ok ? (
          <p className="text-destructive">{parsed.error}</p>
        ) : (
          <>
            <p className="font-medium">{describeCron(parsed.spec)}</p>
            {runs.length > 0 ? (
              <div>
                <p className="text-muted-foreground">
                  Next runs{zone ? ` (${zone})` : ` (your time zone, ${browserZone})`}:
                </p>
                <ul className="mt-0.5 grid gap-0.5 tabular-nums">
                  {runs.map((d) => (
                    <li key={d.getTime()}>{fmt.format(d)}</li>
                  ))}
                </ul>
              </div>
            ) : (
              now > 0 && <p className="text-warning">This never runs in the next five years.</p>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/** A write-only secret: shows whether one is stored and offers to replace it (the value is never shown). */
export function SecretInput({ value, onChange, control, label }: { value: unknown; onChange: (value: string | undefined) => void; control: ControlProps; label: string }) {
  const stored = value === SECRET_SET;
  const [replacing, setReplacing] = useState(false);
  if (stored && !replacing) {
    return (
      <div className="flex items-center gap-2">
        <span className="inline-flex items-center gap-1.5 rounded-md border bg-muted/50 px-2 py-1 text-sm">
          <KeyRound className="size-3.5 text-muted-foreground" aria-hidden /> Set
        </span>
        <Button type="button" size="sm" variant="outline" onClick={() => setReplacing(true)} aria-label={`Replace ${label}`}>
          Replace
        </Button>
      </div>
    );
  }
  const typed = typeof value === "string" && value !== SECRET_SET ? value : "";
  return (
    <div className="grid gap-1.5">
      {!stored && !typed && <span className="text-xs text-muted-foreground">Not set</span>}
      <div className="flex items-center gap-2">
        <Input {...control} type="password" autoComplete="new-password" value={typed} onChange={(e) => onChange(e.target.value)} className="min-w-0 flex-1" />
        {replacing && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => {
              setReplacing(false);
              onChange(SECRET_SET);
            }}
          >
            Keep the stored one
          </Button>
        )}
      </div>
      <span className="text-xs text-muted-foreground">Stored on the server and never shown again; left out of exports.</span>
    </div>
  );
}

function StringRows({
  value,
  onChange,
  expressions,
  env,
  label,
}: {
  value: unknown;
  onChange: (value: string[]) => void;
  expressions: boolean;
  env: FieldEnv;
  label: string;
}) {
  const rows = Array.isArray(value) ? value.map((v) => (typeof v === "string" ? v : JSON.stringify(v))) : [];
  const set = (i: number, v: string) => onChange(rows.map((r, j) => (j === i ? v : r)));
  return (
    <div className="grid gap-1.5">
      {rows.map((row, i) => (
        <div key={i} className="flex items-start gap-1.5">
          {expressions ? (
            <TemplateInput value={row} onChange={(v) => set(i, v)} variables={env.variables} filters={env.catalog.filters} label={`${label} ${i + 1}`} className="flex-1" disabled={env.readOnly} />
          ) : (
            <Input value={row} onChange={(e) => set(i, e.target.value)} aria-label={`${label} ${i + 1}`} className="min-w-0 flex-1" disabled={env.readOnly} />
          )}
          {!env.readOnly && (
            <Button type="button" size="icon-sm" variant="ghost" onClick={() => onChange(rows.filter((_, j) => j !== i))} aria-label={`Remove ${label} ${i + 1}`}>
              <Trash2 aria-hidden />
            </Button>
          )}
        </div>
      ))}
      {!env.readOnly && (
        <Button type="button" size="sm" variant="outline" className="justify-self-start" onClick={() => onChange([...rows, ""])}>
          <Plus aria-hidden /> Add
        </Button>
      )}
    </div>
  );
}

function KeyValueRows({ value, onChange, expressions, env, label }: { value: unknown; onChange: (value: Record<string, string>) => void; expressions: boolean; env: FieldEnv; label: string }) {
  const entries = value && typeof value === "object" && !Array.isArray(value) ? Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, typeof v === "string" ? v : JSON.stringify(v)] as [string, string]) : [];
  // Keys being typed may be empty or repeated for a moment; keep the rows locally and emit a clean mapping.
  const [rows, setRows] = useState<[string, string][]>(entries);
  const [last, setLast] = useState(value);
  if (value !== last) {
    setLast(value);
    const clean = rows.filter(([k]) => k.trim());
    if (JSON.stringify(Object.fromEntries(clean)) !== JSON.stringify(Object.fromEntries(entries))) setRows(entries);
  }
  const emit = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v])));
  };
  return (
    <div className="grid gap-1.5">
      {rows.map(([k, v], i) => (
        <div key={i} className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-start gap-1.5">
          <Input value={k} onChange={(e) => emit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} placeholder="name" aria-label={`${label}: name ${i + 1}`} className="font-mono" disabled={env.readOnly} />
          {expressions ? (
            <TemplateInput value={v} onChange={(nv) => emit(rows.map((r, j) => (j === i ? [r[0], nv] : r)))} variables={env.variables} filters={env.catalog.filters} label={`${label}: value ${i + 1}`} disabled={env.readOnly} />
          ) : (
            <Input value={v} onChange={(e) => emit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} aria-label={`${label}: value ${i + 1}`} disabled={env.readOnly} />
          )}
          {!env.readOnly && (
            <Button type="button" size="icon-sm" variant="ghost" onClick={() => emit(rows.filter((_, j) => j !== i))} aria-label={`Remove ${label} row ${i + 1}`}>
              <Trash2 aria-hidden />
            </Button>
          )}
        </div>
      ))}
      {!env.readOnly && (
        <Button type="button" size="sm" variant="outline" className="justify-self-start" onClick={() => emit([...rows, ["", ""]])}>
          <Plus aria-hidden /> Add a pair
        </Button>
      )}
    </div>
  );
}

// --- the field ---------------------------------------------------------------------------------------------------

/**
 * One configuration field, rendered by its type (contract §4: every type the catalogue may send). Fields that accept
 * expressions switch between their own control and a template input.
 */
export function FieldInput({ field, value, onChange, env, control }: { field: FlowField; value: unknown; onChange: (value: unknown) => void; env: FieldEnv; control: ControlProps }) {
  const disabled = env.readOnly;
  const templateProps = {
    id: control.id,
    variables: env.variables,
    filters: env.catalog.filters,
    invalid: control["aria-invalid"],
    describedBy: control["aria-describedby"],
    placeholder: field.placeholder ?? undefined,
    disabled,
  };
  const asTemplate = field.expressions && typeof value === "string" && hasExpression(value);

  if (field.secret) return <SecretInput value={value} onChange={onChange} control={control} label={field.label} />;

  const toggle = (picker: ReactNode) =>
    field.expressions && !disabled ? (
      <div className="grid gap-1">
        {asTemplate ? <TemplateInput {...templateProps} value={String(value)} onChange={onChange} /> : picker}
        <button
          type="button"
          className="inline-flex items-center gap-1 justify-self-start text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
          onClick={() => onChange(asTemplate ? null : "{{ }}")}
        >
          {asTemplate ? <ListRestart className="size-3" aria-hidden /> : <Braces className="size-3" aria-hidden />}
          {asTemplate ? "Choose instead" : "Use a value from the workflow"}
        </button>
      </div>
    ) : (
      picker
    );

  switch (field.type) {
    case "text":
    case "template":
      if (env.step && isPartField(env.step.type, field.key)) return toggle(<NumberPartPicker part={field.key as "widget" | "metric"} step={env.step} config={env.config} value={typeof value === "string" ? value : ""} onChange={onChange} label={field.label} lists={env.lists} invalid={control["aria-invalid"]} required={field.required} />);
      if (env.step?.type === CARD_STEP && field.key === "design") return toggle(<CardDesignPicker value={typeof value === "string" ? value : ""} onChange={onChange} label={field.label} invalid={control["aria-invalid"]} />);
      return field.expressions || field.type === "template" ? (
        <TemplateInput {...templateProps} value={typeof value === "string" ? value : ""} onChange={onChange} />
      ) : (
        <Input {...control} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)} placeholder={field.placeholder ?? undefined} disabled={disabled} />
      );
    case "textarea":
      return field.expressions ? (
        <TemplateInput {...templateProps} multiline value={typeof value === "string" ? value : ""} onChange={onChange} />
      ) : (
        <Textarea {...control} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)} placeholder={field.placeholder ?? undefined} rows={4} disabled={disabled} />
      );
    case "number":
      return (
        <NumberField
          value={value}
          onChange={onChange}
          min={field.min}
          max={field.max}
          control={control}
          placeholder={field.placeholder}
          allowTemplate={field.expressions}
          variables={env.variables}
          filters={env.catalog.filters}
        />
      );
    case "boolean":
      return (
        <div className="flex items-center gap-2">
          <Switch id={control.id} aria-describedby={control["aria-describedby"]} checked={value === true} onCheckedChange={(c) => onChange(c)} disabled={disabled} />
          <span className="text-sm text-muted-foreground">{value === true ? "On" : "Off"}</span>
        </div>
      );
    case "select":
      return (
        <SelectField
          {...control}
          value={typeof value === "string" ? value : ""}
          onValueChange={onChange}
          options={field.options ?? []}
          placeholder={field.placeholder ?? "Choose"}
          disabled={disabled}
        />
      );
    case "multiselect": {
      const chosen = new Set(Array.isArray(value) ? value.map(String) : []);
      return (
        <fieldset className="grid gap-1.5" aria-describedby={control["aria-describedby"]} id={control.id}>
          <legend className="sr-only">{field.label}</legend>
          {(field.options ?? []).map((o) => (
            <label key={o.value} className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={chosen.has(o.value)}
                disabled={disabled}
                onCheckedChange={(c) => {
                  const next = new Set(chosen);
                  if (c === true) next.add(o.value);
                  else next.delete(o.value);
                  onChange((field.options ?? []).map((x) => x.value).filter((v) => next.has(v)));
                }}
              />
              {o.label}
            </label>
          ))}
        </fieldset>
      );
    }
    case "duration":
      return toggle(<DurationInput value={value} onChange={onChange} min={field.min} max={field.max} control={control} label={field.label} />);
    case "cron":
      return <CronField value={value} onChange={onChange} timeZone={env.config.timezone ?? env.config.time_zone ?? env.config.tz} control={control} />;
    case "datetime":
      return toggle(
        <Input
          {...control}
          type="datetime-local"
          value={typeof value === "string" ? value.slice(0, 16) : ""}
          onChange={(e) => onChange(e.target.value || null)}
          disabled={disabled}
        />,
      );
    case "condition":
      return (
        <ConditionBuilder
          value={value as FlowCondition | null}
          onChange={onChange}
          catalog={env.catalog}
          variables={env.variables}
          readOnly={disabled}
          label={field.label}
          entities={{ lists: env.lists, labels: env.labels, onLabel: env.onLabel }}
        />
      );
    case "variable_name": {
      const listId = `${control.id}-vars`;
      const text = typeof value === "string" ? value : "";
      const bad = text !== "" && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(text);
      return (
        <div className="grid gap-1">
          <Input {...control} value={text} onChange={(e) => onChange(e.target.value)} list={listId} className="font-mono" spellCheck={false} aria-invalid={control["aria-invalid"] || bad || undefined} disabled={disabled} />
          <datalist id={listId}>
            {env.graphVariables.map((v) => (
              <option key={v.name} value={v.name} />
            ))}
          </datalist>
          {bad && <span className="text-xs text-destructive">Use letters, digits and _ only, not starting with a digit.</span>}
        </div>
      );
    }
    case "key_value":
      return <KeyValueRows value={value} onChange={onChange} expressions={field.expressions} env={env} label={field.label} />;
    case "list":
      return <StringRows value={value} onChange={onChange} expressions={field.expressions} env={env} label={field.label} />;
    case "users":
      return (
        <PeoplePicker
          value={value}
          onChange={onChange}
          label={field.label}
          labels={env.labels}
          onLabel={env.onLabel}
          invalid={control["aria-invalid"]}
          disabled={disabled}
          renderTemplate={
            field.expressions
              ? (entry, i, set) => <TemplateInput value={entry} onChange={set} variables={env.variables} filters={env.catalog.filters} label={`${field.label} ${i + 1}`} disabled={disabled} />
              : undefined
          }
        />
      );
    default:
      if (ENTITY_FIELD_TYPES.has(field.type)) {
        return toggle(
          <EntityPicker
            type={field.type}
            value={typeof value === "string" ? value : null}
            onChange={onChange}
            label={field.label}
            lists={env.lists}
            labels={env.labels}
            onLabel={env.onLabel}
            invalid={control["aria-invalid"]}
          />,
        );
      }
      return (
        <p className={cn("text-sm text-muted-foreground")}>
          This field type (“{field.type}”) isn’t supported by this version of the editor.
        </p>
      );
  }
}
