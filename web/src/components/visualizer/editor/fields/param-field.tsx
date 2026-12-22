"use client";

/**
 * Sonara Visualizer (Phase 44), editor: one parameter, drawn from its ParamSpec. Every field of the inspector comes through
 * here, so a layer type nobody wrote a form for gets one by itself.
 */
import { useId, useMemo } from "react";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import type { BandRange, GradientStop, ParamSpec, ParamValue } from "@/lib/visualizer/scene/schema";
import { sourceById } from "@/lib/visualizer/scene/sources";
import { setValue as editorSetValue } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { useEditor } from "../context";
import { ReactPanel } from "../react-tab";
import { BandField } from "./band-field";
import { ColorField, swatchesOf } from "./color-field";
import { GradientField } from "./gradient-field";
import { ImageField } from "./image-field";
import { NumberField } from "./number-field";

/** What moves a path now, in words ("Bass", "the node graph"), or null. */
export function movedByWords(doc: ReturnType<typeof useEditor>["doc"], path: string): string | null {
  const names: string[] = [];
  for (const m of doc.scene.mappings) {
    if (!m.enabled || m.target !== path) continue;
    const label = sourceById(m.source)?.label ?? m.source;
    if (!names.includes(label)) names.push(label);
  }
  if (doc.scene.graph?.nodes.some((n) => (n.type === "output" || n.type === "output_color") && n.params.target === path)) names.push("the node graph");
  return names.length ? names.join(", ") : null;
}

export interface ParamFieldProps {
  spec: ParamSpec;
  /** The engine's path of this value (`layers.bars.params.height`). */
  path: string;
  value: ParamValue | undefined;
  /** Writes it (as one undo step per drag). */
  onChange?: (value: ParamValue) => void;
  /** A label of its own instead of the spec's. */
  label?: string;
  /** No "React to music" (Simple's controls). */
  plain?: boolean;
  /** What the document keeps for a value shown in other units (a shader's declared value in its 0–1 slot). */
  toStored?: (value: ParamValue) => ParamValue;
}

export function ParamField({ spec, path, value, onChange, label, plain, toStored }: ParamFieldProps) {
  const id = useId();
  const editor = useEditor();
  const { doc, change, refused, feed, uploads } = editor;
  const problems = problemsAt(refused, path);
  const swatches = useMemo(() => swatchesOf(doc.scene.palette), [doc.scene.palette]);
  const write = (shown: ParamValue) => {
    const next = toStored ? toStored(shown) : shown;
    if (onChange) onChange(next);
    else change((d) => editorSetValue(d, path, next), path);
  };
  const name = label ?? spec.label;

  switch (spec.type) {
    case "number":
    case "integer": {
      const moving = spec.animatable && !plain;
      const field = (
        <NumberField
          spec={spec}
          label={name}
          value={typeof value === "number" ? value : spec.default}
          onChange={(v) => write(v)}
          problems={problems}
          onReact={moving ? () => editor.react(editor.reacting === path ? null : path) : undefined}
          reacting={editor.reacting === path}
          movedBy={moving ? movedByWords(doc, path) : null}
          testId={`viz-param-${spec.key}`}
        />
      );
      if (!moving || editor.reacting !== path) return field;
      return (
        <div className="grid gap-2">
          {field}
          <ReactPanel path={path} />
        </div>
      );
    }
    case "boolean":
      return (
        <div className="flex items-start justify-between gap-3 py-1">
          <div className="grid gap-0.5">
            <label htmlFor={id} className="text-sm font-medium">
              {name}
            </label>
            {spec.help && <p className="text-[0.8rem] text-muted-foreground">{spec.help}</p>}
            {problems.length > 0 && (
              <p className="text-[0.8rem] text-destructive" role="alert">
                {problems.join(" ")}
              </p>
            )}
          </div>
          <Switch id={id} checked={typeof value === "boolean" ? value : spec.default} onCheckedChange={(on) => write(on)} />
        </div>
      );
    case "choice":
      return (
        <div className="grid gap-1.5">
          <label htmlFor={id} className="text-sm font-medium">
            {name}
          </label>
          <SelectField
            id={id}
            value={typeof value === "string" && spec.choices.some((c) => c.value === value) ? value : spec.default}
            onValueChange={(v) => write(v)}
            options={spec.choices.map((c) => ({ value: c.value, label: c.label }))}
            aria-invalid={problems.length ? true : undefined}
            aria-describedby={spec.help ? `${id}-help` : undefined}
          />
          {problems.length > 0 && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {problems.join(" ")}
            </p>
          )}
          {spec.help && (
            <p id={`${id}-help`} className="text-[0.8rem] text-muted-foreground">
              {spec.help}
            </p>
          )}
        </div>
      );
    case "color":
      return <ColorField label={name} value={typeof value === "string" ? value : spec.default} onChange={write} swatches={swatches} help={spec.help} problems={problems} />;
    case "gradient":
      return <GradientField label={name} value={Array.isArray(value) ? (value as GradientStop[]) : spec.default} onChange={(v) => write(v)} swatches={swatches} help={spec.help} problems={problems} />;
    case "image":
      return <ImageField label={name} value={typeof value === "string" ? value : spec.default} onChange={write} assets={doc.assets ?? []} uploads={uploads} help={spec.help} problems={problems} />;
    case "band":
      return <BandField label={name} value={value && typeof value === "object" && !Array.isArray(value) ? (value as BandRange) : spec.default} onChange={(v) => write(v)} feed={feed} help={spec.help} problems={problems} />;
    case "text": {
      const text = typeof value === "string" ? value : spec.default;
      const long = spec.max_length > 120;
      return (
        <div className="grid gap-1.5">
          <label htmlFor={id} className="text-sm font-medium">
            {name}
          </label>
          {long ? (
            <Textarea id={id} value={text} maxLength={spec.max_length} rows={3} onChange={(e) => write(e.target.value)} aria-invalid={problems.length ? true : undefined} />
          ) : (
            <Input id={id} value={text} maxLength={spec.max_length} onChange={(e) => write(e.target.value)} aria-invalid={problems.length ? true : undefined} />
          )}
          {problems.length > 0 && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {problems.join(" ")}
            </p>
          )}
          {spec.help && <p className="text-[0.8rem] text-muted-foreground">{spec.help}</p>}
        </div>
      );
    }
    case "code":
      // The inspector shows code in its own editor (code-editor.tsx).
      return null;
  }
}
