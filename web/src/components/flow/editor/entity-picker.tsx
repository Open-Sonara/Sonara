"use client";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useGenres } from "@/components/metadata/genre-picker";
import { useMoods } from "@/components/metadata/mood-picker";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { useVersionTypes } from "@/components/versions/versions";
import { albumsApi, artistsApi, devicesApi, libraryApi, playlistsApi, rolesApi, searchApi, tracksApi, webhooksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { flowApi, flowKeys } from "@/lib/flow/api";
import type { FlowCatalog, FlowFieldType } from "@/lib/flow/types";
import { buildGenreTree, flattenTree } from "@/lib/metadata/genre-tree";
import { roleLabel } from "@/lib/auth/permissions";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

/** Field types that pick a stored thing by id (contract §4). */
export const ENTITY_FIELD_TYPES: ReadonlySet<FlowFieldType> = new Set([
  "track",
  "album",
  "artist",
  "playlist",
  "playlist_folder",
  "user",
  "role",
  "library_root",
  "device",
  "genre",
  "mood",
  "version_type",
  "event",
  "workflow",
  "notification_webhook",
]);

const SEARCHED: ReadonlySet<string> = new Set(["track", "album", "artist", "user"]);

const PLACEHOLDERS: Record<string, string> = {
  track: "Search for a track",
  album: "Search for an album",
  artist: "Search for an artist",
  playlist: "Choose a playlist",
  playlist_folder: "Choose a folder",
  user: "Search for a person",
  role: "Choose a role",
  library_root: "Choose a library folder",
  device: "Choose a device",
  genre: "Choose a genre",
  mood: "Choose a mood or activity",
  version_type: "Choose a version type",
  event: "Choose an event",
  workflow: "Choose a workflow",
  notification_webhook: "Choose a webhook",
};

/** Lists the pickers (and node summaries) read; each loads only when `need` includes its type. */
export function useEntityLists(need: ReadonlySet<string>, catalog: FlowCatalog | undefined, excludeWorkflowId?: string) {
  const playlists = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list, enabled: need.has("playlist") || need.has("playlist_folder"), staleTime: 60_000 });
  const roles = useQuery({ queryKey: queryKeys.roles, queryFn: rolesApi.list, enabled: need.has("role"), staleTime: 300_000, retry: false });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, enabled: need.has("library_root"), staleTime: 60_000, retry: false });
  const devices = useQuery({ queryKey: queryKeys.devices, queryFn: devicesApi.list, enabled: need.has("device"), staleTime: 60_000 });
  const webhooks = useQuery({ queryKey: queryKeys.webhooks, queryFn: webhooksApi.list, enabled: need.has("notification_webhook"), staleTime: 60_000 });
  const workflows = useQuery({ queryKey: flowKeys.list("all", ""), queryFn: () => flowApi.list({ scope: "all" }), enabled: need.has("workflow"), staleTime: 30_000 });
  const genres = useGenres();
  const moods = useMoods();
  const versionTypes = useVersionTypes();

  return useMemo(() => {
    const options: Record<string, SelectOption[]> = {
      playlist: (playlists.data?.playlists ?? []).map((p) => ({ value: p.id, label: p.name, hint: p.is_owner ? undefined : p.owner.display_name })),
      playlist_folder: (playlists.data?.folders ?? []).map((f) => ({ value: f.id, label: f.name, depth: f.depth })),
      role: (roles.data?.items ?? []).map((r) => ({ value: String(r.code), label: r.name || roleLabel(String(r.code)) })),
      library_root: (roots.data?.items ?? []).map((r) => ({ value: r.id, label: r.name, hint: r.read_only ? "read-only" : undefined })),
      device: (devices.data?.items ?? []).map((d) => ({ value: d.id, label: d.name, hint: d.online ? "online" : undefined })),
      notification_webhook: (webhooks.data?.items ?? []).map((w) => ({ value: w.id, label: w.name, hint: `${w.kind === "discord" ? "Discord" : "Webhook"} · ${w.url_hint}` })),
      workflow: (workflows.data?.items ?? []).filter((w) => w.id !== excludeWorkflowId).map((w) => ({ value: w.id, label: w.name, hint: w.enabled ? undefined : "off" })),
      genre: flattenTree(buildGenreTree(genres.data?.items ?? [])).map((g) => ({ value: g.id, label: g.name, depth: g.depth - 1 })),
      mood: [
        ...(moods.data?.moods ?? []).map((m) => ({ value: m.id, label: m.name, group: "Moods" })),
        ...(moods.data?.activities ?? []).map((m) => ({ value: m.id, label: m.name, group: "Activities" })),
      ],
      version_type: (versionTypes.data?.items ?? []).map((t) => ({ value: t.slug, label: t.name })),
      event: (catalog?.nodes ?? [])
        .filter((nt) => nt.category === "trigger" && nt.type.startsWith("trigger.") && !["trigger.schedule", "trigger.manual", "trigger.webhook"].includes(nt.type))
        .map((nt) => ({ value: nt.type.slice("trigger.".length), label: nt.label, group: nt.group })),
    };
    const loading: Record<string, boolean> = {
      playlist: playlists.isLoading,
      playlist_folder: playlists.isLoading,
      role: roles.isLoading,
      library_root: roots.isLoading,
      device: devices.isLoading,
      notification_webhook: webhooks.isLoading,
      workflow: workflows.isLoading,
      genre: genres.isLoading,
      mood: moods.isLoading,
      version_type: versionTypes.isLoading,
    };
    const errors: Record<string, unknown> = { role: roles.error, library_root: roots.error, notification_webhook: webhooks.error, workflow: workflows.error };
    return { options, loading, errors };
  }, [catalog, devices.data, devices.isLoading, excludeWorkflowId, genres.data, genres.isLoading, moods.data, moods.isLoading, playlists.data, playlists.isLoading, roles.data, roles.error, roles.isLoading, roots.data, roots.error, roots.isLoading, versionTypes.data, versionTypes.isLoading, webhooks.data, webhooks.error, webhooks.isLoading, workflows.data, workflows.error, workflows.isLoading]);
}

export type EntityLists = ReturnType<typeof useEntityLists>;

function useSearchOptions(type: string, query: string): { options: SelectOption[]; loading: boolean } {
  const q = useDebouncedValue(query.trim(), 250);
  const library = useQuery({
    queryKey: ["search", "flow", type, q],
    queryFn: ({ signal }) => searchApi.search(q, 15, signal),
    enabled: q.length > 0 && (type === "track" || type === "album" || type === "artist"),
  });
  const people = useQuery({
    queryKey: ["people", "flow", q],
    queryFn: ({ signal }) => playlistsApi.people(q, signal),
    enabled: q.length > 0 && type === "user",
  });
  let options: SelectOption[] = [];
  if (type === "track") options = (library.data?.tracks ?? []).map((t) => ({ value: t.id, label: t.title, hint: t.artists.map((a) => a.name).join(", ") }));
  if (type === "album") options = (library.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  if (type === "artist") options = (library.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  if (type === "user") options = (people.data?.items ?? []).map((p) => ({ value: p.id, label: p.display_name, hint: `@${p.username}` }));
  return { options, loading: (library.isFetching || people.isFetching) && options.length === 0 };
}

/** The name of a searched entity that's already chosen (tracks, albums and artists are read by id). */
function useChosenName(type: string, id: string | null, known: string | undefined): string | undefined {
  const enabled = Boolean(id) && !known;
  const track = useQuery({ queryKey: queryKeys.track(id ?? ""), queryFn: () => tracksApi.get(id as string), enabled: enabled && type === "track", staleTime: 300_000, retry: false });
  const album = useQuery({ queryKey: queryKeys.album(id ?? ""), queryFn: () => albumsApi.get(id as string), enabled: enabled && type === "album", staleTime: 300_000, retry: false });
  const artist = useQuery({ queryKey: queryKeys.artist(id ?? ""), queryFn: () => artistsApi.get(id as string), enabled: enabled && type === "artist", staleTime: 300_000, retry: false });
  return known ?? track.data?.title ?? album.data?.title ?? artist.data?.name;
}

/**
 * A searchable picker for an entity field. Lists come from the existing APIs (playlists, roles, library folders,
 * devices, webhooks, workflows, genres, moods, version types); tracks, albums, artists and people are searched.
 */
export function EntityPicker({
  type,
  value,
  onChange,
  label,
  lists,
  labels,
  onLabel,
  invalid,
}: {
  type: FlowFieldType;
  value: string | null;
  onChange: (value: string | null) => void;
  label: string;
  lists: EntityLists;
  /** Names of things chosen in this session (for searched types). */
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  invalid?: boolean;
}) {
  const [query, setQuery] = useState("");
  const searched = SEARCHED.has(type);
  const search = useSearchOptions(searched ? type : "", query);
  const fixed = lists.options[type] ?? [];
  const known = value ? (labels[value] ?? fixed.find((o) => o.value === value)?.label) : undefined;
  const chosen = useChosenName(type, value, known);
  const error = lists.errors[type];
  return (
    <div className="grid gap-1">
      <SingleSelect
        value={value}
        onChange={(v, option) => {
          onLabel(v, option.label);
          onChange(v);
        }}
        options={searched ? search.options : fixed}
        selectedLabel={chosen ?? (value ? (type === "user" ? "A person (chosen earlier)" : value) : undefined)}
        placeholder={PLACEHOLDERS[type] ?? "Choose"}
        label={label}
        loading={searched ? search.loading : lists.loading[type]}
        onQueryChange={searched ? setQuery : undefined}
        emptyText={searched ? "Nothing found." : "Nothing to choose from yet."}
        invalid={invalid}
      />
      {Boolean(error) && <p className="text-xs text-destructive">Couldn’t load the list. You may not have access to it.</p>}
    </div>
  );
}
