"use client";

/** Sonara Insights (Phase 43), W5: one of a few, with what each means. */
import { useId } from "react";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { cn } from "@/lib/utils";

export function Choice<T extends string>({ label, value, onChange, options }: { label: string; value: T; onChange: (value: T) => void; options: { value: T; label: string; detail: string; disabled?: boolean }[] }) {
  const id = useId();
  return (
    <div className="grid content-start gap-2">
      <p id={`${id}-label`} className="text-sm font-medium">
        {label}
      </p>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} aria-labelledby={`${id}-label`} className="grid gap-2">
        {options.map((o) => (
          <div key={o.value} className={cn("flex items-start gap-2", o.disabled && "opacity-60")}>
            <RadioGroupItem value={o.value} id={`${id}-${o.value}`} className="mt-0.5" disabled={o.disabled} aria-describedby={`${id}-${o.value}-detail`} />
            <div className="grid gap-0.5">
              <Label htmlFor={`${id}-${o.value}`} className="font-normal">
                {o.label}
              </Label>
              <p id={`${id}-${o.value}-detail`} className="text-[0.8rem] text-pretty text-muted-foreground">
                {o.detail}
              </p>
            </div>
          </div>
        ))}
      </RadioGroup>
    </div>
  );
}
