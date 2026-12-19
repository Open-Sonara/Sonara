"use client";

/**
 * Sonara Insights (Phase 43, 58.40), W5: how a card looks: a design to start from, and every part of it to change. A color that
 * couldn't be read on the background is drawn as the nearest one that can; the editor says which, and takes it over.
 */
import { Check, Plus, X } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { backgroundCss, readColor, sameDesign } from "@/lib/insights/w5/cards";
import type { CardDesign, CardDesignSummary, CardFormat } from "@/lib/insights/w5/types";
import { FORMATS } from "@/lib/insights/w5/words";
import { cn } from "@/lib/utils";

/** A small drawing of a design: its background, a line of text and the accent, in its colors. */
export function DesignSwatch({ design, className }: { design: CardDesign; className?: string }) {
  return (
    <span className={cn("grid h-10 w-14 shrink-0 content-center gap-1 rounded-md border px-2", className)} style={{ background: backgroundCss(design) }} aria-hidden>
      <span className="h-1 w-8 rounded-full" style={{ background: design.colors.text }} />
      <span className="h-1 w-5 rounded-full" style={{ background: design.colors.accent }} />
    </span>
  );
}

export function DesignPicker({ designs, value, onChoose }: { designs: readonly CardDesignSummary[]; value: CardDesign; onChoose: (design: CardDesignSummary) => void }) {
  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,8.5rem),1fr))] gap-2" aria-label="Designs">
      {designs.map((d) => {
        const on = sameDesign(d.design, value);
        const whose = [d.own && "Yours", d.is_default && "Your usual one"].filter(Boolean).join(", ");
        return (
          <li key={d.ref}>
            <button
              type="button"
              aria-pressed={on}
              onClick={() => onChoose(d)}
              title={d.description || undefined}
              className={cn("grid h-full w-full min-w-0 content-start gap-2 rounded-lg border p-2 text-left text-sm outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring", on && "border-primary ring-1 ring-primary")}
            >
              <DesignSwatch design={d.design} className="w-full" />
              <span className="grid min-w-0">
                <span className="flex min-w-0 items-center gap-1.5 font-medium">
                  <span className="truncate" dir="auto">
                    {d.name}
                  </span>
                  {on && <Check className="ml-auto size-4 shrink-0" aria-hidden />}
                </span>
                {whose && <span className="truncate text-xs text-muted-foreground">{whose}</span>}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

function ColorField({ label, value, onChange, drawn, onRemove }: { label: string; value: string; onChange: (color: string) => void; /** The color it's drawn with instead, because this one can't be read. */ drawn?: string; onRemove?: () => void }) {
  const [text, setText] = useState(value);
  const [last, setLast] = useState(value);
  if (value !== last) {
    setLast(value);
    if (readColor(text) !== value) setText(value);
  }
  const typed = readColor(text);
  return (
    <FormField
      label={label}
      error={typed ? null : "Write a color like #1f6feb."}
      hint={
        drawn && (
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            Too close to the background to be read. It’s drawn as {drawn}.
            <Button type="button" variant="outline" size="xs" onClick={() => onChange(drawn)}>
              Use {drawn}
            </Button>
          </span>
        )
      }
    >
      {(c) => (
        <div className="flex items-center gap-2">
          <Input type="color" aria-label={`Pick: ${label}`} value={value} onChange={(e) => onChange(e.target.value.toLowerCase())} className="h-9 w-12 shrink-0 p-1" />
          <Input
            {...c}
            value={text}
            maxLength={7}
            spellCheck={false}
            className="w-28 font-mono text-sm"
            onChange={(e) => {
              setText(e.target.value);
              const color = readColor(e.target.value);
              if (color) onChange(color);
            }}
          />
          {onRemove && (
            <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove ${label.toLowerCase()}`} onClick={onRemove}>
              <X aria-hidden />
            </Button>
          )}
        </div>
      )}
    </FormField>
  );
}

const LAYOUTS = [
  { value: "stack", label: "Cover, then words" },
  { value: "poster", label: "Large words" },
] as const;
const ALIGNS = [
  { value: "left", label: "Left" },
  { value: "center", label: "Centered" },
] as const;
const ARTWORK = [
  { value: "none", label: "No covers" },
  { value: "tile", label: "Covers beside names" },
  { value: "backdrop", label: "Covers, and one blurred behind" },
] as const;

export function DesignFields({ value, onChange, changed, drawn }: { value: CardDesign; onChange: (design: CardDesign) => void; /** Names of colors that are drawn as another one (`colors.text`). */ changed: readonly string[]; drawn: CardDesign | null }) {
  const id = useId();
  const set = (changes: Partial<CardDesign>) => onChange({ ...value, ...changes });
  const color = (changes: Partial<CardDesign["colors"]>) => set({ colors: { ...value.colors, ...changes } });
  const { background, angle } = value.colors;
  const moved = (name: "text" | "accent") => (drawn && changed.includes(`colors.${name}`) && drawn.colors[name] !== value.colors[name] ? drawn.colors[name] : undefined);
  return (
    <div className="grid gap-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Size">
          {(c) => <SelectField {...c} value={value.format} onValueChange={(format: CardFormat) => set({ format })} options={(Object.keys(FORMATS) as CardFormat[]).map((f) => ({ value: f, label: `${FORMATS[f].label}, ${FORMATS[f].size}` }))} />}
        </FormField>
        <FormField label="Covers">{(c) => <SelectField {...c} value={value.artwork} onValueChange={(artwork) => set({ artwork })} options={[...ARTWORK]} />}</FormField>
        <FormField label="Layout">{(c) => <SelectField {...c} value={value.layout} onValueChange={(layout) => set({ layout })} options={[...LAYOUTS]} />}</FormField>
        <FormField label="Text">{(c) => <SelectField {...c} value={value.align} onValueChange={(align) => set({ align })} options={[...ALIGNS]} />}</FormField>
      </div>
      <fieldset className="grid gap-4">
        <legend className="mb-2 text-sm font-semibold">Colors</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          {background.map((one, at) => (
            <ColorField key={at} label={background.length > 1 ? `Background ${at + 1}` : "Background"} value={one} onChange={(next) => color({ background: background.map((b, n) => (n === at ? next : b)) })} onRemove={background.length > 1 ? () => color({ background: background.filter((_, n) => n !== at) }) : undefined} />
          ))}
          <ColorField label="Text color" value={value.colors.text} onChange={(text) => color({ text })} drawn={moved("text")} />
          <ColorField label="Bars and numbers" value={value.colors.accent} onChange={(accent) => color({ accent })} drawn={moved("accent")} />
        </div>
        {background.length < 3 && (
          <Button type="button" variant="outline" size="sm" className="w-fit" onClick={() => color({ background: [...background, background[background.length - 1]] })}>
            <Plus aria-hidden /> Another background color
          </Button>
        )}
        {background.length > 1 && (
          <div className="grid max-w-xs gap-2">
            <p id={`${id}-angle`} className="text-sm font-medium">
              Direction <span className="font-normal text-muted-foreground tabular-nums">{angle}°</span>
            </p>
            <Slider min={0} max={355} step={5} value={[angle]} onValueChange={([next]) => color({ angle: next })} thumbProps={{ "aria-labelledby": `${id}-angle`, "aria-valuetext": `${angle} degrees` }} />
          </div>
        )}
      </fieldset>
      <div className="divide-y border-y">
        <SwitchRow title="Say the time" description="“March 2026” under the title." control={(c) => <Switch {...c} checked={value.show_period} onCheckedChange={(show_period) => set({ show_period })} />} />
        <SwitchRow title="Show my name" description="Your display name on the picture. A link asks for this on its own." control={(c) => <Switch {...c} checked={value.show_name} onCheckedChange={(show_name) => set({ show_name })} />} />
        <SwitchRow title="Show “Sonara”" description="The small mark in the corner." control={(c) => <Switch {...c} checked={value.show_mark} onCheckedChange={(show_mark) => set({ show_mark })} />} />
      </div>
    </div>
  );
}
