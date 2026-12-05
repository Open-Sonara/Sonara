"use client";

/**
 * Sonara Quality (Phase 36), QX: the Overview's filters (§52.30): library, artist, album, collection, format, quality
 * tier and storage location. Choices the server can't offer this person (tiers before quality profiles exist,
 * storage locations without `quality.manage` or `storage.manage`) aren't shown. Artists and albums are searched.
 */
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { albumsApi, artistsApi, searchApi } from "@/lib/api/endpoints";
import { type OverviewFilterKey, type OverviewFilters, type QualityOverview, TIER_KIND_LABELS } from "@/lib/quality/experience";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const ALL = "__all";

function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="grid min-w-0 gap-1.5">
      <Label htmlFor={id} className="text-xs text-muted-foreground">
        {label}
      </Label>
      {children}
    </div>
  );
}

/** An artist or an album, searched in the library; "Any" clears it. */
function EntityFilter({ kind, value, onChange }: { kind: "artist" | "album"; value: string | undefined; onChange: (id: string | undefined) => void }) {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const search = useQuery({
    queryKey: ["search", "quality-overview", q],
    queryFn: ({ signal }) => searchApi.search(q, 10, signal),
    enabled: q.length >= 2,
    staleTime: 30_000,
  });
  const selected = useQuery({
    queryKey: ["quality", "overview-filter-name", kind, value],
    queryFn: async () => {
      if (!value) return null;
      if (kind === "artist") return (await artistsApi.byIds([value])).items[0]?.name ?? null;
      return (await albumsApi.byIds([value])).items[0]?.title ?? null;
    },
    enabled: Boolean(value),
    staleTime: 5 * 60_000,
  });
  const found: SelectOption[] =
    kind === "artist"
      ? (search.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }))
      : (search.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  const any = kind === "artist" ? "Any artist" : "Any album";
  const options: SelectOption[] = value ? [{ value: ALL, label: any }, ...found] : found;
  return (
    <SingleSelect
      value={value ?? null}
      onChange={(id) => onChange(id === ALL ? undefined : id)}
      options={options}
      placeholder={any}
      label={kind === "artist" ? "Artist" : "Album"}
      selectedLabel={value ? (selected.data ?? (selected.isPending ? "Loading…" : "Not found")) : undefined}
      loading={search.isFetching && q.length >= 2}
      onQueryChange={setQuery}
      nameWithValue
    />
  );
}

export function OverviewFilterBar({ filters, overview, onChange }: { filters: OverviewFilters; overview: QualityOverview | undefined; onChange: (key: OverviewFilterKey, value: string | undefined) => void }) {
  const options = overview?.options;
  const set = (key: OverviewFilterKey) => (value: string) => onChange(key, value === ALL ? undefined : value);
  const codecs = [...new Set([...(overview?.formats ?? []).map((f) => f.codec), ...(filters.codec ? [filters.codec] : [])])];
  const active = Object.keys(filters).length;
  return (
    <section aria-labelledby="quality-filters-title" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="quality-filters">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="quality-filters-title" className="text-base font-semibold">
          Filters
        </h2>
        {active > 0 && (
          <Button
            variant="ghost"
            size="sm"
            className="min-h-6"
            onClick={() => {
              for (const key of Object.keys(filters) as OverviewFilterKey[]) onChange(key, undefined);
            }}
          >
            <X aria-hidden /> Clear filters
          </Button>
        )}
      </div>
      <div className="grid grid-cols-1 gap-3 min-[480px]:grid-cols-2 lg:grid-cols-4">
        <Field id="quality-filter-library" label="Library folder">
          <SelectField
            id="quality-filter-library"
            value={filters.library_root_id ?? ALL}
            onValueChange={set("library_root_id")}
            options={[{ value: ALL, label: "All folders" }, ...(options?.library_roots ?? []).map((r) => ({ value: r.id, label: r.name }))]}
          />
        </Field>
        <div className="grid min-w-0 gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Artist</span>
          <EntityFilter kind="artist" value={filters.artist_id} onChange={(id) => onChange("artist_id", id)} />
        </div>
        <div className="grid min-w-0 gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Album</span>
          <EntityFilter kind="album" value={filters.album_id} onChange={(id) => onChange("album_id", id)} />
        </div>
        <Field id="quality-filter-format" label="Format">
          <SelectField
            id="quality-filter-format"
            value={filters.codec ?? ALL}
            onValueChange={set("codec")}
            options={[{ value: ALL, label: "All formats" }, ...codecs.map((c) => ({ value: c, label: c.toUpperCase() }))]}
          />
        </Field>
        {((options?.collections.length ?? 0) > 0 || filters.collection_id) && (
          <Field id="quality-filter-collection" label="Collection">
            <SelectField
              id="quality-filter-collection"
              value={filters.collection_id ?? ALL}
              onValueChange={set("collection_id")}
              options={[{ value: ALL, label: "All recordings" }, ...(options?.collections ?? []).map((c) => ({ value: c.id, label: c.name }))]}
            />
          </Field>
        )}
        {(options?.tier_kinds.length ?? 0) > 0 && (
          <Field id="quality-filter-tier" label="Quality tier">
            <SelectField
              id="quality-filter-tier"
              value={filters.tier_kind ?? ALL}
              onValueChange={set("tier_kind")}
              options={[{ value: ALL, label: "Any tier" }, ...(options?.tier_kinds ?? []).map((t) => ({ value: t, label: TIER_KIND_LABELS[t] }))]}
            />
          </Field>
        )}
        {((options?.locations.length ?? 0) > 0 || filters.location_id) && (
          <Field id="quality-filter-location" label="Storage location">
            <SelectField
              id="quality-filter-location"
              value={filters.location_id ?? ALL}
              onValueChange={set("location_id")}
              options={[{ value: ALL, label: "Anywhere" }, ...(options?.locations ?? []).map((l) => ({ value: l.id, label: l.provider ? `${l.name} (${l.provider})` : l.name }))]}
            />
          </Field>
        )}
      </div>
    </section>
  );
}
