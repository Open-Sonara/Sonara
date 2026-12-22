"use client";

/**
 * Sonara Visualizer (Phase 44), U2: searching the presets, narrowing them down and putting them in order. Everything is in
 * the address, so a search can be shared, kept and gone back to.
 */
import { Search, SlidersHorizontal, X } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { filterCount, type GalleryFilters, SECTION_TITLES, SHOWS, SHOWS_LABELS, SORT_LABELS, SORTS, type GallerySort } from "@/lib/viz-app/center/gallery";
import type { Flashing, Motion, VizCategory } from "@/lib/viz-app/types";

const ANY = "any";

const MOTION_FILTERS: { value: Motion | typeof ANY; label: string }[] = [
  { value: ANY, label: "Any" },
  { value: "still", label: "Still" },
  { value: "low", label: "Calm at most" },
  { value: "medium", label: "Lively at most" },
];

const FLASHING_FILTERS: { value: Flashing | typeof ANY; label: string }[] = [
  { value: ANY, label: "Any" },
  { value: "none", label: "Doesn’t flash" },
  { value: "mild", label: "A little at most" },
];

/** The filters as removable chips, in words. */
export function activeFilters(filters: GalleryFilters, categoryLabel: (id: string) => string): { key: string; label: string; without: Partial<GalleryFilters> }[] {
  const chips: { key: string; label: string; without: Partial<GalleryFilters> }[] = [];
  if (filters.section) chips.push({ key: "section", label: SECTION_TITLES[filters.section], without: { section: null } });
  if (filters.category) chips.push({ key: "category", label: categoryLabel(filters.category), without: { category: null } });
  if (filters.motion) chips.push({ key: "motion", label: MOTION_FILTERS.find((m) => m.value === filters.motion)!.label, without: { motion: null } });
  if (filters.flashing) chips.push({ key: "flashing", label: filters.flashing === "none" ? "Doesn’t flash" : "Flashes a little at most", without: { flashing: null } });
  if (filters.light) chips.push({ key: "light", label: "Light to draw", without: { light: false } });
  for (const what of filters.shows) chips.push({ key: `shows:${what}`, label: `Shows ${SHOWS_LABELS[what].split(":")[0].toLowerCase()}`, without: { shows: filters.shows.filter((s) => s !== what) } });
  return chips;
}

export function GalleryToolbar({
  filters,
  onChange,
  categories,
}: {
  filters: GalleryFilters;
  onChange: (changes: Partial<GalleryFilters>, how?: "push" | "replace") => void;
  categories: readonly VizCategory[];
}) {
  const id = useId();
  const [text, setText] = useState(filters.q);
  const [typed, setTyped] = useState(filters.q);
  // The address changed (back, a link, "Clear"): the box follows.
  if (filters.q !== typed) {
    setTyped(filters.q);
    setText(filters.q);
  }
  useEffect(() => {
    if (text === filters.q) return;
    const timer = setTimeout(() => {
      setTyped(text);
      onChange({ q: text }, "replace");
    }, 250);
    return () => clearTimeout(timer);
  }, [text, filters.q, onChange]);

  const count = filterCount(filters);
  return (
    <div className="flex flex-wrap items-center gap-2" role="search" aria-label="Presets">
      <div className="relative min-w-0 flex-1 basis-56">
        <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          type="search"
          aria-label="Search presets"
          placeholder="Search presets"
          value={text}
          onChange={(e) => setText(e.target.value.slice(0, 100))}
          onKeyDown={(e) => {
            if (e.key === "Escape" && text) {
              e.preventDefault();
              setText("");
            }
          }}
          className="pl-8"
          autoComplete="off"
          data-testid="viz-search"
        />
      </div>
      <Popover>
        <PopoverTrigger asChild>
          <Button variant="outline" data-testid="viz-filters">
            <SlidersHorizontal aria-hidden />
            Filters
            {count > 0 && <span className="rounded-full bg-brand px-1.5 text-xs leading-5 text-brand-foreground">{count}</span>}
            {count > 0 && <span className="sr-only"> ({count} set)</span>}
          </Button>
        </PopoverTrigger>
        <PopoverContent align="end" className="grid w-[min(20rem,calc(100vw-2rem))] gap-4">
          <div className="grid gap-1.5">
            <label htmlFor={`${id}-category`} className="text-sm font-medium">
              Kind
            </label>
            <SelectField
              id={`${id}-category`}
              aria-invalid={undefined}
              aria-describedby={undefined}
              value={filters.category ?? ANY}
              onValueChange={(v) => onChange({ category: v === ANY ? null : v })}
              options={[{ value: ANY, label: "Any kind" }, ...categories.map((c) => ({ value: c.id, label: c.label }))]}
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5">
              <label htmlFor={`${id}-motion`} className="text-sm font-medium">
                Movement
              </label>
              <SelectField id={`${id}-motion`} aria-invalid={undefined} aria-describedby={undefined} value={filters.motion ?? ANY} onValueChange={(v) => onChange({ motion: v === ANY ? null : (v as Motion) })} options={MOTION_FILTERS} />
            </div>
            <div className="grid gap-1.5">
              <label htmlFor={`${id}-flashing`} className="text-sm font-medium">
                Flashing
              </label>
              <SelectField
                id={`${id}-flashing`}
                aria-invalid={undefined}
                aria-describedby={undefined}
                value={filters.flashing ?? ANY}
                onValueChange={(v) => onChange({ flashing: v === ANY ? null : (v as Flashing) })}
                options={FLASHING_FILTERS}
              />
            </div>
          </div>
          <div className="flex items-start justify-between gap-3">
            <div className="grid gap-0.5">
              <label htmlFor={`${id}-light`} className="text-sm font-medium">
                Light to draw
              </label>
              <p id={`${id}-light-help`} className="text-xs text-muted-foreground">
                Easy on older devices and batteries.
              </p>
            </div>
            <Switch id={`${id}-light`} checked={filters.light} onCheckedChange={(on) => onChange({ light: on })} aria-describedby={`${id}-light-help`} />
          </div>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Shows</legend>
            {SHOWS.map((what) => (
              <label key={what} className="flex items-center gap-2 text-sm">
                <Checkbox checked={filters.shows.includes(what)} onCheckedChange={(on) => onChange({ shows: on === true ? [...filters.shows, what] : filters.shows.filter((s) => s !== what) })} />
                {SHOWS_LABELS[what]}
              </label>
            ))}
          </fieldset>
          {count > 0 && (
            <Button variant="ghost" size="sm" className="justify-self-start" onClick={() => onChange({ category: null, motion: null, flashing: null, light: false, shows: [] })}>
              <X aria-hidden />
              Clear the filters
            </Button>
          )}
        </PopoverContent>
      </Popover>
      <Select value={filters.sort} onValueChange={(sort) => onChange({ sort: sort as GallerySort })}>
        <SelectTrigger aria-label="Order" className="w-auto min-w-36 sm:w-44" data-testid="viz-sort">
          <SelectValue />
        </SelectTrigger>
        <SelectContent align="end">
          {SORTS.map((s) => (
            <SelectItem key={s} value={s}>
              {SORT_LABELS[s]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
