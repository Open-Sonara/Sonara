"use client";

/**
 * Sonara Visualizer (Phase 44), editor: what a connection, a node or a timeline track moves. A select grouped by layer,
 * from `movableTargets` (the catalog), so new layers and effects appear by themselves. Shared with the timeline editor
 * (contracts-editor.md).
 */
import { useId, useMemo } from "react";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { Scene } from "@/lib/visualizer/scene/types";
import { movableTargets, type TargetKind, type TargetOption } from "@/lib/viz-app/editor/targets";

const GONE = "__gone__";

export interface TargetPickerProps {
  scene: Scene;
  value: string | null;
  onChange(path: string): void;
  kinds?: readonly TargetKind[];
  label?: string;
  labelHidden?: boolean;
  disabled?: boolean;
  id?: string;
  className?: string;
  /** Other choices than what the music can move (a control's settable values). */
  options?: readonly TargetOption[];
  "aria-describedby"?: string;
  "aria-invalid"?: boolean;
}

export function TargetPicker({ scene, value, onChange, kinds = ["number"], label = "What it moves", labelHidden, disabled, id: given, className, options: listed, ...aria }: TargetPickerProps) {
  const auto = useId();
  const id = given ?? auto;
  const options = useMemo(() => listed ?? movableTargets(scene, undefined, kinds), [scene, kinds, listed]);
  const groups = useMemo(() => {
    const out: { key: string; title: string; items: TargetOption[] }[] = [];
    for (const option of options) {
      const last = out[out.length - 1];
      if (last && last.key === option.groupKey) last.items.push(option);
      else out.push({ key: option.groupKey, title: option.group, items: [option] });
    }
    return out;
  }, [options]);
  const known = value !== null && options.some((o) => o.path === value);
  const current = value === null ? undefined : known ? value : GONE;
  // The trigger says whose value it is ("Northern lights: How many"); the list has the names under headings.
  const chosen = known ? options.find((o) => o.path === value) : undefined;
  return (
    <div className={cn("grid gap-1.5", className)}>
      <label htmlFor={id} className={cn("text-sm font-medium", labelHidden && "sr-only")}>
        {label}
      </label>
      <Select value={current} onValueChange={(v) => v !== GONE && onChange(v)} disabled={disabled}>
        <SelectTrigger id={id} className="w-full min-w-0" {...aria} data-testid="viz-target-picker">
          <SelectValue placeholder="Choose what it moves">{chosen ? `${chosen.group}: ${chosen.label}` : undefined}</SelectValue>
        </SelectTrigger>
        <SelectContent position="popper" className="max-h-80">
          {current === GONE && (
            <SelectItem value={GONE} disabled>
              Something that is gone
            </SelectItem>
          )}
          {groups.map((group) => (
            <SelectGroup key={group.key}>
              <SelectLabel>{group.title}</SelectLabel>
              {group.items.map((option) => (
                <SelectItem key={option.path} value={option.path}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectGroup>
          ))}
          {options.length === 0 && (
            <SelectItem value="__none__" disabled>
              Nothing in this preset can be moved
            </SelectItem>
          )}
        </SelectContent>
      </Select>
    </div>
  );
}
