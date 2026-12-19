"use client";

/**
 * Sonara Insights (Phase 43, 58.46) in the editor: choosing a part of a report and one of its numbers, and the design of a
 * statistics card, instead of typing their ids.
 */
import { useMemo, useState } from "react";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import type { FlowGraph } from "@/lib/flow/types";
import { partsFor, readBy, withoutPart } from "@/lib/insights/w4/flow";
import { useCardDesigns, useNumberParts } from "@/lib/insights/w4/use-flow";
import { EntityPicker, type EntityLists } from "./entity-picker";

const NONE: Readonly<Record<string, string>> = {};

function Clear({ value, onChange, text }: { value: string; onChange: (value: string) => void; text: string }) {
  if (!value) return null;
  return (
    <Button type="button" size="xs" variant="ghost" className="justify-self-start text-muted-foreground" onClick={() => onChange("")}>
      {text}
    </Button>
  );
}

export function NumberPartPicker({
  part,
  step,
  config,
  value,
  onChange,
  label,
  lists,
  invalid,
  required,
}: {
  part: "widget" | "metric";
  step: { type: string; graph: FlowGraph };
  config: Record<string, unknown>;
  value: string;
  onChange: (value: string) => void;
  label: string;
  lists: EntityLists;
  invalid?: boolean;
  required: boolean;
}) {
  // With "the report that started this" nobody knows which one it will be: then somebody says whose parts to list
  const known = readBy(step.graph, step.type, config);
  const [like, setLike] = useState<string | null>(null);
  const source = known ?? (like ? ({ kind: "report", id: like } as const) : null);
  const { parts, loading } = useNumberParts(useMemo(() => (source ? [{ kind: source.kind, id: source.id }] : []), [source?.kind, source?.id])); // eslint-disable-line react-hooks/exhaustive-deps
  const found = partsFor(step.type, (source && parts.get(source.id)) ?? []);
  const widget = typeof config.widget === "string" ? config.widget : "";
  const options: SelectOption[] = part === "widget" ? found.map((p) => ({ value: p.id, label: p.title, hint: p.id })) : (found.find((p) => p.id === widget)?.metrics ?? []).map((m) => ({ value: m.key, label: m.label }));
  return (
    <div className="grid gap-1.5">
      {!known && (
        <div className="grid gap-1">
          <p className="text-xs text-pretty text-muted-foreground">Which report it is, only the workflow knows when it runs. Choose one to see what it has:</p>
          <EntityPicker type="insights_report" value={like} onChange={setLike} label={`Report to choose the ${part === "widget" ? "widget" : "number"} from`} lists={lists} labels={NONE} onLabel={() => undefined} />
        </div>
      )}
      <SingleSelect
        value={value || null}
        onChange={(next) => onChange(next)}
        options={options}
        placeholder={part === "widget" ? (required ? "Choose a widget" : withoutPart(step.type)) : "Choose a number"}
        label={label}
        nameWithValue
        loading={loading}
        invalid={invalid}
        emptyText={!source ? "Choose a report first." : part === "metric" && !widget ? "Choose a widget first." : "There is nothing to choose from."}
      />
      {!required && <Clear value={value} onChange={onChange} text="Leave it empty" />}
    </div>
  );
}

export function CardDesignPicker({ value, onChange, label, invalid }: { value: string; onChange: (value: string) => void; label: string; invalid?: boolean }) {
  const designs = useCardDesigns();
  return (
    <div className="grid gap-1.5">
      <SingleSelect
        value={value || null}
        onChange={(next) => onChange(next)}
        options={(designs.data?.items ?? []).map((d) => ({ value: d.ref, label: d.name, hint: d.own ? "yours" : undefined }))}
        placeholder="The one you use"
        label={label}
        nameWithValue
        loading={designs.isLoading}
        invalid={invalid}
        emptyText="There is nothing to choose from."
      />
      {designs.isError && <p className="text-xs text-destructive">Couldn’t load the designs.</p>}
      <Clear value={value} onChange={onChange} text="Use the one you use" />
    </div>
  );
}
