"use client";

/** Sonara Visualizer (Phase 44), editor: a number of a preset: a slider for the feel of it, a field for the exact value. */
import { AudioLines } from "lucide-react";
import { useId, useState } from "react";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { cn } from "@/lib/utils";
import type { NumberParam } from "@/lib/visualizer/scene/schema";

/** Decimals that fit a step. */
export function decimalsOf(step: number): number {
  return step >= 1 ? 0 : step >= 0.1 ? 1 : step >= 0.01 ? 2 : 3;
}

export function formatNumber(value: number, spec: Pick<NumberParam, "step" | "unit">): string {
  const text = value.toFixed(decimalsOf(spec.step)).replace(/\.0+$|(\.\d*?)0+$/, "$1");
  if (!spec.unit) return text;
  return spec.unit === "%" || spec.unit === "°" || spec.unit === "×" ? `${text}${spec.unit}` : `${text} ${spec.unit}`;
}

export interface NumberFieldProps {
  spec: Pick<NumberParam, "label" | "min" | "max" | "step" | "unit" | "help" | "type">;
  value: number;
  /** `final`: the person let go (a step of its own); while dragging it is false. */
  onChange(value: number, final: boolean): void;
  /** Sentences of the server about this field. */
  problems?: readonly string[];
  /** "React to music" for this number, when it can be moved. */
  onReact?: () => void;
  /** What moves it now ("Bass"), shown beside the label. */
  movedBy?: string | null;
  reacting?: boolean;
  disabled?: boolean;
  testId?: string;
  /** Shown instead of the label, e.g. inside a control's own row. */
  label?: string;
  /** Without the slider (ranges where a straight slider says little, like 20 Hz–20 kHz). */
  slider?: boolean;
}

export function NumberField({ spec, value, onChange, problems = [], onReact, movedBy, reacting, disabled, testId, label, slider = true }: NumberFieldProps) {
  const id = useId();
  const [text, setText] = useState<string | null>(null);
  const shown = formatNumber(value, spec);
  const name = label ?? spec.label;
  const commit = () => {
    if (text === null) return;
    const n = Number(text.replace(",", "."));
    setText(null);
    if (Number.isFinite(n)) onChange(Math.max(spec.min, Math.min(spec.max, spec.type === "integer" ? Math.round(n) : n)), true);
  };
  const help = spec.help ? `${id}-help` : undefined;
  const error = problems.length ? `${id}-error` : undefined;
  return (
    <div className="grid gap-1.5" data-testid={testId}>
      <div className="flex min-h-6 items-center justify-between gap-2">
        <label id={`${id}-label`} htmlFor={`${id}-input`} className="min-w-0 text-sm font-medium">
          {name}
          {movedBy && <span className="ml-1.5 text-xs font-normal text-muted-foreground">· moves with {movedBy}</span>}
        </label>
        {onReact && (
          <button
            type="button"
            onClick={onReact}
            aria-pressed={reacting}
            aria-label={`React to music: ${name}`}
            title="React to music"
            className={cn(
              "inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
              (movedBy || reacting) && "text-brand",
            )}
            data-testid="viz-react-toggle"
          >
            <AudioLines className="size-4" aria-hidden />
          </button>
        )}
      </div>
      <div className="flex items-center gap-3">
        {slider && <Slider
          className="min-w-0 flex-1"
          min={spec.min}
          max={spec.max}
          step={spec.step}
          value={[value]}
          disabled={disabled}
          onValueChange={([v]) => onChange(v, false)}
          onValueCommit={([v]) => onChange(v, true)}
          thumbProps={{ "aria-labelledby": `${id}-label`, "aria-valuetext": shown, ...(help || error ? { "aria-describedby": [error, help].filter(Boolean).join(" ") } : {}) }}
        />}
        <Input
          id={`${id}-input`}
          className={cn("h-8 shrink-0 text-right tabular-nums", slider ? "w-[5.5rem]" : "w-full")}
          inputMode="decimal"
          value={text ?? shown.replace(/[^\d.,-]/g, "")}
          disabled={disabled}
          aria-invalid={problems.length ? true : undefined}
          aria-describedby={[error, help].filter(Boolean).join(" ") || undefined}
          onChange={(e) => setText(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") commit();
            if (e.key === "Escape") setText(null);
          }}
        />
      </div>
      {problems.length > 0 && (
        <p id={error} className="text-[0.8rem] text-destructive" role="alert">
          {problems.join(" ")}
        </p>
      )}
      {spec.help && (
        <p id={help} className="text-[0.8rem] text-muted-foreground">
          {spec.help}
        </p>
      )}
    </div>
  );
}
