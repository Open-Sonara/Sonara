"use client";

import { useState, type ComponentProps } from "react";
import { cn } from "@/lib/utils";
import type { FieldControlProps } from "./form-field";
import { Input } from "./input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./select";
import { Textarea } from "./textarea";

export interface Option<T extends string = string> {
  value: T;
  label: string;
  description?: string;
}

/** Accessible select bound to FormField control props. */
export function SelectField<T extends string>({
  value,
  onValueChange,
  options,
  placeholder,
  className,
  disabled,
  ...control
}: Partial<FieldControlProps> & {
  value: T;
  onValueChange: (value: T) => void;
  options: Option<T>[];
  placeholder?: string;
  className?: string;
  disabled?: boolean;
}) {
  return (
    <Select value={value} onValueChange={(v) => onValueChange(v as T)} disabled={disabled}>
      <SelectTrigger className={cn("w-full min-w-0", className)} {...control}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/**
 * Numeric input that tolerates an empty/partial value while typing.
 * Emits NaN for an empty field so validators can report it.
 */
export function NumberInput({
  value,
  onValueChange,
  suffix,
  className,
  ...props
}: Omit<ComponentProps<typeof Input>, "value" | "onChange" | "type"> & {
  value: number | null;
  onValueChange: (value: number) => void;
  suffix?: string;
}) {
  const external = value === null || Number.isNaN(value) ? "" : String(value);
  const [text, setText] = useState(external);
  const [lastExternal, setLastExternal] = useState(external);
  if (external !== lastExternal) {
    // Sync when the value changes from outside (reset, server data).
    setLastExternal(external);
    if (Number(text) !== value) setText(external);
  }
  return (
    <div className={cn("relative", className)}>
      <Input
        {...props}
        type="text"
        inputMode="decimal"
        value={text}
        onChange={(event) => {
          const next = event.target.value.replace(/[^\d.]/g, "");
          setText(next);
          onValueChange(next === "" ? Number.NaN : Number(next));
        }}
        className={cn(suffix && "pr-14", "tabular-nums")}
      />
      {suffix && (
        <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
          {suffix}
        </span>
      )}
    </div>
  );
}

/**
 * Textarea editing a list of strings, one per line. Keeps the raw text while
 * typing (so blank lines can be added) and emits the trimmed, non-empty lines.
 */
export function ListTextarea({
  value,
  onValueChange,
  className,
  ...props
}: Omit<ComponentProps<"textarea">, "value" | "onChange"> & {
  value: string[];
  onValueChange: (value: string[]) => void;
}) {
  const joined = value.join("\n");
  const [text, setText] = useState(joined);
  const [lastJoined, setLastJoined] = useState(joined);
  if (joined !== lastJoined) {
    setLastJoined(joined);
    if (toLines(text).join("\n") !== joined) setText(joined);
  }
  return (
    <Textarea
      {...props}
      className={className}
      value={text}
      onChange={(event) => {
        setText(event.target.value);
        onValueChange(toLines(event.target.value));
      }}
    />
  );
}

function toLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}
