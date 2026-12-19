"use client";

/**
 * Sonara Insights (Phase 43): choosing from a list with a search in it, one or several. Arrow keys move, Enter takes or
 * leaves a value, the search keeps the focus. Where the options come from is the caller's: a filter's field
 * (`value-picker.tsx`) or the plays somebody wants to delete (`../privacy/choice-fields.tsx`).
 */
import { Check, ChevronsUpDown, X } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { matchesText, type FieldValues, type ValueOption } from "@/lib/insights/w4/use-values";
import { cn } from "@/lib/utils";

const CHIPS = 12;

/** Whether the list is open and what is typed into its search: the options may depend on both. */
export function usePicker() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  return { open, setOpen, query, setQuery };
}

export interface OptionPickerProps {
  /** What is chosen here: "Artists". */
  label: string;
  /** On the button while nothing is chosen. */
  words: string;
  picker: ReturnType<typeof usePicker>;
  found: FieldValues;
  value: string[];
  nameOf: (id: string) => string;
  onChange: (value: string[]) => void;
  /** Before something is taken, so its name can be kept. */
  onTake?: (option: ValueOption) => void;
  multiple?: boolean;
  /** What is typed can be taken although it isn't in the list. */
  typing?: boolean;
  invalid?: boolean;
  describedBy?: string;
  testId?: string;
}

export function OptionPicker({ label: title, words: nothing, picker, found, value, nameOf, onChange, onTake, multiple = true, typing = false, invalid, describedBy, testId }: OptionPickerProps) {
  const { open, setOpen, query, setQuery } = picker;
  const [at, setAt] = useState(0);
  const listId = useId();
  const list = useRef<HTMLUListElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const shown = found.searches && query.trim() ? found.options : found.options.filter((o) => !query.trim() || matchesText(`${o.label} ${o.detail ?? ""}`, query));
  const typed = query.trim();
  const own = typing && typed && !found.loading && !shown.some((o) => o.id === typed || o.label === typed) ? typed : null;
  const rows: (ValueOption & { typed?: boolean })[] = own ? [...shown, { id: own, label: own, typed: true }] : shown;
  const active = Math.min(at, rows.length - 1);

  const take = (option: ValueOption) => {
    if (!value.includes(option.id)) onTake?.(option);
    if (!multiple) {
      onChange([option.id]);
      setOpen(false);
      return;
    }
    onChange(value.includes(option.id) ? value.filter((v) => v !== option.id) : [...value, option.id]);
  };
  const move = (to: number) => {
    const next = Math.max(0, Math.min(rows.length - 1, to));
    setAt(next);
    list.current?.children[next]?.scrollIntoView?.({ block: "nearest" });
  };
  const label = title.toLocaleLowerCase();
  const chips = value.slice(0, CHIPS);
  const words = value.length === 0 ? nothing : multiple ? "Choose more" : nameOf(value[0]);
  return (
    <div className="grid min-w-0 flex-1 basis-48 gap-1.5">
      <Popover
        modal
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (next) setAt(0);
          else setQuery("");
        }}
      >
        <PopoverTrigger asChild>
          <Button
            ref={button}
            type="button"
            variant="outline"
            className="w-full min-w-0 justify-between font-normal"
            aria-label={`${title}: ${multiple && value.length ? `${value.map((v) => nameOf(v)).join(", ")}. ` : ""}${words}`} // what's chosen, and the words on it
            aria-invalid={invalid || undefined}
            aria-describedby={describedBy}
            data-testid={testId}
          >
            <span className={cn("truncate", (multiple || value.length === 0) && "text-muted-foreground")}>
              {words}
            </span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-60" aria-hidden />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-[min(22rem,calc(100vw-2rem))] gap-2 p-2">
          <Input
            role="combobox"
            aria-expanded
            aria-controls={listId}
            aria-activedescendant={rows[active] ? `${listId}-${active}` : undefined}
            aria-autocomplete="list"
            aria-label={`Search ${label}`}
            placeholder="Search"
            value={query}
            autoFocus
            onChange={(e) => {
              setQuery(e.target.value);
              setAt(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") move(active + 1);
              else if (e.key === "ArrowUp") move(active - 1);
              else if (e.key === "Enter") {
                if (rows[active]) take(rows[active]);
              } else return;
              e.preventDefault();
            }}
          />
          <ul ref={list} id={listId} role="listbox" aria-label={title} aria-multiselectable={multiple || undefined} className="max-h-64 overflow-y-auto overscroll-contain">
            {rows.map((o, i) => {
              const chosen = value.includes(o.id);
              return (
                <li
                  key={o.id}
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={chosen}
                  onPointerDown={(e) => e.pointerType === "mouse" && e.preventDefault()}
                  onClick={() => take(o)}
                  onPointerMove={() => i !== active && setAt(i)}
                  className={cn("flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-2 py-1 text-sm", i === active && "bg-accent")}
                >
                  <Check className={cn("size-4 shrink-0", !chosen && "invisible")} aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate" dir="auto">
                      {o.typed ? `Use “${o.label}”` : o.label}
                    </span>
                    {o.detail && (
                      <span className="block truncate text-xs text-muted-foreground" dir="auto">
                        {o.detail}
                      </span>
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
          <p role="status" className={cn("px-2 text-xs text-muted-foreground", rows.length > 0 && !found.cut && "sr-only")}>
            {found.loading
              ? "Loading…"
              : found.failed
                ? "The list couldn’t be loaded. Close it and try again."
                : rows.length === 0
                  ? found.searches && !query.trim()
                    ? "Type a name to search."
                    : query.trim()
                      ? "Nothing with this name."
                      : "There is nothing to choose from yet."
                  : found.cut
                    ? "Only the largest are listed."
                    : `${rows.length} listed`}
          </p>
        </PopoverContent>
      </Popover>
      {multiple && value.length > 0 && (
        <ul className="flex min-w-0 flex-wrap gap-1.5" aria-label={`${title}: chosen`}>
          {chips.map((v) => {
            const name = nameOf(v);
            return (
              <li key={v} className="inline-flex max-w-full items-center gap-1 rounded-full border bg-muted/50 py-0.5 pr-0.5 pl-2.5 text-sm">
                <span className="min-w-0 truncate" dir="auto" title={name}>
                  {name}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  className="rounded-full"
                  aria-label={`Leave out ${name}`}
                  onClick={() => {
                    onChange(value.filter((x) => x !== v));
                    button.current?.focus(); // this one goes with the value
                  }}
                >
                  <X aria-hidden />
                </Button>
              </li>
            );
          })}
          {value.length > CHIPS && <li className="self-center text-xs text-muted-foreground">and {value.length - CHIPS} more</li>}
        </ul>
      )}
    </div>
  );
}
