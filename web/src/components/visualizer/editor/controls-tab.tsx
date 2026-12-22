"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the controls: the few settings listeners see on the preset (in the player and the
 * gallery) without opening the editor. Each control moves one or more values together; a number control runs from the
 * low end to the high end of each of its values.
 */
import { ArrowDown, ArrowUp, Plus, Trash2, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { controlTypeOf } from "@/lib/visualizer/scene/controls";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { targetIn } from "@/lib/visualizer/scene/live";
import type { Control } from "@/lib/visualizer/scene/types";
import { freeId, moveControl, putControl, removeControl } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { settableTargets, targetLabel } from "@/lib/viz-app/editor/targets";
import { useEditor } from "./context";
import { NumberField } from "./fields/number-field";
import { Refused, Section, WiderScreen } from "./parts";
import { TargetPicker } from "./target-picker";

const TYPE_WORDS: Record<Control["type"], string> = { number: "Slider", boolean: "Switch", choice: "Choice", color: "Color", gradient: "Gradient", text: "Text", image: "Picture" };

/** A new control for one value, named after it. */
export function controlFor(controls: readonly Control[], scene: Parameters<typeof targetIn>[0], path: string): Control | null {
  const found = targetIn(scene, path, CATALOG);
  const type = found ? controlTypeOf(found.spec) : null;
  if (!found || !type) return null;
  const spec = found.spec;
  const target = spec.type === "number" || spec.type === "integer" ? { path, min: spec.min, max: spec.max } : { path };
  return { id: freeId(spec.label, controls.map((c) => c.id)), label: spec.label.slice(0, LIMITS.label), type, targets: [target], default: 0 };
}

function ControlCard({ control, index, count }: { control: Control; index: number; count: number }) {
  const { doc, change, refused } = useEditor();
  const options = useMemo(() => settableTargets(doc.scene, control.type), [doc.scene, control.type]);
  const put = (changes: Partial<Control>, key?: string) => change((d) => putControl(d, { ...control, ...changes }), key ? `control:${control.id}.${key}` : undefined);
  const [label, setLabel] = useState<string | null>(null);
  const [help, setHelp] = useState<string | null>(null);
  const free = options.filter((o) => !control.targets.some((t) => t.path === o.path));
  return (
    <li className={cn("grid gap-4 rounded-lg border border-border p-3", problemsAt(refused, `control:${control.id}`).length > 0 && "border-destructive")} data-testid="viz-control-card">
      <div className="flex flex-wrap items-end gap-2">
        <div className="grid min-w-40 flex-1 gap-1.5">
          <label htmlFor={`viz-control-label-${control.id}`} className="text-sm font-medium">
            Name listeners see
          </label>
          <Input
            id={`viz-control-label-${control.id}`}
            value={label ?? control.label}
            maxLength={LIMITS.label}
            onChange={(e) => setLabel(e.target.value)}
            onBlur={() => {
              if (label !== null && label.trim()) put({ label: label.trim() });
              setLabel(null);
            }}
          />
        </div>
        <span className="pb-2 text-xs text-muted-foreground">{TYPE_WORDS[control.type]}</span>
        <div className="flex">
          <Button type="button" variant="ghost" size="icon" aria-label={`Move ${control.label} up`} disabled={index === 0} onClick={() => change((d) => moveControl(d, control.id, index - 1))}>
            <ArrowUp className="size-4" aria-hidden />
          </Button>
          <Button type="button" variant="ghost" size="icon" aria-label={`Move ${control.label} down`} disabled={index === count - 1} onClick={() => change((d) => moveControl(d, control.id, index + 1))}>
            <ArrowDown className="size-4" aria-hidden />
          </Button>
          <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${control.label}`} onClick={() => change((d) => removeControl(d, control.id))}>
            <Trash2 className="size-4" aria-hidden />
          </Button>
        </div>
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={`viz-control-help-${control.id}`} className="text-sm font-medium">
          Explanation <span className="font-normal text-muted-foreground">(optional)</span>
        </label>
        <Input
          id={`viz-control-help-${control.id}`}
          value={help ?? control.help ?? ""}
          maxLength={LIMITS.note}
          onChange={(e) => setHelp(e.target.value)}
          onBlur={() => {
            if (help !== null) {
              const rest = { ...control };
              delete rest.help;
              change((d) => putControl(d, help.trim() ? { ...rest, help: help.trim() } : rest));
            }
            setHelp(null);
          }}
        />
      </div>
      <fieldset className="grid gap-3">
        <legend className="mb-1 text-sm font-medium">What it changes</legend>
        {control.targets.map((target, i) => {
          const found = targetIn(doc.scene, target.path, CATALOG);
          const spec = found && (found.spec.type === "number" || found.spec.type === "integer") ? found.spec : null;
          return (
            <div key={`${target.path}-${i}`} className="grid gap-2 rounded-md bg-muted/40 p-2">
              <div className="flex items-end gap-2">
                <TargetPicker
                  className="min-w-0 flex-1"
                  scene={doc.scene}
                  options={options}
                  value={target.path}
                  label={`Value ${i + 1}`}
                  onChange={(path) => {
                    const next = targetIn(doc.scene, path, CATALOG)?.spec;
                    const range = next && (next.type === "number" || next.type === "integer") ? { min: next.min, max: next.max } : {};
                    put({ targets: control.targets.map((t, j) => (j === i ? { path, ...range } : t)) });
                  }}
                />
                <Button type="button" variant="ghost" size="icon" aria-label={`Stop changing ${targetLabel(doc.scene, target.path)}`} disabled={control.targets.length <= 1} onClick={() => put({ targets: control.targets.filter((_, j) => j !== i) })}>
                  <X className="size-4" aria-hidden />
                </Button>
              </div>
              {spec && control.type === "number" && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <NumberField spec={{ ...spec, label: "At the left end" }} value={target.min ?? spec.min} onChange={(min) => put({ targets: control.targets.map((t, j) => (j === i ? { ...t, min } : t)) }, `${i}.min`)} />
                  <NumberField spec={{ ...spec, label: "At the right end" }} value={target.max ?? spec.max} onChange={(max) => put({ targets: control.targets.map((t, j) => (j === i ? { ...t, max } : t)) }, `${i}.max`)} />
                </div>
              )}
            </div>
          );
        })}
        {control.targets.length < LIMITS.control_targets && free.length > 0 && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="justify-self-start"
            onClick={() => {
              const next = free[0];
              const spec = next.spec;
              const range = spec.type === "number" || spec.type === "integer" ? { min: spec.min, max: spec.max } : {};
              put({ targets: [...control.targets, { path: next.path, ...range }] });
            }}
          >
            <Plus className="size-4" aria-hidden />
            Change something else with it
          </Button>
        )}
      </fieldset>
      <Refused messages={problemsAt(refused, `control:${control.id}`)} />
    </li>
  );
}

export function ControlsTab() {
  const { doc, change, wide } = useEditor();
  const [adding, setAdding] = useState<string | null>(null);
  const all = useMemo(() => [...settableTargets(doc.scene, "number"), ...settableTargets(doc.scene, "color"), ...settableTargets(doc.scene, "boolean"), ...settableTargets(doc.scene, "choice")], [doc.scene]);
  const full = doc.controls.length >= LIMITS.controls;

  if (!wide) {
    return (
      <WiderScreen what="which controls listeners see">
        <ul className="grid gap-1 text-sm">
          {doc.controls.map((c) => (
            <li key={c.id} className="border-b border-border py-1.5 last:border-0">
              {c.label} <span className="text-muted-foreground">({TYPE_WORDS[c.type].toLowerCase()})</span>
            </li>
          ))}
          {doc.controls.length === 0 && <li className="text-muted-foreground">No controls.</li>}
        </ul>
      </WiderScreen>
    );
  }

  return (
    <div className="grid gap-6" data-testid="viz-edit-controls">
      <Section
        title={`Controls (${doc.controls.length} of ${LIMITS.controls})`}
        description="What listeners can change about this preset in the player, without the editor. Three to six are plenty; the first matters most."
        action={
          <Button type="button" size="sm" variant="outline" disabled={full || all.length === 0} onClick={() => setAdding(all[0]?.path ?? null)} data-testid="viz-add-control">
            <Plus className="size-4" aria-hidden />
            New control
          </Button>
        }
      >
        {adding !== null && (
          <div className="grid gap-3 rounded-lg border border-border p-3">
            <TargetPicker scene={doc.scene} options={all} value={adding} onChange={setAdding} label="What should it change?" />
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                onClick={() => {
                  const made = controlFor(doc.controls, doc.scene, adding);
                  if (made) change((d) => putControl(d, made));
                  setAdding(null);
                }}
              >
                Add
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(null)}>
                Cancel
              </Button>
            </div>
          </div>
        )}
        {doc.controls.length === 0 && adding === null && <p className="text-sm text-muted-foreground">No controls yet: listeners can only take the preset as it is.</p>}
        <ol className="grid gap-3">
          {doc.controls.map((control, i) => (
            <ControlCard key={control.id} control={control} index={i} count={doc.controls.length} />
          ))}
        </ol>
      </Section>
    </div>
  );
}
