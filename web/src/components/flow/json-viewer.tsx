"use client";

import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { cn } from "@/lib/utils";

/** How a stored secret comes back from the server (API.md: secret fields return "__set__"). */
const SECRET_SET = "__set__";

function Primitive({ value }: { value: unknown }) {
  if (value === null) return <span className="text-muted-foreground">null</span>;
  if (typeof value === "string") {
    if (value === SECRET_SET) return <span className="rounded bg-muted px-1 text-muted-foreground">hidden (set)</span>;
    return <span className="break-words whitespace-pre-wrap text-[color-mix(in_oklab,var(--success)_70%,black)] dark:text-success">&quot;{value}&quot;</span>;
  }
  if (typeof value === "number") return <span className="text-brand-text tabular-nums">{String(value)}</span>;
  if (typeof value === "boolean") return <span className="font-medium text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">{String(value)}</span>;
  return <span>{String(value)}</span>;
}

function summary(value: unknown[] | Record<string, unknown>): string {
  if (Array.isArray(value)) return value.length === 1 ? "1 item" : `${value.length} items`;
  const n = Object.keys(value).length;
  return n === 1 ? "1 key" : `${n} keys`;
}

function Node({ name, value, depth, openDepth }: { name?: string; value: unknown; depth: number; openDepth: number }) {
  const nested = typeof value === "object" && value !== null;
  const empty = nested && (Array.isArray(value) ? value.length === 0 : Object.keys(value).length === 0);
  const [open, setOpen] = useState(depth < openDepth);
  const label = name !== undefined && <span className="text-muted-foreground">{name}: </span>;
  if (!nested || empty) {
    return (
      <li className="min-w-0 pl-5">
        {label}
        {nested ? <span className="text-muted-foreground">{Array.isArray(value) ? "[]" : "{}"}</span> : <Primitive value={value} />}
      </li>
    );
  }
  const entries: [string, unknown][] = Array.isArray(value) ? value.map((v, i) => [String(i), v]) : Object.entries(value as Record<string, unknown>);
  return (
    <li className="min-w-0">
      <button type="button" className="inline-flex items-center gap-0.5 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <ChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none", open && "rotate-90")} aria-hidden />
        {label}
        <span className="text-muted-foreground">
          {Array.isArray(value) ? "[" : "{"}
          {!open && ` ${summary(value as unknown[] | Record<string, unknown>)} ${Array.isArray(value) ? "]" : "}"}`}
        </span>
      </button>
      {open && (
        <>
          <ul className="ml-2 border-l pl-1">
            {entries.map(([key, v]) => (
              <Node key={key} name={Array.isArray(value) ? undefined : key} value={v} depth={depth + 1} openDepth={openDepth} />
            ))}
          </ul>
          <span className="pl-5 text-muted-foreground">{Array.isArray(value) ? "]" : "}"}</span>
        </>
      )}
    </li>
  );
}

/**
 * A readable, collapsible view of a JSON value (a step's output, an execution's variables). Values arrive already
 * redacted by the server; a stored secret shows as "hidden (set)".
 */
export function JsonViewer({ value, openDepth = 2, className, label }: { value: unknown; openDepth?: number; className?: string; label?: string }) {
  return (
    <div className={cn("scrollbar-thin max-h-96 overflow-auto rounded-lg border bg-muted/30 p-2 font-mono text-xs leading-relaxed", className)} data-testid="json-viewer">
      <ul aria-label={label} className="min-w-0">
        <Node value={value} depth={0} openDepth={openDepth} />
      </ul>
    </div>
  );
}
