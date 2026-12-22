"use client";

/**
 * Sonara Visualizer (Phase 44), editor: one connection from the music to a number ("React to music"): what it listens to,
 * how much, in which range, from which level on, with which curve, how fast it rises and falls; and a live meter of what
 * it hears and what it makes of it, from the preview's own analysis (the song, or the labelled sample signal).
 */
import { Trash2 } from "lucide-react";
import { useEffect, useId, useRef } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Switch } from "@/components/ui/switch";
import { glide } from "@/lib/visualizer/analysis/features";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { CURVES } from "@/lib/visualizer/scene/curves";
import { targetIn } from "@/lib/visualizer/scene/live";
import { combine, shape } from "@/lib/visualizer/scene/mapping";
import type { NumberParam } from "@/lib/visualizer/scene/schema";
import { addNeeds, SOURCES, sourceById } from "@/lib/visualizer/scene/sources";
import type { Mapping } from "@/lib/visualizer/scene/types";
import { putMapping, removeMapping } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { targetLabel } from "@/lib/viz-app/editor/targets";
import { useEditor } from "./context";
import { BandField } from "./fields/band-field";
import { formatNumber, NumberField } from "./fields/number-field";
import { Refused } from "./parts";
import { TargetPicker } from "./target-picker";
import type { LiveFeed } from "./use-stage";

export const MODE_WORDS: Record<Mapping["mode"], string> = { set: "Sets it", add: "Adds to it", multiply: "Multiplies it" };

export function sourceOptions() {
  return SOURCES.map((s) => ({ value: s.id, label: s.estimated ? `${s.label} (estimated)` : s.label, description: s.help }));
}

/** The range fields of a mode: values of the target for "set", what is added for "add", factors for "multiply". */
export function rangeSpec(mode: Mapping["mode"], spec: NumberParam): Pick<NumberParam, "min" | "max" | "step" | "unit" | "type" | "label"> {
  if (mode === "multiply") return { label: "", min: 0, max: 4, step: 0.01, unit: "×", type: "number" };
  if (mode === "add") {
    const span = spec.max - spec.min;
    return { label: "", min: -span, max: span, step: spec.step, unit: spec.unit, type: "number" };
  }
  return { label: "", min: spec.min, max: spec.max, step: spec.step, unit: spec.unit, type: "number" };
}

/** Two bars: what the source gives now, and what the connection makes of it. Drawn on the analysis loop, not by React. */
export function MappingMeter({ mapping, feed, base, spec, label }: { mapping: Mapping; feed: LiveFeed; base: number; spec: NumberParam; label: string }) {
  const heard = useRef<HTMLSpanElement>(null);
  const made = useRef<HTMLSpanElement>(null);
  const text = useRef<HTMLSpanElement>(null);
  const latest = useRef({ mapping, base, spec });
  useEffect(() => {
    latest.current = { mapping, base, spec };
  });
  useEffect(() => {
    const source = sourceById(mapping.source);
    if (!source) return;
    let level = 0;
    let last = 0;
    let fresh = true;
    const moment = { time: 0, band: mapping.band };
    return feed.listen((frame, now) => {
      const { mapping: m, base: b, spec: s } = latest.current;
      const dt = last ? Math.min(0.1, (now - last) / 1000) : 0;
      last = now;
      moment.time = now / 1000;
      moment.band = m.band;
      const raw = source.read(frame, moment);
      const input = source.kind === "signed" ? (raw + 1) / 2 : raw;
      const wanted = m.enabled ? shape(m, input) : 0;
      if (fresh) level = source.kind === "event" ? 0 : wanted;
      else level += (wanted - level) * glide(dt, (wanted > level ? m.attack : m.release) / 1000 / 2.2);
      fresh = false;
      const value = Math.max(s.min, Math.min(s.max, combine(m, b, level)));
      const share = s.max > s.min ? (value - s.min) / (s.max - s.min) : 0;
      if (heard.current) heard.current.style.width = `${Math.round(Math.max(0, Math.min(1, input)) * 100)}%`;
      if (made.current) made.current.style.width = `${Math.round(share * 100)}%`;
      if (text.current) text.current.textContent = formatNumber(value, s);
    }, addNeeds({}, source.needs));
  }, [feed, mapping.source, mapping.band]);
  const source = sourceById(mapping.source);
  return (
    <div className="grid gap-1.5 rounded-md bg-muted/50 p-2 text-xs" aria-hidden data-testid="viz-mapping-meter">
      <div className="grid grid-cols-[6.5rem_minmax(0,1fr)] items-center gap-2">
        <span className="truncate text-muted-foreground">{source?.label ?? mapping.source}</span>
        <span className="h-1.5 overflow-hidden rounded-full bg-border">
          <span ref={heard} className="block h-full w-0 rounded-full bg-muted-foreground" />
        </span>
      </div>
      <div className="grid grid-cols-[6.5rem_minmax(0,1fr)] items-center gap-2">
        <span className="truncate text-muted-foreground">{label}</span>
        <span className="flex items-center gap-2">
          <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-border">
            <span ref={made} className="block h-full w-0 rounded-full bg-brand" />
          </span>
          <span ref={text} className="w-14 text-right tabular-nums" />
        </span>
      </div>
    </div>
  );
}

export function MappingEditor({ mapping, fixedTarget }: { mapping: Mapping; fixedTarget?: boolean }) {
  const id = useId();
  const { doc, change, feed, refused } = useEditor();
  const found = targetIn(doc.scene, mapping.target, CATALOG);
  const spec = found && (found.spec.type === "number" || found.spec.type === "integer") ? found.spec : null;
  const source = sourceById(mapping.source);
  const key = `mapping:${mapping.id}`;
  const put = (changes: Partial<Mapping>, step?: string) => change((d) => putMapping(d, { ...mapping, ...changes }), step ? `${key}.${step}` : key);
  const label = targetLabel(doc.scene, mapping.target);
  const base = typeof found?.value === "number" ? found.value : (spec?.default ?? 0);
  const range = spec ? rangeSpec(mapping.mode, spec) : null;

  return (
    <div className="grid gap-4" data-testid="viz-mapping-editor">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="flex items-center gap-2 text-sm font-medium">
          <Switch checked={mapping.enabled} onCheckedChange={(enabled) => put({ enabled })} aria-label={`Connection ${source?.label ?? mapping.source} to ${label} on`} />
          {source?.label ?? mapping.source} → {label}
        </label>
        <Button type="button" variant="ghost" size="sm" onClick={() => change((d) => removeMapping(d, mapping.id))}>
          <Trash2 className="size-4" aria-hidden />
          Remove
        </Button>
      </div>
      <Refused messages={problemsAt(refused, key)} />
      {spec && <MappingMeter mapping={mapping} feed={feed} base={base} spec={spec} label={found?.spec.label ?? label} />}
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <label htmlFor={`${id}-source`} className="text-sm font-medium">
            Listens to
          </label>
          <SelectField id={`${id}-source`} value={mapping.source} onValueChange={(next) => put({ source: next, ...(next === "band" && !mapping.band ? { band: { from: 60, to: 150 } } : {}) })} options={sourceOptions()} />
          {source?.estimated && <p className="text-[0.8rem] text-muted-foreground">Worked out from the sound, so it can be off at times.</p>}
          {source?.help && <p className="text-[0.8rem] text-muted-foreground">{source.help}</p>}
        </div>
        {!fixedTarget && <TargetPicker scene={doc.scene} value={mapping.target} onChange={(target) => put({ target })} />}
        <div className="grid gap-1.5">
          <label htmlFor={`${id}-mode`} className="text-sm font-medium">
            What it does
          </label>
          <SelectField
            id={`${id}-mode`}
            value={mapping.mode}
            onValueChange={(mode) => put(mode === "set" ? { mode, min: base, max: spec ? Math.min(spec.max, base + (spec.max - base) / 2) : base } : mode === "add" ? { mode, min: 0, max: spec ? (spec.max - spec.min) / 4 : 1 } : { mode, min: 1, max: 1.3 })}
            options={(Object.keys(MODE_WORDS) as Mapping["mode"][]).map((m) => ({ value: m, label: MODE_WORDS[m] }))}
          />
        </div>
      </div>
      {mapping.source === "band" && <BandField label="Frequency range" value={mapping.band ?? { from: 60, to: 150 }} onChange={(band) => put({ band }, "band")} feed={feed} />}
      {range && (
        <div className="grid gap-4 sm:grid-cols-2">
          <NumberField spec={{ ...range, label: mapping.mode === "set" ? "When it's quiet" : "At the least" }} value={mapping.min} onChange={(min) => put({ min }, "min")} />
          <NumberField spec={{ ...range, label: mapping.mode === "set" ? "When it's loud" : "At the most" }} value={mapping.max} onChange={(max) => put({ max }, "max")} />
        </div>
      )}
      {!spec && <p className="text-sm text-muted-foreground">What it moved isn&apos;t in the preset anymore: choose something else, or remove it.</p>}
      <div className="grid gap-4 sm:grid-cols-2">
        <NumberField spec={{ label: "Amount", min: 0, max: 4, step: 0.05, unit: "×", type: "number", help: "How strongly it listens" }} value={mapping.sensitivity} onChange={(sensitivity) => put({ sensitivity }, "sensitivity")} />
        <NumberField spec={{ label: "From level", min: 0, max: 0.95, step: 0.01, type: "number", help: "Quieter than this counts as nothing" }} value={mapping.threshold} onChange={(threshold) => put({ threshold }, "threshold")} />
        <div className="grid gap-1.5">
          <label htmlFor={`${id}-curve`} className="text-sm font-medium">
            Curve
          </label>
          <SelectField id={`${id}-curve`} value={mapping.curve} onValueChange={(c) => put({ curve: c })} options={CURVES.map((c) => ({ value: c.id, label: c.label }))} />
        </div>
        <label className="flex items-center justify-between gap-3 self-end py-1 text-sm font-medium">
          The other way round
          <Switch checked={mapping.invert} onCheckedChange={(invert) => put({ invert })} />
        </label>
        <NumberField spec={{ label: "Rises in", min: 0, max: 10_000, step: 10, unit: "ms", type: "integer" }} value={mapping.attack} onChange={(attack) => put({ attack }, "attack")} />
        <NumberField spec={{ label: "Falls in", min: 0, max: 10_000, step: 10, unit: "ms", type: "integer" }} value={mapping.release} onChange={(release) => put({ release }, "release")} />
      </div>
      {found?.spec.flash && mapping.attack < 80 && <p className="text-[0.8rem] text-muted-foreground">Rising in less than 80 ms makes it count as flashing for people who avoid that.</p>}
    </div>
  );
}
