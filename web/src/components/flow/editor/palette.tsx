"use client";

import { Puzzle, Search } from "lucide-react";
import { type Ref, useId, useMemo, useState } from "react";
import { Input } from "@/components/ui/input";
import { unavailableReason } from "@/lib/flow/editor/graph";
import type { FlowCatalog, FlowNodeType, FlowScope } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { NODE_DRAG_MIME } from "./canvas";
import { PALETTE_SECTIONS, categoryKey, categoryStyle } from "./category";

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();

function matches(nt: FlowNodeType, query: string): boolean {
  if (!query) return true;
  const hay = fold(`${nt.label} ${nt.description} ${nt.group} ${nt.type} ${nt.module?.name ?? ""}`);
  return fold(query)
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => hay.includes(word));
}

/**
 * The node palette: every node type the server offers, grouped by kind and by `group`, with search. Drag a node onto
 * the canvas, or press it (Enter) to add it in the middle of the view. Unavailable types are listed, disabled, with
 * the reason; module nodes carry their module's name.
 */
export function Palette({
  catalog,
  scope,
  onAdd,
  searchRef,
  className,
}: {
  catalog: FlowCatalog;
  scope: FlowScope;
  onAdd: (type: string) => void;
  searchRef?: Ref<HTMLInputElement>;
  className?: string;
}) {
  const [query, setQuery] = useState("");
  const listId = useId();
  const sections = useMemo(() => {
    const visible = catalog.nodes.filter((nt) => matches(nt, query.trim()));
    return PALETTE_SECTIONS.map((section) => {
      const inSection = visible.filter((nt) => categoryKey(nt.type, nt) === section.key);
      const groups = new Map<string, FlowNodeType[]>();
      for (const nt of inSection) {
        const list = groups.get(nt.group);
        if (list) list.push(nt);
        else groups.set(nt.group, [nt]);
      }
      return { ...section, groups: [...groups].map(([group, items]) => ({ group, items })), count: inSection.length };
    }).filter((s) => s.count > 0);
  }, [catalog.nodes, query]);

  return (
    <div className={cn("flex min-h-0 flex-col", className)}>
      <div className="relative p-2">
        <Search className="pointer-events-none absolute left-4.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          ref={searchRef}
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search steps"
          aria-label="Search steps"
          aria-controls={listId}
          className="pl-8"
        />
      </div>
      <div id={listId} className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-2 pb-3" aria-label="Steps you can add">
        {sections.length === 0 && <p className="px-2 py-6 text-center text-sm text-muted-foreground">No steps match “{query.trim()}”.</p>}
        {sections.map((section) => (
          <section key={section.key} aria-label={section.label} className="pt-2">
            <h3 className="px-1 pb-1 text-[0.7rem] font-semibold uppercase tracking-wide text-muted-foreground">{section.label}</h3>
            {section.groups.map(({ group, items }) => (
              <div key={group} className="pb-1.5">
                {section.groups.length > 1 && <p className="px-1 pb-0.5 pt-1 text-xs text-muted-foreground">{group}</p>}
                <ul className="grid gap-1">
                  {items.map((nt) => (
                    <PaletteItem key={nt.type} nt={nt} reason={unavailableReason(nt, scope)} onAdd={onAdd} />
                  ))}
                </ul>
              </div>
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}

function PaletteItem({ nt, reason, onAdd }: { nt: FlowNodeType; reason: string | null; onAdd: (type: string) => void }) {
  const style = categoryStyle(nt.type, nt);
  const Icon = style.icon;
  const disabled = reason !== null;
  return (
    <li>
      <button
        type="button"
        draggable={!disabled}
        aria-disabled={disabled || undefined}
        onDragStart={(e) => {
          if (disabled) return e.preventDefault();
          e.dataTransfer.setData(NODE_DRAG_MIME, nt.type);
          e.dataTransfer.effectAllowed = "copy";
        }}
        onClick={() => !disabled && onAdd(nt.type)}
        className={cn(
          "flex w-full items-start gap-2 rounded-lg border bg-card px-2 py-1.5 text-left outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
          disabled ? "cursor-not-allowed opacity-60" : "cursor-grab hover:bg-muted active:cursor-grabbing",
        )}
        title={disabled ? reason : nt.description || undefined}
      >
        <span className={cn("mt-0.5 grid size-6 shrink-0 place-items-center rounded-md", style.chip)} aria-hidden>
          <Icon className="size-3.5" />
        </span>
        <span className="grid min-w-0 flex-1 gap-0.5">
          <span className="flex items-center gap-1.5 text-sm font-medium leading-tight">
            <span className="truncate">{nt.label}</span>
            {nt.module && (
              <span className="inline-flex shrink-0 items-center gap-0.5 rounded-full border px-1.5 text-[0.65rem] font-normal text-muted-foreground">
                <Puzzle className="size-2.5" aria-hidden />
                {nt.module.name}
              </span>
            )}
          </span>
          {disabled ? (
            <span className="text-xs text-muted-foreground">
              <span className="sr-only">Unavailable: </span>
              {reason}
            </span>
          ) : (
            nt.description && <span className="line-clamp-2 text-xs text-muted-foreground">{nt.description}</span>
          )}
        </span>
      </button>
    </li>
  );
}
