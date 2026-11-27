"use client";

import type { FieldControlProps } from "@/components/ui/form-field";
import type { Tri } from "@/lib/metadata/edit";
import { cn } from "@/lib/utils";

const ORDER: Tri[] = ["yes", "no", "unknown"];

/** Segmented yes / no / unknown control (a radio group). */
export function TriStateField({
  value,
  onChange,
  labels,
  id,
  ...aria
}: Partial<FieldControlProps> & { value: Tri; onChange: (value: Tri) => void; labels: Record<Tri, string> }) {
  return (
    <div
      id={id}
      role="radiogroup"
      aria-describedby={aria["aria-describedby"]}
      aria-invalid={aria["aria-invalid"]}
      className="inline-flex w-fit rounded-lg border bg-background/40 p-0.5"
      onKeyDown={(e) => {
        if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
        e.preventDefault();
        const next = ORDER[(ORDER.indexOf(value) + (e.key === "ArrowRight" ? 1 : ORDER.length - 1)) % ORDER.length];
        onChange(next);
        (e.currentTarget.querySelector(`[data-value="${next}"]`) as HTMLElement | null)?.focus();
      }}
    >
      {ORDER.map((option) => (
        <button
          key={option}
          type="button"
          role="radio"
          aria-checked={value === option}
          tabIndex={value === option ? 0 : -1}
          data-value={option}
          onClick={() => onChange(option)}
          className={cn(
            "h-7 rounded-md px-3 text-xs font-medium outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
            value === option ? "bg-accent text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {labels[option]}
        </button>
      ))}
    </div>
  );
}
