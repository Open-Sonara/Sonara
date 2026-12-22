"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the simple settings: the preset's own controls, its colors, its background and
 * its speed. Works fully on a phone.
 */
import { Plus, X } from "lucide-react";
import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Switch } from "@/components/ui/switch";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { BACKGROUND_PARAMS, PALETTE_PARAMS, SCENE_PARAMS } from "@/lib/visualizer/scene/common";
import { controlValue, controlWrites } from "@/lib/visualizer/scene/controls";
import { targetIn } from "@/lib/visualizer/scene/live";
import { PALETTE_BEHAVIORS, PALETTE_SOURCES } from "@/lib/visualizer/scene/palette";
import type { ParamSpec, ParamValue } from "@/lib/visualizer/scene/schema";
import type { Control } from "@/lib/visualizer/scene/types";
import { setPalette, setValues } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { useEditor } from "./context";
import { ColorField, swatchesOf } from "./fields/color-field";
import { NumberField } from "./fields/number-field";
import { ParamField } from "./fields/param-field";
import { Refused, Section } from "./parts";

/** The parameter a control stands for, as a field shows it (a number control runs 0–100 %). */
export function controlSpec(control: Control, spec: ParamSpec): ParamSpec {
  const base = { key: control.id, label: control.label, help: control.help };
  if (control.type === "number") return { ...base, type: "number", default: 0.5, min: 0, max: 1, step: 0.01 };
  return { ...spec, ...base } as ParamSpec;
}

function ControlRow({ control }: { control: Control }) {
  const { doc, change, refused, drawnControls } = useEditor();
  const drawn = drawnControls === null || drawnControls.includes(control.id);
  const target = control.targets[0] ? targetIn(doc.scene, control.targets[0].path, CATALOG) : null;
  const value = controlValue(doc.scene, control, CATALOG);
  const key = `control:${control.id}`;
  const write = (next: ParamValue) => change((d) => setValues(d, controlWrites(control, next)), key);
  if (!target || value === null) {
    return (
      <p className="text-sm text-muted-foreground">
        {control.label}: what it moved isn&apos;t in the preset anymore. Change it under Controls.
      </p>
    );
  }
  const note = drawn ? null : <p className="text-[0.8rem] text-muted-foreground">Needs WebGL 2: the simpler picture this browser draws doesn&apos;t have what it changes.</p>;
  if (control.type === "number") {
    return (
      <div className="grid gap-1">
        <NumberField
          spec={{ label: control.label, min: 0, max: 100, step: 1, unit: "%", help: control.help, type: "integer" }}
          value={Math.round(Number(value) * 100)}
          onChange={(v) => write(v / 100)}
          problems={problemsAt(refused, key)}
          testId={`viz-control-${control.id}`}
        />
        {note}
      </div>
    );
  }
  return (
    <div className="grid gap-1">
      <ParamField spec={controlSpec(control, target.spec)} path={key} value={value} onChange={write} plain />
      {note}
    </div>
  );
}

export function SimpleTab({ onControls }: { onControls?: () => void }) {
  const { doc, change, refused } = useEditor();
  const palette = doc.scene.palette;
  const swatches = useMemo(() => swatchesOf(palette), [palette]);
  const own = palette.source === "preset" || palette.source === "custom";
  const colors = palette.colors;
  const paletteProblems = problemsAt(refused, "palette");
  return (
    <div className="grid gap-8" data-testid="viz-edit-simple">
      <Section
        title="Controls"
        description={doc.controls.length ? "What people can change about this preset without opening the editor." : undefined}
        action={
          onControls && (
            <Button type="button" variant="ghost" size="sm" onClick={onControls}>
              Choose controls
            </Button>
          )
        }
      >
        {doc.controls.length ? (
          <div className="grid gap-5">
            {doc.controls.map((control) => (
              <ControlRow key={control.id} control={control} />
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">This preset has no controls of its own yet.</p>
        )}
      </Section>

      <Section title="Colors" description="Where the colors come from, and how they move.">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <label htmlFor="viz-palette-source" className="text-sm font-medium">
              Colors from
            </label>
            <SelectField id="viz-palette-source" value={palette.source} onValueChange={(source) => change((d) => setPalette(d, { source }), "palette.source")} options={PALETTE_SOURCES.map((s) => ({ value: s.id, label: s.label }))} />
          </div>
          <div className="grid gap-1.5">
            <label htmlFor="viz-palette-behavior" className="text-sm font-medium">
              The colors
            </label>
            <SelectField id="viz-palette-behavior" value={palette.behavior} onValueChange={(behavior) => change((d) => setPalette(d, { behavior }), "palette.behavior")} options={PALETTE_BEHAVIORS.map((b) => ({ value: b.id, label: b.label }))} />
          </div>
        </div>
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">{own ? "The colors" : "Colors when there is nothing to take them from"}</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            {colors.map((color, i) => (
              <div key={i} className="flex items-end gap-1">
                <div className="min-w-0 flex-1">
                  <ColorField
                    label={`Color ${i + 1}`}
                    value={color}
                    plain
                    transparent={false}
                    swatches={swatches}
                    onChange={(next) => change((d) => setPalette(d, { colors: d.scene.palette.colors.map((c, j) => (j === i ? next.slice(0, 7) : c)) }), `palette.colors.${i}`)}
                  />
                </div>
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove color ${i + 1}`} disabled={colors.length <= 2} onClick={() => change((d) => setPalette(d, { colors: d.scene.palette.colors.filter((_, j) => j !== i) }))}>
                  <X className="size-4" aria-hidden />
                </Button>
              </div>
            ))}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="justify-self-start"
            disabled={colors.length >= 6}
            onClick={() => change((d) => setPalette(d, { colors: [...d.scene.palette.colors, d.scene.palette.colors[d.scene.palette.colors.length - 1] ?? "#4cc9f0"] }))}
          >
            <Plus className="size-4" aria-hidden />
            Add a color
          </Button>
          <Refused messages={paletteProblems} />
        </fieldset>
        <div className="grid gap-4 sm:grid-cols-2">
          <ColorField label="Ground of the colors" value={palette.background} plain transparent={false} swatches={swatches} onChange={(background) => change((d) => setPalette(d, { background: background.slice(0, 7) }), "palette.background")} />
          <ColorField label="Text" value={palette.text} plain transparent={false} swatches={swatches} onChange={(text) => change((d) => setPalette(d, { text: text.slice(0, 7) }), "palette.text")} />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          {PALETTE_PARAMS.map((spec) => (
            <ParamField key={spec.key} spec={spec} path={`palette.${spec.key}`} value={palette[spec.key]} />
          ))}
        </div>
        <div className="grid gap-1 sm:grid-cols-2 sm:gap-4">
          <label className="flex items-center justify-between gap-3 py-1 text-sm font-medium">
            Black and white
            <Switch checked={palette.monochrome} onCheckedChange={(monochrome) => change((d) => setPalette(d, { monochrome }))} />
          </label>
          <label className="flex items-center justify-between gap-3 py-1 text-sm font-medium">
            Higher contrast
            <Switch checked={palette.contrast === "high"} onCheckedChange={(on) => change((d) => setPalette(d, { contrast: on ? "high" : "normal" }))} />
          </label>
        </div>
      </Section>

      <Section title="Background and speed">
        <div className="grid gap-4 sm:grid-cols-2">
          {BACKGROUND_PARAMS.map((spec) => (
            <ParamField key={spec.key} spec={spec} path="background.color" value={doc.scene.background.color} />
          ))}
          {SCENE_PARAMS.map((spec) => (
            <ParamField key={spec.key} spec={spec} path="scene.speed" value={doc.scene.speed} />
          ))}
        </div>
      </Section>
    </div>
  );
}
