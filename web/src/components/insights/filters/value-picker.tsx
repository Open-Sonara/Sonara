"use client";

/**
 * Sonara Insights (Phase 43): choosing the values of a filter's field: its options and their names (`useFieldValues`)
 * in the list with a search (`option-picker.tsx`).
 */
import { GONE, valueName } from "@/lib/insights/filters";
import type { DatasetInfo, FieldInfo } from "@/lib/insights/types";
import { rememberNames, useNames } from "@/lib/insights/w4/names";
import { useFieldValues } from "@/lib/insights/w4/use-values";
import { OptionPicker, usePicker } from "./option-picker";

export function nameOfValue(field: FieldInfo, id: string, names: Readonly<Record<string, string>>): string {
  if (field.kind === "entity") return names[id] ?? GONE;
  return field.values.find((v) => v.id === id)?.label ?? names[valueName(field.key, id)] ?? id;
}

export function ValuePicker({
  dataset,
  field,
  value,
  onChange,
  multiple = true,
  invalid,
  describedBy,
}: {
  dataset: DatasetInfo;
  field: FieldInfo;
  value: string[];
  onChange: (value: string[]) => void;
  multiple?: boolean;
  invalid?: boolean;
  describedBy?: string;
}) {
  const names = useNames();
  const picker = usePicker();
  const found = useFieldValues(dataset, field, picker.query, picker.open);
  const entity = field.kind === "entity";
  return (
    <OptionPicker
      label={field.label}
      words={multiple ? `Choose ${entity ? field.label.toLocaleLowerCase() : "values"}` : "Choose"}
      picker={picker}
      found={found}
      value={value}
      nameOf={(id) => nameOfValue(field, id, names)}
      onChange={onChange}
      onTake={(option) => rememberNames({ [entity ? option.id : valueName(field.key, option.id)]: option.label })}
      multiple={multiple}
      // A code that isn't in the data (any more) can still be written: what is imported later may have it.
      typing={field.kind === "choice" && field.values.length === 0}
      invalid={invalid}
      describedBy={describedBy}
      testId="filter-values"
    />
  );
}
