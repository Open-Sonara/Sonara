"use client";

import { Braces } from "lucide-react";
import { type KeyboardEvent, useId, useMemo, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  type CompletionContext,
  FILTER_HINTS,
  type VariableSuggestion,
  applyCompletion,
  completionContext,
  filterInsertText,
  filterSuggestions,
} from "@/lib/flow/editor/variables";
import { cn } from "@/lib/utils";

interface Option {
  key: string;
  insert: string;
  primary: string;
  secondary: string;
  type?: string;
  group?: string;
}

/**
 * Text with `{{ expressions }}`. Typing `{{` (or pressing the braces button) opens a list of what's available at this
 * step (trigger output, earlier steps, variables…) with types; after `|` it lists the filters. Arrow keys move,
 * Enter or Tab inserts, Escape closes.
 */
export function TemplateInput({
  value,
  onChange,
  variables,
  filters,
  multiline = false,
  id,
  placeholder,
  disabled,
  invalid,
  describedBy,
  label,
  className,
}: {
  value: string;
  onChange: (value: string) => void;
  variables: VariableSuggestion[];
  filters: string[];
  multiline?: boolean;
  id?: string;
  placeholder?: string;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
  label?: string;
  className?: string;
}) {
  const [text, setText] = useState(value);
  const [last, setLast] = useState(value);
  if (value !== last) {
    setLast(value);
    setText(value);
  }
  const [ctx, setCtx] = useState<CompletionContext | null>(null);
  const [active, setActive] = useState(0);
  const ref = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const listId = useId();

  const options: Option[] = useMemo(() => {
    if (!ctx) return [];
    if (ctx.mode === "filter") {
      const q = ctx.query.toLowerCase();
      return filters
        .filter((f) => !q || f.toLowerCase().startsWith(q))
        .map((f) => ({ key: f, insert: filterInsertText(f), primary: f, secondary: FILTER_HINTS[f]?.hint ?? "filter", group: "Filters" }));
    }
    return filterSuggestions(variables, ctx.query).map((s) => ({ key: s.path, insert: s.path, primary: s.path, secondary: s.label, type: s.type, group: s.group }));
  }, [ctx, filters, variables]);
  const open = ctx !== null && options.length > 0;

  const refresh = (nextText: string, caret: number | null) => {
    const c = caret === null ? null : completionContext(nextText, caret);
    setCtx(c);
    setActive(0);
  };

  const choose = (option: Option) => {
    if (!ctx) return;
    const result = applyCompletion(text, ctx, option.insert);
    setText(result.text);
    onChange(result.text);
    setCtx(null);
    requestAnimationFrame(() => {
      const el = ref.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(result.caret, result.caret);
      refresh(result.text, result.caret);
    });
  };

  const onKeyDown = (e: KeyboardEvent) => {
    if (!open) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => (i + 1) % options.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => (i - 1 + options.length) % options.length);
    } else if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      choose(options[Math.min(active, options.length - 1)]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      setCtx(null);
    }
  };

  const insertBraces = () => {
    const el = ref.current;
    const at = el?.selectionStart ?? text.length;
    const next = `${text.slice(0, at)}{{${text.slice(at)}`;
    setText(next);
    onChange(next);
    requestAnimationFrame(() => {
      const input = ref.current;
      if (!input) return;
      input.focus();
      input.setSelectionRange(at + 2, at + 2);
      refresh(next, at + 2);
    });
  };

  const common = {
    id,
    ref,
    value: text,
    placeholder,
    disabled,
    role: "combobox" as const,
    "aria-autocomplete": "list" as const,
    "aria-expanded": open,
    "aria-controls": open ? listId : undefined,
    "aria-activedescendant": open ? `${listId}-${Math.min(active, options.length - 1)}` : undefined,
    "aria-invalid": invalid || undefined,
    "aria-describedby": describedBy,
    "aria-label": label,
    spellCheck: false,
    onChange: (e: { target: { value: string; selectionStart: number | null } }) => {
      setText(e.target.value);
      onChange(e.target.value);
      refresh(e.target.value, e.target.selectionStart);
    },
    onKeyDown,
    onKeyUp: (e: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) refresh(e.currentTarget.value, e.currentTarget.selectionStart);
    },
    onClick: (e: { currentTarget: { value: string; selectionStart: number | null } }) => refresh(e.currentTarget.value, e.currentTarget.selectionStart),
    onBlur: () => window.setTimeout(() => setCtx(null), 150),
    className: cn("pr-9 font-mono text-[0.8rem]", multiline && "min-h-20"),
  };

  return (
    <div className={cn("relative min-w-0", className)}>
      {multiline ? <Textarea {...common} rows={3} /> : <Input {...common} />}
      {!disabled && (
        <button
          type="button"
          className="absolute right-1.5 top-1.5 grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
          onMouseDown={(e) => e.preventDefault()}
          onClick={insertBraces}
          aria-label="Insert a value from the workflow"
          title="Insert a value from the workflow"
        >
          <Braces className="size-3.5" aria-hidden />
        </button>
      )}
      {open && (
        <ul id={listId} role="listbox" aria-label={ctx?.mode === "filter" ? "Filters" : "Available values"} className="absolute inset-x-0 top-full z-50 mt-1 max-h-64 overflow-y-auto rounded-lg border bg-popover p-1 text-popover-foreground shadow-lg">
          {options.map((o, i) => {
            const heading = i === 0 || options[i - 1].group !== o.group ? o.group : null;
            return (
              <li key={o.key} role="presentation">
                {heading && <p className="px-2 pb-0.5 pt-1.5 text-[0.65rem] font-semibold uppercase tracking-wide text-muted-foreground">{heading}</p>}
                <div
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => choose(o)}
                  onMouseEnter={() => setActive(i)}
                  className={cn("flex cursor-pointer items-baseline gap-2 rounded-md px-2 py-1 text-sm", i === active && "bg-accent text-accent-foreground")}
                >
                  <span className="min-w-0 shrink truncate font-mono text-[0.78rem]">{o.primary}</span>
                  <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{o.secondary}</span>
                  {o.type && <span className="shrink-0 rounded border px-1 text-[0.65rem] text-muted-foreground">{o.type}</span>}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
