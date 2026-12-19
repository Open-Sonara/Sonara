"use client";

/** Sonara Insights (Phase 43): one value of a filter written in: a number in its unit, a length, a size, a day, a month. */
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import type { FieldInfo, Grain } from "@/lib/insights/types";
import { readLength, readNumber, SIZE_UNITS, sizeUnit, startOfWeek, writeLength } from "@/lib/insights/w4/filter-tree";
import { monthName } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";

interface InputProps {
  field: FieldInfo;
  value: string | number | null;
  onChange: (value: string | number | null) => void;
  label: string;
  invalid?: boolean;
  describedBy?: string;
}

/** Keeps what is typed ("4:") while it isn't a value yet. */
function useTyped(value: number | null, write: (value: number) => string, read: (text: string) => number | null) {
  const [text, setText] = useState(value === null ? "" : write(value));
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if (read(text) !== value) setText(value === null ? "" : write(value));
  }
  return [text, setText, setSeen] as const;
}

const UNIT_SIGNS: Record<string, string> = { percent: "%", bpm: "BPM", lufs: "LUFS", hz: "Hz", kbps: "kbps", days: "days", rating: "of 5" };

function NumberValue({ field, value, onChange, label, invalid, describedBy }: InputProps) {
  const length = field.unit === "ms";
  const read = length ? readLength : readNumber;
  const [text, setText, setSeen] = useTyped(typeof value === "number" ? value : null, length ? writeLength : String, read);
  const sign = length ? "m:ss" : field.unit ? UNIT_SIGNS[field.unit] : undefined;
  return (
    <div className="relative w-full min-w-0 sm:w-36">
      <Input
        value={text}
        inputMode={length ? "text" : "decimal"}
        placeholder={length ? "4:30" : undefined}
        aria-label={sign ? `${label} (${length ? "minutes:seconds" : sign})` : label}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        className={cn("tabular-nums", sign && "pr-14")}
        onChange={(e) => {
          const next = read(e.target.value);
          setText(e.target.value);
          setSeen(next);
          onChange(next);
        }}
      />
      {sign && (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
          {sign}
        </span>
      )}
    </div>
  );
}

function SizeValue({ value, onChange, label, invalid, describedBy }: InputProps) {
  const [unit, setUnit] = useState<(typeof SIZE_UNITS)[number]>(() => (typeof value === "number" && value > 0 ? sizeUnit(value) : SIZE_UNITS[0]));
  const read = (text: string) => {
    const n = readNumber(text);
    return n === null ? null : Math.round(n * unit.bytes);
  };
  const [text, setText, setSeen] = useTyped(typeof value === "number" ? value : null, (v) => String(Math.round((v / unit.bytes) * 100) / 100), read);
  return (
    <div className="flex min-w-0 gap-2">
      <Input
        value={text}
        inputMode="decimal"
        aria-label={label}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        className="w-28 tabular-nums"
        onChange={(e) => {
          setText(e.target.value);
          setSeen(read(e.target.value));
          onChange(read(e.target.value));
        }}
      />
      <SelectField
        aria-label={`${label}: unit`}
        className="w-20"
        value={unit.id}
        onValueChange={(id) => {
          const next = SIZE_UNITS.find((u) => u.id === id) ?? SIZE_UNITS[0];
          const n = readNumber(text);
          setUnit(next);
          if (n !== null) {
            setSeen(Math.round(n * next.bytes));
            onChange(Math.round(n * next.bytes));
          }
        }}
        options={SIZE_UNITS.map((u) => ({ value: u.id, label: u.label }))}
      />
    </div>
  );
}

// --- times ------------------------------------------------------------------------------------------------------------------

const YEAR = /^(?:19|20)\d{2}$/;

/** A month, a quarter or a year: the part of the year in a list, the year written. */
function PartOfYear({ grain, value, onChange, label, invalid, describedBy }: Omit<InputProps, "field"> & { grain: Grain }) {
  const read = /^(\d{4})(?:-(.+))?$/.exec(String(value ?? ""));
  const [part, setPart] = useState(read?.[2] ?? (grain === "month" ? "01" : grain === "quarter" ? "Q1" : ""));
  const [year, setYear] = useState(read?.[1] ?? "");
  const send = (p: string, y: string) => onChange(YEAR.test(y) ? (grain === "year" ? y : `${y}-${p}`) : null);
  const parts =
    grain === "month"
      ? Array.from({ length: 12 }, (_, i) => ({ value: String(i + 1).padStart(2, "0"), label: monthName(i + 1) }))
      : [1, 2, 3, 4].map((q) => ({ value: `Q${q}`, label: `Q${q}` }));
  return (
    <div className="flex min-w-0 gap-2" role="group" aria-label={label}>
      {grain !== "year" && (
        <SelectField
          aria-label={grain === "month" ? "Month" : "Quarter"}
          className={grain === "month" ? "w-36" : "w-20"}
          value={part}
          onValueChange={(next) => {
            setPart(next);
            send(next, year);
          }}
          options={parts}
        />
      )}
      <Input
        aria-label="Year"
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        inputMode="numeric"
        maxLength={4}
        placeholder="2026"
        className="w-20 tabular-nums"
        value={year}
        onChange={(e) => {
          const next = e.target.value.replace(/\D/g, "");
          setYear(next);
          send(part, next);
        }}
      />
    </div>
  );
}

function TimeValue({ field, value, onChange, label, invalid, describedBy, weekStarts }: InputProps & { weekStarts: string }) {
  if (field.grain === "day" || field.grain === "week" || !field.grain)
    return (
      <Input
        type="date"
        aria-label={field.grain === "week" ? `${label}: a day in the week` : label}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        className="w-40"
        value={typeof value === "string" ? value : ""}
        onChange={(e) => onChange(/^\d{4}-\d{2}-\d{2}$/.test(e.target.value) ? (field.grain === "week" ? startOfWeek(e.target.value, weekStarts) : e.target.value) : null)}
      />
    );
  return <PartOfYear key={field.grain} grain={field.grain} value={value} onChange={onChange} label={label} invalid={invalid} describedBy={describedBy} />;
}

export function WrittenValue({ weekStarts, ...props }: InputProps & { weekStarts: string }) {
  if (props.field.kind === "time") return <TimeValue {...props} weekStarts={weekStarts} />;
  if (props.field.kind === "number") return props.field.unit === "bytes" ? <SizeValue {...props} /> : <NumberValue {...props} />;
  return (
    <Input
      aria-label={props.label}
      aria-invalid={props.invalid || undefined}
      aria-describedby={props.describedBy}
      maxLength={200}
      className="w-full min-w-0 sm:w-64"
      value={typeof props.value === "string" ? props.value : ""}
      onChange={(e) => props.onChange(e.target.value || null)}
    />
  );
}
