"use client";

import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { libraryApi, playlistsApi, searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { kindLabel } from "@/lib/collections/labels";
import { SELECTION_KINDS } from "@/lib/storage/jobs";
import type { Selection, SelectionKind } from "@/lib/storage/types";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { useStorageLocations } from "./storage-common";

const SEARCHED: ReadonlySet<SelectionKind> = new Set(["tracks", "albums", "artists"]);

const PLACEHOLDERS: Partial<Record<SelectionKind, string>> = {
  tracks: "Search for a track to add",
  albums: "Search for an album to add",
  artists: "Search for an artist to add",
  playlists: "Choose a playlist to add",
};

function useSearchOptions(kind: SelectionKind, query: string): { options: SelectOption[]; loading: boolean } {
  const q = useDebouncedValue(query.trim(), 250);
  const search = useQuery({
    queryKey: ["search", "storage", kind, q],
    queryFn: ({ signal }) => searchApi.search(q, 15, signal),
    enabled: q.length > 0 && SEARCHED.has(kind),
  });
  let options: SelectOption[] = [];
  if (kind === "tracks") options = (search.data?.tracks ?? []).map((t) => ({ value: t.id, label: t.title, hint: t.artists.map((a) => a.name).join(", ") }));
  if (kind === "albums") options = (search.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  if (kind === "artists") options = (search.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  return { options, loading: search.isFetching && options.length === 0 };
}

/** The collections a selection lists: everything the person can see that isn't archived. */
const COLLECTION_LIST = { scope: "all", state: "current", sort: "name", limit: 200 } as const;

/**
 * What a migration, replication or integrity check covers: tracks, albums, artists or playlists (searched or listed,
 * shown as removable chips), collections (their owned recordings), library folders or storage locations
 * (checkboxes), or everything.
 */
export function SelectionPicker({
  value,
  onChange,
  labels,
  onLabel,
  kinds = SELECTION_KINDS.map((k) => k.value),
}: {
  value: Selection;
  onChange: (selection: Selection) => void;
  /** Names of things picked in this session, by id. */
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  kinds?: SelectionKind[];
}) {
  const [query, setQuery] = useState("");
  const search = useSearchOptions(value.kind, query);
  const playlists = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list, enabled: value.kind === "playlists", staleTime: 60_000 });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, enabled: value.kind === "library_roots", staleTime: 60_000 });
  const locations = useStorageLocations(value.kind === "locations");
  const collections = useQuery({ queryKey: collectionKeys.list(COLLECTION_LIST), queryFn: () => collectionsApi.list(COLLECTION_LIST), enabled: value.kind === "collections", staleTime: 60_000, retry: false });
  const ids = value.ids ?? [];
  const setIds = (next: string[]) => onChange({ ...value, ids: next });
  const toggle = (id: string, on: boolean) => setIds(on ? [...ids, id] : ids.filter((x) => x !== id));
  const kindOptions = SELECTION_KINDS.filter((k) => kinds.includes(k.value)).map((k) => ({ value: k.value, label: k.label }));

  const playlistOptions: SelectOption[] = (playlists.data?.playlists ?? []).map((p) => ({ value: p.id, label: p.name, hint: p.is_owner ? undefined : p.owner.display_name }));
  const listed = value.kind === "playlists" ? playlistOptions : search.options;
  const nameOf = (id: string) => labels[id] ?? playlistOptions.find((o) => o.value === id)?.label ?? "Chosen earlier";

  return (
    <div className="grid min-w-0 gap-3" data-testid="selection-picker">
      <FormField label="What to include">
        {(c) => <SelectField<SelectionKind> {...c} value={value.kind} onValueChange={(kind) => onChange({ kind, ids: [], filters: value.filters, media: value.media, variants: value.variants })} options={kindOptions} />}
      </FormField>

      {(SEARCHED.has(value.kind) || value.kind === "playlists") && (
        <div className="grid gap-2">
          {ids.length > 0 && (
            <ul className="flex flex-wrap gap-1.5" aria-label="Chosen">
              {ids.map((id) => (
                <li key={id} className="inline-flex max-w-full items-center gap-1 rounded-full border bg-muted/50 py-0.5 pr-0.5 pl-2.5 text-sm">
                  <span className="truncate">{nameOf(id)}</span>
                  <Button type="button" size="icon-sm" variant="ghost" className="size-6 rounded-full" onClick={() => toggle(id, false)} aria-label={`Remove ${nameOf(id)}`}>
                    <X aria-hidden />
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <SingleSelect
            value={null}
            onChange={(id, option) => {
              onLabel(id, option.label);
              if (!ids.includes(id)) setIds([...ids, id]);
            }}
            options={listed.filter((o) => !ids.includes(o.value))}
            placeholder={PLACEHOLDERS[value.kind] ?? "Choose"}
            label={PLACEHOLDERS[value.kind] ?? "Choose"}
            loading={value.kind === "playlists" ? playlists.isLoading : search.loading}
            onQueryChange={value.kind === "playlists" ? undefined : setQuery}
            emptyText={value.kind === "playlists" ? "No playlists yet." : "Nothing found."}
          />
        </div>
      )}

      {value.kind === "library_roots" && (
        <CheckList
          label="Library folders"
          loading={roots.isLoading}
          error={roots.isError}
          items={(roots.data?.items ?? []).map((r) => ({ id: r.id, name: r.name, hint: r.read_only ? "read-only" : undefined }))}
          checked={ids}
          onToggle={toggle}
        />
      )}
      {value.kind === "locations" && (
        <CheckList
          label="Storage locations"
          loading={locations.isLoading}
          error={locations.isError}
          items={(locations.data?.items ?? []).map((l) => ({ id: l.id, name: l.name, hint: l.mode === "read_only" ? "read-only" : undefined }))}
          checked={ids}
          onToggle={toggle}
        />
      )}
      {value.kind === "collections" && (
        <>
          <CheckList
            label="Collections"
            loading={collections.isLoading}
            error={collections.isError}
            items={(collections.data?.items ?? []).map((c) => ({ id: c.id, name: c.name, hint: c.scope === "system" ? `${kindLabel(c.kind)} · for everyone` : kindLabel(c.kind) }))}
            checked={ids}
            onToggle={toggle}
          />
          <p className="text-sm text-muted-foreground">The recordings each collection owns; one in several collections is copied once.</p>
        </>
      )}
      {value.kind === "all" && <p className="text-sm text-muted-foreground">Every file in the library{value.filters ? " that matches the conditions below" : ""}.</p>}
    </div>
  );
}

function CheckList({
  label,
  items,
  checked,
  onToggle,
  loading,
  error,
}: {
  label: string;
  items: { id: string; name: string; hint?: string }[];
  checked: string[];
  onToggle: (id: string, on: boolean) => void;
  loading: boolean;
  error: boolean;
}) {
  if (loading) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (error) return <p className="text-sm text-destructive">Couldn’t load the list. You may not have access to it.</p>;
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Nothing to choose from yet.</p>;
  return (
    <fieldset className="grid gap-1.5">
      <legend className="sr-only">{label}</legend>
      {items.map((item) => (
        <Label key={item.id} className="flex items-center gap-2.5 rounded-lg border px-3 py-2 font-normal">
          <Checkbox checked={checked.includes(item.id)} onCheckedChange={(on) => onToggle(item.id, on === true)} />
          <span className="min-w-0 flex-1 truncate text-sm">{item.name}</span>
          {item.hint && <span className="text-xs text-muted-foreground">{item.hint}</span>}
        </Label>
      ))}
    </fieldset>
  );
}
