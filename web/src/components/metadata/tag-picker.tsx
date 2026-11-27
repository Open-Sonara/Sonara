"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronsUpDown, Plus, X } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { useTags } from "./use-tags";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { tagsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ItemList, Tag } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase()
    .trim();

/** Multi-select over custom tags, with "Create tag" for a name that doesn't exist yet. */
export function TagPicker({
  value,
  onChange,
  id,
  label = "tags",
  canCreate = true,
  invalid,
  describedBy,
  exclude = [],
}: {
  value: string[];
  onChange: (ids: string[]) => void;
  id?: string;
  label?: string;
  canCreate?: boolean;
  invalid?: boolean;
  describedBy?: string;
  exclude?: string[];
}) {
  const queryClient = useQueryClient();
  const tags = useTags();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const all: Tag[] = useMemo(() => tags.data?.items ?? [], [tags.data]);
  const byId = useMemo(() => new Map(all.map((t) => [t.id, t])), [all]);
  const options = all.filter((t) => !exclude.includes(t.id) && fold(t.name).includes(fold(query)));
  const exact = all.some((t) => fold(t.name) === fold(query));
  const create = useMutation({
    mutationFn: (name: string) => tagsApi.create(name),
    onSuccess: (tag) => {
      queryClient.setQueryData<ItemList<Tag>>(queryKeys.tags, (old) => (old ? { items: [...old.items, tag].sort((a, b) => a.name.localeCompare(b.name)) } : old));
      void queryClient.invalidateQueries({ queryKey: queryKeys.tags });
      onChange([...value, tag.id]);
      setQuery("");
      toast.success(`Created tag “${tag.name}”`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t create the tag.")),
  });
  const toggle = (tagId: string) => onChange(value.includes(tagId) ? value.filter((v) => v !== tagId) : [...value, tagId]);

  return (
    <div className="grid min-w-0 gap-2">
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={`Selected ${label}`}>
          {value.map((tagId) => (
            <li key={tagId}>
              <span className="inline-flex h-7 max-w-full items-center gap-1 rounded-full border bg-muted/50 pl-2.5 pr-1 text-xs font-medium">
                <span className="truncate">{byId.get(tagId)?.name ?? "Unknown tag"}</span>
                <button
                  type="button"
                  onClick={() => onChange(value.filter((v) => v !== tagId))}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Remove ${byId.get(tagId)?.name ?? "tag"}`}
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
          <Button id={id} type="button" variant="outline" className="w-full justify-between font-normal sm:w-72" aria-invalid={invalid || undefined} aria-describedby={describedBy} aria-label={`Add ${label}`}>
            <span className="truncate text-muted-foreground">{tags.isPending ? "Loading…" : `Add ${label}…`}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-60" aria-hidden />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-[min(18rem,calc(100vw-2rem))] p-2">
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && canCreate && query.trim() && !exact) {
                e.preventDefault();
                create.mutate(query.trim());
              }
            }}
            placeholder={canCreate ? "Search or create a tag" : "Search tags"}
            aria-label="Search tags"
            autoFocus
            className="mb-2"
            maxLength={100}
          />
          <ul className="max-h-64 overflow-y-auto" role="listbox" aria-multiselectable aria-label="Tags">
            {canCreate && query.trim() && !exact && (
              <li
                role="option"
                aria-selected={false}
                tabIndex={0}
                onClick={() => create.mutate(query.trim())}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    create.mutate(query.trim());
                  }
                }}
                className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm font-medium outline-none hover:bg-accent focus-visible:bg-accent"
              >
                <Plus className="size-4 shrink-0" aria-hidden /> {create.isPending ? "Creating…" : `Create tag “${query.trim()}”`}
              </li>
            )}
            {options.length === 0 && !(canCreate && query.trim()) ? (
              <li className="px-2 py-3 text-center text-sm text-muted-foreground">{all.length === 0 ? "No tags yet." : "No tag matches."}</li>
            ) : (
              options.map((t) => {
                const selected = value.includes(t.id);
                return (
                  <li
                    key={t.id}
                    role="option"
                    aria-selected={selected}
                    tabIndex={0}
                    onClick={() => toggle(t.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        toggle(t.id);
                      }
                    }}
                    className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm outline-none hover:bg-accent focus-visible:bg-accent"
                  >
                    <Check className={cn("size-4 shrink-0", selected ? "text-brand" : "invisible")} aria-hidden />
                    <span className="truncate">{t.name}</span>
                    {t.track_count > 0 && <span className="ml-auto shrink-0 font-mono text-[0.7rem] text-muted-foreground">{t.track_count}</span>}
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
