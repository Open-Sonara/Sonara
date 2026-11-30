"use client";

import { useState, type KeyboardEvent } from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, v));

/** "−3,5" and "-3.5" both read as −3.5. */
export function parseNumber(text: string): number {
  const cleaned = text.trim().replace(/[−–]/g, "-").replace(",", ".").replace(/\s*(k?hz|db)$/i, "");
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(cleaned)) return Number.NaN;
  return Number(cleaned);
}

/**
 * An exact value for a band (frequency, gain, Q, preamp). Typing is free; the value is checked and kept within its
 * range when the field is left or Enter is pressed (Escape puts the last value back). Up and down arrows step it
 * (Shift: ten steps).
 */
export function EqNumberField({
  value,
  onCommit,
  min,
  max,
  step,
  digits,
  suffix,
  label,
  id,
  disabled,
  className,
  describedBy,
}: {
  value: number;
  onCommit: (value: number) => void;
  min: number;
  max: number;
  step: number;
  digits: number;
  suffix?: string;
  label: string;
  id?: string;
  disabled?: boolean;
  className?: string;
  describedBy?: string;
}) {
  const shown = String(Math.round(value * 10 ** digits) / 10 ** digits);
  const [text, setText] = useState(shown);
  const [last, setLast] = useState(shown);
  if (shown !== last) {
    // The value changed elsewhere (a drag on the curve, a preset): show it.
    setLast(shown);
    setText(shown);
  }
  const round = (v: number) => Math.round(clamp(v, min, max) * 10 ** digits) / 10 ** digits;
  const commit = () => {
    const parsed = parseNumber(text);
    if (Number.isNaN(parsed)) {
      setText(shown);
      return;
    }
    const next = round(parsed);
    setText(String(next));
    if (next !== value) onCommit(next);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault();
      commit();
    } else if (event.key === "Escape" && text !== shown) {
      event.preventDefault();
      event.stopPropagation();
      setText(shown);
    } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      const next = round(value + (event.key === "ArrowUp" ? 1 : -1) * step * (event.shiftKey ? 10 : 1));
      if (next !== value) onCommit(next);
    }
  };
  return (
    <div className={cn("relative min-w-0", className)}>
      <Input
        id={id}
        type="text"
        inputMode="decimal"
        aria-label={label}
        aria-describedby={describedBy}
        value={text}
        disabled={disabled}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={onKeyDown}
        className={cn("h-8 tabular-nums", suffix && "pr-9")}
        autoComplete="off"
        spellCheck={false}
      />
      {suffix && <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs text-muted-foreground">{suffix}</span>}
    </div>
  );
}
