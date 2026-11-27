"use client";

import { useQuery } from "@tanstack/react-query";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { genresApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { buildGenreTree, flattenTree, matchesGenre, MAX_TRACK_GENRES } from "@/lib/metadata/genre-tree";
import { cn } from "@/lib/utils";

export function useGenres() {
  return useQuery({ queryKey: queryKeys.genres, queryFn: genresApi.list, staleTime: 60_000 });
}

/**
 * Searchable multi-select over the genre taxonomy. Selected genres show as
 * removable chips; the list is indented by hierarchy.
 */
export function GenrePicker({
  value,
  onChange,
  max = MAX_TRACK_GENRES,
  id,
  label = "genres",
  invalid,
  describedBy,
  exclude = [],
}: {
  value: string[];
  onChange: (ids: string[]) => void;
  max?: number;
  id?: string;
  /** Used in accessible names ("Add genres"). */
  label?: string;
  invalid?: boolean;
  describedBy?: string;
  /** Genres that can't be picked (e.g. the merge target). */
  exclude?: string[];
}) {
  const genres = useGenres();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const all = useMemo(() => flattenTree(buildGenreTree(genres.data?.items ?? [])), [genres.data]);
  const byId = useMemo(() => new Map(all.map((g) => [g.id, g])), [all]);
  const options = all.filter((g) => !exclude.includes(g.id) && matchesGenre(g, query));
  const full = value.length >= max;

  const toggle = (genreId: string) => {
    if (value.includes(genreId)) onChange(value.filter((v) => v !== genreId));
    else if (!full) onChange([...value, genreId]);
  };

  return (
    <div className="grid min-w-0 gap-2">
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={`Selected ${label}`}>
          {value.map((genreId) => (
            <li key={genreId}>
              <span className="inline-flex h-7 max-w-full items-center gap-1 rounded-full border bg-muted/50 pl-2.5 pr-1 text-xs font-medium">
                <span className="truncate">{byId.get(genreId)?.name ?? "Unknown genre"}</span>
                <button
                  type="button"
                  onClick={() => onChange(value.filter((v) => v !== genreId))}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Remove ${byId.get(genreId)?.name ?? "genre"}`}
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
            aria-label={`Add ${label}`}
            disabled={genres.isError}
          >
            <span className="truncate text-muted-foreground">{genres.isPending ? "Loading genres…" : full ? `${max} chosen (the maximum)` : `Add ${label}…`}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-60" aria-hidden />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-[min(20rem,calc(100vw-2rem))] p-2">
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search genres" aria-label="Search genres" autoFocus className="mb-2" />
          <ul className="max-h-64 overflow-y-auto" role="listbox" aria-multiselectable aria-label="Genres">
            {options.length === 0 ? (
              <li className="px-2 py-3 text-center text-sm text-muted-foreground">No genre matches “{query}”. Create one in Settings → Genres.</li>
            ) : (
              options.map((g) => {
                const selected = value.includes(g.id);
                return (
                  <li
                    key={g.id}
                    role="option"
                    aria-selected={selected}
                    aria-disabled={!selected && full}
                    tabIndex={0}
                    onClick={() => toggle(g.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        toggle(g.id);
                      }
                    }}
                    className={cn(
                      "flex cursor-pointer items-center gap-2 rounded-md py-1.5 pr-2 text-sm outline-none hover:bg-accent focus-visible:bg-accent",
                      !selected && full && "cursor-not-allowed opacity-50",
                    )}
                    style={{ paddingLeft: `${0.5 + (g.depth - 1) * 0.9}rem` }}
                  >
                    <Check className={cn("size-4 shrink-0", selected ? "text-brand" : "invisible")} aria-hidden />
                    <span className="truncate">{g.name}</span>
                    {g.track_count > 0 && <span className="ml-auto shrink-0 font-mono text-[0.7rem] text-muted-foreground">{g.track_count}</span>}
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
