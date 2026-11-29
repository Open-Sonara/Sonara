"use client";

import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { ListTextarea, SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import type { FlowValueType, FlowVariable } from "@/lib/flow/types";
import { DurationInput, NumberField } from "./basic-inputs";

const TYPES: { value: FlowValueType; label: string }[] = [
  { value: "text", label: "Text" },
  { value: "number", label: "Number" },
  { value: "boolean", label: "Yes or no" },
  { value: "date", label: "Date" },
  { value: "duration", label: "Duration" },
  { value: "bytes", label: "Bytes" },
  { value: "list", label: "List" },
  { value: "enum", label: "Choice" },
  { value: "object", label: "Object (JSON)" },
];

const NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

function emptyValue(type: FlowValueType): unknown {
  if (type === "number" || type === "bytes" || type === "duration") return 0;
  if (type === "boolean") return false;
  if (type === "list") return [];
  if (type === "object") return {};
  return "";
}

function freshName(existing: FlowVariable[]): string {
  const names = new Set(existing.map((v) => v.name));
  for (let i = 1; ; i++) if (!names.has(`variable_${i}`)) return `variable_${i}`;
}

/** Workflow variables (`graph.variables`): readable everywhere as `{{ vars.<name> }}`; `Set variable` steps change them during a run. */
export function VariablesEditor({ variables, onChange, readOnly }: { variables: FlowVariable[]; onChange: (next: FlowVariable[], key?: string) => void; readOnly: boolean }) {
  const update = (i: number, patch: Partial<FlowVariable>, key?: string) => onChange(variables.map((v, j) => (j === i ? { ...v, ...patch } : v)), key);
  return (
    <div className="grid gap-3">
      <p className="text-sm text-muted-foreground">
        Values every step can read as <code className="font-mono text-xs">{"{{ vars.name }}"}</code>. A “Set variable” step changes them during a run.
      </p>
      {variables.length === 0 && <p className="rounded-lg border border-dashed px-3 py-2 text-sm text-muted-foreground">No variables yet.</p>}
      <ul className="grid gap-2">
        {variables.map((v, i) => {
          const duplicate = variables.some((o, j) => j !== i && o.name === v.name);
          const bad = !NAME_RE.test(v.name);
          return (
            <li key={i} className="grid gap-2 rounded-xl border p-2.5">
              <fieldset disabled={readOnly} className="grid gap-2">
                <legend className="sr-only">Variable {v.name}</legend>
                <div className="flex items-start gap-2">
                  <div className="grid min-w-0 flex-1 gap-1">
                    <Input value={v.name} onChange={(e) => update(i, { name: e.target.value }, `var-name:${i}`)} aria-label="Name" aria-invalid={bad || duplicate || undefined} className="font-mono" spellCheck={false} />
                    {bad && <span className="text-xs text-destructive">Use letters, digits and _ only, not starting with a digit.</span>}
                    {duplicate && <span className="text-xs text-destructive">Another variable has this name.</span>}
                  </div>
                  <SelectField aria-label="Type" className="w-32 shrink-0" value={v.type} onValueChange={(type) => update(i, { type, value: emptyValue(type) })} options={TYPES} />
                  {!readOnly && (
                    <Button type="button" size="icon-sm" variant="ghost" onClick={() => onChange(variables.filter((_, j) => j !== i))} aria-label={`Remove variable ${v.name}`}>
                      <Trash2 aria-hidden />
                    </Button>
                  )}
                </div>
                <ValueEditor variable={v} onChange={(value) => update(i, { value }, `var-value:${i}`)} />
                <Input value={v.description ?? ""} onChange={(e) => update(i, { description: e.target.value || null }, `var-desc:${i}`)} placeholder="What it’s for (optional)" aria-label="Description" />
              </fieldset>
            </li>
          );
        })}
      </ul>
      {!readOnly && (
        <Button type="button" size="sm" variant="outline" className="justify-self-start" onClick={() => onChange([...variables, { name: freshName(variables), type: "text", value: "", description: null }])}>
          <Plus aria-hidden /> Add variable
        </Button>
      )}
    </div>
  );
}

function ValueEditor({ variable, onChange }: { variable: FlowVariable; onChange: (value: unknown) => void }) {
  const { type, value } = variable;
  if (type === "boolean") {
    return (
      <label className="flex items-center gap-2 text-sm">
        <Switch checked={value === true} onCheckedChange={onChange} aria-label="Value" /> {value === true ? "Yes" : "No"}
      </label>
    );
  }
  if (type === "number" || type === "bytes") return <NumberField value={value} onChange={(v) => onChange(typeof v === "number" ? v : 0)} label="Value" />;
  if (type === "duration") return <DurationInput value={value} onChange={(v) => onChange(v ?? 0)} label="Value" />;
  if (type === "date") return <Input type="date" value={typeof value === "string" ? value.slice(0, 10) : ""} onChange={(e) => onChange(e.target.value)} aria-label="Value" />;
  if (type === "list") return <ListTextarea value={Array.isArray(value) ? value.map(String) : []} onValueChange={onChange} rows={3} aria-label="Value, one item per line" placeholder="One item per line" />;
  if (type === "object") return <JsonValue value={value} onChange={onChange} />;
  return <Input value={typeof value === "string" ? value : value === null || value === undefined ? "" : String(value)} onChange={(e) => onChange(e.target.value)} aria-label="Value" />;
}

function JsonValue({ value, onChange }: { value: unknown; onChange: (value: unknown) => void }) {
  const [text, setText] = useState(() => JSON.stringify(value ?? {}, null, 2));
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="grid gap-1">
      <Textarea
        value={text}
        rows={4}
        className="font-mono text-xs"
        aria-label="Value (JSON)"
        aria-invalid={error ? true : undefined}
        onChange={(e) => {
          setText(e.target.value);
          try {
            onChange(JSON.parse(e.target.value));
            setError(null);
          } catch {
            setError("Not valid JSON yet.");
          }
        }}
      />
      {error && <span className="text-xs text-destructive">{error}</span>}
    </div>
  );
}
