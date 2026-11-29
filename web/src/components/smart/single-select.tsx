"use client";

import { Check, ChevronsUpDown } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

export interface SelectOption {
  value: string;
  label: string;
  /** Indentation level (genre tree). */
  depth?: number;
  /** Section heading shown before the first option of a group. */
  group?: string;
  hint?: string;
}

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();

/**
 * A searchable single-choice combobox. With `onQueryChange` the parent does
 * the searching (e.g. artists from the API) and passes the results as options.
 */
export function SingleSelect({
  value,
  onChange,
  options,
  placeholder,
  label,
  selectedLabel,
  loading,
  onQueryChange,
  emptyText = "Nothing matches.",
  invalid,
  className,
  nameWithValue = false,
}: {
  value: string | null;
  onChange: (value: string, option: SelectOption) => void;
  options: SelectOption[];
  placeholder: string;
  /** Accessible name for the trigger. */
  label: string;
  /** Label for the current value when it isn't among the options (async search). */
  selectedLabel?: string;
  loading?: boolean;
  onQueryChange?: (query: string) => void;
  emptyText?: string;
  invalid?: boolean;
  className?: string;
  /**
   * Name the trigger "label: shown text" instead of just "label", so the visible text is part of its accessible name
   * (WCAG 2.5.3) where the label isn't shown next to it.
   */
  nameWithValue?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const current = options.find((o) => o.value === value);
  const shown = onQueryChange ? options : options.filter((o) => fold(o.label).includes(fold(query.trim())));
  const text = current?.label ?? selectedLabel ?? (value ? value : null);
  let lastGroup: string | undefined;
  return (
    <Popover
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) {
          setQuery("");
          onQueryChange?.("");
        }
      }}
    >
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          className={cn("w-full min-w-0 justify-between font-normal", className)}
          aria-label={nameWithValue ? `${label}: ${text ?? placeholder}` : label}
          aria-invalid={invalid || undefined}
        >
          <span className={cn("truncate", !text && "text-muted-foreground")}>{text ?? placeholder}</span>
          <ChevronsUpDown className="size-4 shrink-0 opacity-60" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[min(20rem,calc(100vw-2rem))] p-2">
        <Input
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            onQueryChange?.(e.target.value);
          }}
          placeholder="Search"
          aria-label={`Search: ${label}`}
          autoFocus
          className="mb-2"
        />
        <ul className="max-h-64 overflow-y-auto" role="listbox" aria-label={label}>
          {loading ? (
            <li className="px-2 py-3 text-center text-sm text-muted-foreground">Searching…</li>
          ) : shown.length === 0 ? (
            <li className="px-2 py-3 text-center text-sm text-muted-foreground">{onQueryChange && !query.trim() ? "Type to search." : emptyText}</li>
          ) : (
            shown.map((o) => {
              const heading = o.group && o.group !== lastGroup ? o.group : null;
              lastGroup = o.group;
              const selected = o.value === value;
              return (
                <li key={o.value} role="presentation">
                  {heading && <p className="px-2 pb-1 pt-2 text-[0.65rem] font-semibold uppercase tracking-wide text-muted-foreground">{heading}</p>}
                  <div
                    role="option"
                    aria-selected={selected}
                    tabIndex={0}
                    onClick={() => {
                      onChange(o.value, o);
                      setOpen(false);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onChange(o.value, o);
                        setOpen(false);
                      }
                    }}
                    className="flex cursor-pointer items-center gap-2 rounded-md py-1.5 pr-2 text-sm outline-none hover:bg-accent focus-visible:bg-accent"
                    style={{ paddingLeft: `${0.5 + (o.depth ?? 0) * 0.9}rem` }}
                  >
                    <Check className={cn("size-4 shrink-0", selected ? "text-brand" : "invisible")} aria-hidden />
                    <span className="min-w-0 flex-1 truncate">{o.label}</span>
                    {o.hint && <span className="shrink-0 text-xs text-muted-foreground">{o.hint}</span>}
                  </div>
                </li>
              );
            })
          )}
        </ul>
      </PopoverContent>
    </Popover>
  );
}
