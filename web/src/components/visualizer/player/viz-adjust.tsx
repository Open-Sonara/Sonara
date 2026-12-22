"use client";

/**
 * Sonara Visualizer (Phase 44): adjusting the picture from the player (the view's and immersive's "Adjust" menu). First
 * the person's own intensity and brightness, which hold for every picture; then the preset's own controls, only those that
 * move something in the picture drawn now (a simpler scene without WebGL 2 has fewer, the lightweight picture none).
 */
import { useId } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { useVizPlayer, type VizQuickControl } from "@/lib/viz-app/player";
import { useVizLook, useVizQuick } from "./viz-controls";
import { useVizModule } from "./viz-module";

const percent = (v: number) => `${Math.round(v * 100)} %`;

const THUMB = "size-6 border-0 bg-transparent before:absolute before:inset-1.5 before:rounded-full before:border before:border-ring before:bg-white";

function SliderLine({ label, value, min, max, step, disabled, onChange, help }: { label: string; value: number; min: number; max: number; step: number; disabled?: boolean; onChange: (v: number) => void; help?: string | null }) {
  const id = useId();
  return (
    <div className="grid gap-2 text-sm">
      <span className="flex justify-between gap-2">
        <span id={id}>{label}</span>
        <span className="tabular-nums text-muted-foreground">{percent(value)}</span>
      </span>
      <Slider
        min={min}
        max={max}
        step={step}
        value={[value]}
        disabled={disabled}
        onValueChange={([v]) => onChange(v)}
        // A 24 px target that looks like the usual 12 px thumb: the menu can lie close to the player's buttons on a phone.
        thumbProps={{ "aria-labelledby": id, "aria-valuetext": `${Math.round(value * 100)} percent`, className: THUMB }}
      />
      {help && <span className="text-xs text-muted-foreground">{help}</span>}
    </div>
  );
}

function QuickControl({ control, set }: { control: VizQuickControl; set: (id: string, value: number | boolean | string) => void }) {
  const id = useId();
  if (control.type === "number")
    return <SliderLine label={control.label} help={control.help} value={Number(control.value)} min={0} max={1} step={0.01} onChange={(v) => set(control.id, v)} />;
  if (control.type === "boolean")
    return (
      <div className="flex items-center justify-between gap-3 text-sm">
        <label htmlFor={id}>{control.label}</label>
        <Switch id={id} checked={control.value === true} onCheckedChange={(on) => set(control.id, on)} />
      </div>
    );
  if (control.type === "choice")
    return (
      <div className="grid gap-2 text-sm">
        <label htmlFor={id}>{control.label}</label>
        <SelectField id={id} value={String(control.value)} onValueChange={(v) => set(control.id, v)} options={control.choices} />
      </div>
    );
  return (
    <div className="flex items-center justify-between gap-3 text-sm">
      <label htmlFor={id}>{control.label}</label>
      <input id={id} type="color" value={String(control.value)} onChange={(e) => set(control.id, e.target.value)} className="h-8 w-12 cursor-pointer rounded-md border bg-transparent p-0.5" />
    </div>
  );
}

export function VizAdjust() {
  const look = useVizLook();
  const { quick, set, reset, changed } = useVizQuick();
  const name = useVizPlayer((s) => s.shown?.name ?? null);
  const moduleViz = useVizModule();
  return (
    <div className="grid gap-4" data-testid="viz-adjust">
      <div className="grid gap-4" data-testid="viz-look">
        <SliderLine label="Intensity" value={look.intensity} min={0} max={1} step={0.05} disabled={!look.ready} onChange={(intensity) => look.set({ intensity })} />
        <SliderLine label="Brightness" value={look.brightness} min={0.1} max={1} step={0.05} disabled={!look.ready} onChange={(brightness) => look.set({ brightness })} />
        <p className="text-xs text-muted-foreground">
          {moduleViz ? `Yours for every preset, also in the settings. ${moduleViz.title} draws by itself: they don’t change it.` : "Yours for every picture, also in the settings."}
        </p>
      </div>
      {quick.length > 0 && (
        <section className="grid gap-4 border-t pt-4" aria-label={name ? `${name}’s own settings` : "The preset’s own settings"} data-testid="viz-quick">
          <h3 className="truncate text-sm font-medium">{name ?? "This preset"}</h3>
          {quick.map((control) => (
            <QuickControl key={control.id} control={control} set={set} />
          ))}
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs text-muted-foreground">Kept for this preset.</p>
            <Button variant="ghost" size="sm" onClick={reset} disabled={!changed} data-testid="viz-quick-reset">
              Reset
            </Button>
          </div>
        </section>
      )}
    </div>
  );
}
