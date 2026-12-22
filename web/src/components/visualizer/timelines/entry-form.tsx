"use client";

/**
 * Sonara Visualizer (Phase 44): the one selected entry of a timeline, with exact fields: a marker (time, end, kind, name),
 * a key of a track (time, value, how it gets there) or a proposal of the stored analysis (take it or dismiss it). The same
 * form serves the strip and the text list, so on a phone or with a screen reader everything can be changed one entry at a
 * time.
 */
import { Check, Crosshair, Plus, Trash2, X } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { cn } from "@/lib/utils";
import { formatTime, isChoiceTarget, parseTime, removeKey, removeMarker, round, type Selection, updateKey, updateMarker } from "@/lib/viz-app/timelines/edit";
import type { TimelineEngine } from "@/lib/viz-app/timelines/engine";
import { formatValue, type TimelineTarget, targetName } from "@/lib/viz-app/timelines/targets";
import type { Marker, TimelineDocument } from "@/lib/visualizer/scene/types";

export interface ChoiceOption {
  value: string;
  label: string;
}

export interface EntryContext {
  doc: TimelineDocument;
  length: number;
  engine: TimelineEngine;
  readOnly: boolean;
  proposals: readonly Marker[];
  describe(path: string): TimelineTarget & { known: boolean };
  /** What a preset, colors or transition key can say. */
  choices(target: "preset" | "palette" | "transition"): ChoiceOption[];
  change(next: TimelineDocument, key?: string | null): void;
  select(selection: Selection | null): void;
  seek(seconds: number): void;
  accept(proposal: Marker): void;
  dismiss(proposal: Marker): void;
}

/** A time typed exactly: "1:05.2", "65.2". Takes it on Enter and when leaving the field; ↑/↓ a tenth (Shift: a second). */
export function TimeField({ label, value, onCommit, min = 0, max, disabled, optional, testId }: { label: string; value: number | null; onCommit(seconds: number | null): void; min?: number; max: number; disabled?: boolean; optional?: boolean; testId?: string }) {
  const shown = value === null ? "" : formatTime(value, 3);
  const [text, setText] = useState(shown);
  const [error, setError] = useState<string | null>(null);
  const [last, setLast] = useState(shown);
  if (shown !== last) {
    setLast(shown);
    setText(shown);
    setError(null);
  }
  const take = (raw: string) => {
    if (optional && raw.trim() === "") {
      setError(null);
      if (value !== null) onCommit(null);
      return;
    }
    const seconds = parseTime(raw);
    if (seconds === null) {
      setError("Write a time like 1:05.2 or 65.2.");
      return;
    }
    if (seconds < min || seconds > max) {
      setError(`Between ${formatTime(min)} and ${formatTime(max)}.`);
      return;
    }
    setError(null);
    if (seconds !== value) onCommit(seconds);
    else setText(shown);
  };
  const keys = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      take(text);
    } else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && value !== null) {
      e.preventDefault();
      const step = e.shiftKey ? 1 : 0.1;
      const next = round(Math.max(min, Math.min(max, value + (e.key === "ArrowUp" ? step : -step))));
      if (next !== value) onCommit(next);
    } else if (e.key === "Escape" && text !== shown) {
      e.stopPropagation();
      setText(shown);
      setError(null);
    }
  };
  return (
    <FormField label={label} error={error} optional={optional}>
      {(control) => (
        <Input {...control} value={text} disabled={disabled} inputMode="decimal" autoComplete="off" spellCheck={false} placeholder={optional ? "None" : undefined} onChange={(e) => setText(e.target.value)} onBlur={() => take(text)} onKeyDown={keys} className="tabular-nums" data-testid={testId} />
      )}
    </FormField>
  );
}

/** A number typed or nudged, within the parameter's range. */
function NumberField({ target, value, onCommit, disabled }: { target: TimelineTarget; value: number; onCommit(value: number): void; disabled?: boolean }) {
  const shown = String(Number(value.toFixed(4)));
  const [text, setText] = useState(shown);
  const [error, setError] = useState<string | null>(null);
  const [last, setLast] = useState(shown);
  if (shown !== last) {
    setLast(shown);
    setText(shown);
    setError(null);
  }
  const take = (raw: string) => {
    const n = Number(raw.trim().replace(",", "."));
    if (raw.trim() === "" || !Number.isFinite(n)) {
      setError("Write a number.");
      return;
    }
    const clamped = Math.max(target.min, Math.min(target.max, n));
    setError(clamped !== n ? `Between ${formatValue(target, target.min)} and ${formatValue(target, target.max)}: it’s ${formatValue(target, clamped)} now.` : null);
    if (clamped !== value) onCommit(clamped);
    else setText(shown);
  };
  const step = target.step > 0 ? target.step : 0.01;
  return (
    <FormField label="Value" error={error} hint={`From ${formatValue(target, target.min)} to ${formatValue(target, target.max)}.`}>
      {(control) => (
        <Input
          {...control}
          value={text}
          disabled={disabled}
          inputMode="decimal"
          autoComplete="off"
          onChange={(e) => setText(e.target.value)}
          onBlur={() => take(text)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              take(text);
            } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
              e.preventDefault();
              const delta = (e.shiftKey ? 10 : 1) * step * (e.key === "ArrowUp" ? 1 : -1);
              const next = Math.max(target.min, Math.min(target.max, Math.round((value + delta) / step) * step));
              onCommit(Number(next.toFixed(6)));
            }
          }}
          className="tabular-nums"
          data-testid="viz-key-value"
        />
      )}
    </FormField>
  );
}

const HEX = /^#[0-9a-f]{6}$/i;

/** A colors key: where the colors come from, or 2–6 colors of one's own. */
function PaletteField({ value, options, onCommit, disabled }: { value: string; options: ChoiceOption[]; onCommit(value: string): void; disabled?: boolean }) {
  const own = value.includes("#");
  const colors = own ? value.split(",").map((c) => c.trim()).filter((c) => HEX.test(c)) : [];
  const id = useId();
  return (
    <div className="grid gap-3">
      <FormField label="Colors">
        {(control) => (
          <SelectField
            {...control}
            value={own ? "custom" : value}
            onValueChange={(v) => onCommit(v === "custom" ? (colors.length >= 2 ? colors.join(",") : "#7c5cff,#22d3ee,#f472b6") : v)}
            options={[...options, { value: "custom", label: "Colors of your own" }]}
            disabled={disabled}
          />
        )}
      </FormField>
      {own && (
        <fieldset className="grid gap-2" aria-describedby={`${id}-hint`}>
          <legend className="text-sm font-medium">Your colors</legend>
          <div className="flex flex-wrap items-center gap-2">
            {colors.map((c, i) => (
              <span key={i} className="flex items-center gap-1">
                <input
                  type="color"
                  value={c}
                  disabled={disabled}
                  aria-label={`Color ${i + 1}`}
                  className="h-8 w-10 cursor-pointer rounded-md border bg-transparent p-0.5"
                  onChange={(e) => onCommit(colors.map((x, j) => (j === i ? e.target.value : x)).join(","))}
                />
                {colors.length > 2 && !disabled && (
                  <Button size="icon-sm" variant="ghost" aria-label={`Remove color ${i + 1}`} onClick={() => onCommit(colors.filter((_, j) => j !== i).join(","))}>
                    <X aria-hidden />
                  </Button>
                )}
              </span>
            ))}
            {colors.length < 6 && !disabled && (
              <Button size="sm" variant="outline" onClick={() => onCommit([...colors, colors.at(-1) ?? "#ffffff"].join(","))}>
                <Plus aria-hidden /> Color
              </Button>
            )}
          </div>
          <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
            Two to six colors.
          </p>
        </fieldset>
      )}
    </div>
  );
}

function confidenceText(confidence: number | undefined): string {
  if (confidence === undefined) return "Estimated";
  return confidence >= 0.7 ? "Estimated, likely" : confidence >= 0.4 ? "Estimated, possible" : "Estimated, a guess";
}

function Actions({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap gap-2 pt-1">{children}</div>;
}

export function EntryForm({ selection, context, confidence, className }: { selection: Selection; context: EntryContext; confidence?: (proposal: Marker) => number | undefined; className?: string }) {
  const { doc, length, engine, readOnly } = context;
  if (selection.kind === "proposal") {
    const p = context.proposals.find((m) => m.id === selection.id);
    if (!p) return null;
    return (
      <div className={cn("grid gap-3", className)} data-testid="viz-entry-form">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{p.label}</h3>
          <ToneBadge tone="neutral">{confidenceText(confidence?.(p))}</ToneBadge>
        </div>
        <p className="text-sm text-muted-foreground">
          From {formatTime(p.time, 1)}
          {p.end !== undefined ? ` to ${formatTime(p.end, 1)}` : ""}. The stored analysis heard this part; it can be wrong. Taken, it stays marked as estimated until you change it.
        </p>
        <Actions>
          {!readOnly && (
            <>
              <Button size="sm" onClick={() => context.accept(p)} data-testid="viz-proposal-accept">
                <Check aria-hidden /> Take it
              </Button>
              <Button size="sm" variant="outline" onClick={() => context.dismiss(p)} data-testid="viz-proposal-dismiss">
                <X aria-hidden /> Dismiss
              </Button>
            </>
          )}
          <Button size="sm" variant="ghost" onClick={() => context.seek(p.time)}>
            <Crosshair aria-hidden /> Go there
          </Button>
        </Actions>
      </div>
    );
  }
  if (selection.kind === "marker") {
    const m = doc.markers.find((x) => x.id === selection.id);
    if (!m) return null;
    const set = (patch: Parameters<typeof updateMarker>[2], key: string | null = null) => context.change(updateMarker(doc, m.id, patch), key);
    return (
      <div className={cn("grid gap-3", className)} data-testid="viz-entry-form">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">Marker</h3>
          {m.basis === "estimated" && <ToneBadge tone="neutral">Estimated</ToneBadge>}
        </div>
        {m.basis === "estimated" && <p className="text-xs text-muted-foreground">Taken from the stored analysis. Change it and it’s yours.</p>}
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Kind">
            {(control) => <SelectField {...control} value={m.kind} onValueChange={(kind) => set({ kind })} options={engine.markerKinds.map((k) => ({ value: k.id, label: k.label }))} disabled={readOnly} />}
          </FormField>
          <FormField label="Name" optional hint="Up to 60 characters.">
            {(control) => <Input {...control} value={m.label} maxLength={60} disabled={readOnly} onChange={(e) => set({ label: e.target.value }, `label:${m.id}`)} data-testid="viz-marker-name" />}
          </FormField>
          <TimeField label="Starts at" value={m.time} max={m.end ?? length} disabled={readOnly} onCommit={(t) => t !== null && set({ time: t })} testId="viz-marker-time" />
          <TimeField label="Ends at" value={m.end ?? null} min={m.time} max={length} optional disabled={readOnly} onCommit={(t) => set({ end: t })} testId="viz-marker-end" />
        </div>
        <Actions>
          <Button size="sm" variant="ghost" onClick={() => context.seek(m.time)}>
            <Crosshair aria-hidden /> Go there
          </Button>
          {!readOnly && (
            <Button
              size="sm"
              variant="ghost"
              className="text-destructive hover:text-destructive"
              onClick={() => {
                context.change(removeMarker(doc, m.id));
                context.select(null);
              }}
              data-testid="viz-entry-delete"
            >
              <Trash2 aria-hidden /> Delete marker
            </Button>
          )}
        </Actions>
      </div>
    );
  }
  const track = doc.tracks.find((t) => t.id === selection.track);
  const key = track?.keys[selection.index];
  if (!track || !key) return null;
  const target = context.describe(track.target);
  const set = (patch: Parameters<typeof updateKey>[3]) => {
    const next = updateKey(doc, track.id, selection.index, patch);
    context.change(next.doc);
    if (next.index !== selection.index) context.select({ kind: "key", track: track.id, index: next.index });
  };
  const choice = isChoiceTarget(track.target) ? track.target : null;
  return (
    <div className={cn("grid gap-3", className)} data-testid="viz-entry-form">
      <h3 className="text-sm font-semibold">{targetName(target)}</h3>
      {!target.known && <p className="text-xs text-muted-foreground">{target.help}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        <TimeField label="At" value={key.time} max={length} disabled={readOnly} onCommit={(t) => t !== null && set({ time: t })} testId="viz-key-time" />
        {choice === "palette" ? (
          <PaletteField value={String(key.value)} options={context.choices("palette")} disabled={readOnly} onCommit={(value) => set({ value })} />
        ) : choice ? (
          <FormField label={target.label}>
            {(control) => {
              const options = context.choices(choice);
              const value = String(key.value);
              const all = options.some((o) => o.value === value) ? options : [{ value, label: choice === "preset" ? "A preset that isn’t there" : value }, ...options];
              return <SelectField {...control} value={value} onValueChange={(v) => set({ value: v })} options={all} disabled={readOnly} />;
            }}
          </FormField>
        ) : target.kind === "switch" ? (
          <SwitchField value={Number(key.value) >= 0.5} disabled={readOnly} onCommit={(on) => set({ value: on ? 1 : 0 })} />
        ) : (
          <NumberField target={target} value={Number(key.value)} disabled={readOnly} onCommit={(value) => set({ value })} />
        )}
        {!choice && target.kind !== "switch" && (
          <FormField label="Getting there" hint="How the value moves from the key before.">
            {(control) => <SelectField {...control} value={key.ease} onValueChange={(ease) => set({ ease })} options={engine.eases.map((e) => ({ value: e.id, label: e.label }))} disabled={readOnly} />}
          </FormField>
        )}
      </div>
      <Actions>
        <Button size="sm" variant="ghost" onClick={() => context.seek(key.time)}>
          <Crosshair aria-hidden /> Go there
        </Button>
        {!readOnly && (
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive hover:text-destructive"
            onClick={() => {
              context.change(removeKey(doc, track.id, selection.index));
              context.select(null);
            }}
            data-testid="viz-entry-delete"
          >
            <Trash2 aria-hidden /> Delete key
          </Button>
        )}
      </Actions>
    </div>
  );
}

function SwitchField({ value, onCommit, disabled }: { value: boolean; onCommit(on: boolean): void; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="grid content-start gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        Value
      </label>
      <div className="flex h-8 items-center gap-2">
        <Switch id={id} checked={value} disabled={disabled} onCheckedChange={onCommit} />
        <span className="text-sm text-muted-foreground">{value ? "On" : "Off"}</span>
      </div>
    </div>
  );
}
