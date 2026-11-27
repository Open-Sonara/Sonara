"use client";

import { useQuery } from "@tanstack/react-query";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { moodsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { Mood, MoodKind } from "@/lib/api/types";
import { cn } from "@/lib/utils";

export function useMoods() {
  return useQuery({ queryKey: queryKeys.moods, queryFn: moodsApi.list, staleTime: 60_000 });
}

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();

/** Searchable multi-select over the moods or the activities. */
export function MoodPicker({
  kind,
  value,
  onChange,
  id,
  invalid,
  describedBy,
  max = 20,
}: {
  kind: MoodKind;
  value: string[];
  onChange: (ids: string[]) => void;
  id?: string;
  invalid?: boolean;
  describedBy?: string;
  max?: number;
}) {
  const moods = useMoods();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const noun = kind === "mood" ? "moods" : "activities";
  const all: Mood[] = useMemo(() => (kind === "mood" ? moods.data?.moods : moods.data?.activities) ?? [], [moods.data, kind]);
  const byId = useMemo(() => new Map(all.map((m) => [m.id, m])), [all]);
  const options = all.filter((m) => fold(m.name).includes(fold(query.trim())));
  const full = value.length >= max;
  const toggle = (moodId: string) => {
    if (value.includes(moodId)) onChange(value.filter((v) => v !== moodId));
    else if (!full) onChange([...value, moodId]);
  };

  return (
    <div className="grid min-w-0 gap-2">
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={`Selected ${noun}`}>
          {value.map((moodId) => (
            <li key={moodId}>
              <span className="inline-flex h-7 max-w-full items-center gap-1 rounded-full border bg-muted/50 pl-2.5 pr-1 text-xs font-medium">
                <span className="truncate">{byId.get(moodId)?.name ?? "Unknown"}</span>
                <button
                  type="button"
                  onClick={() => onChange(value.filter((v) => v !== moodId))}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Remove ${byId.get(moodId)?.name ?? kind}`}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            id={id}
            type="button"
            variant="outline"
            className="w-full justify-between font-normal sm:w-72"
            aria-invalid={invalid || undefined}
            aria-describedby={describedBy}
            aria-label={`Add ${noun}`}
            disabled={moods.isError}
          >
            <span className="truncate text-muted-foreground">{moods.isPending ? "Loading…" : full ? `${max} chosen (the maximum)` : `Add ${noun}…`}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-60" aria-hidden />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-[min(18rem,calc(100vw-2rem))] p-2">
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={`Search ${noun}`} aria-label={`Search ${noun}`} autoFocus className="mb-2" />
          <ul className="max-h-64 overflow-y-auto" role="listbox" aria-multiselectable aria-label={kind === "mood" ? "Moods" : "Activities"}>
            {options.length === 0 ? (
              <li className="px-2 py-3 text-center text-sm text-muted-foreground">Nothing matches “{query}”.</li>
            ) : (
              options.map((m) => {
                const selected = value.includes(m.id);
                return (
                  <li
                    key={m.id}
                    role="option"
                    aria-selected={selected}
                    aria-disabled={!selected && full}
                    tabIndex={0}
                    title={m.description ?? undefined}
                    onClick={() => toggle(m.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        toggle(m.id);
                      }
                    }}
                    className={cn(
                      "flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm outline-none hover:bg-accent focus-visible:bg-accent",
                      !selected && full && "cursor-not-allowed opacity-50",
                    )}
                  >
                    <Check className={cn("size-4 shrink-0", selected ? "text-brand" : "invisible")} aria-hidden />
                    <span className="truncate">{m.name}</span>
                    {m.track_count > 0 && <span className="ml-auto shrink-0 font-mono text-[0.7rem] text-muted-foreground">{m.track_count}</span>}
                  </li>
                );
              })
            )}
          </ul>
        </PopoverContent>
      </Popover>
    </div>
  );
}
