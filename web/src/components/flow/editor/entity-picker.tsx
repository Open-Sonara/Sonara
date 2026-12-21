"use client";

import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { useGenres } from "@/components/metadata/genre-picker";
import { useMoods } from "@/components/metadata/mood-picker";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { useVersionTypes } from "@/components/versions/versions";
import { blendPickerApi, blendPickerHint, blendPickerKeys } from "@/lib/blend/flow";
import { collectionProfilesApi, collectionProfileKeys } from "@/lib/collections/flow";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { kindLabel } from "@/lib/collections/labels";
import { flowQualityProfiles, qualityProfileHint, qualityProfileOptionKeys, qualityProfileOptionsApi } from "@/lib/quality/flow";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { albumsApi, artistsApi, devicesApi, libraryApi, playlistsApi, rolesApi, searchApi, subscriptionsApi, tracksApi, webhooksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { flowApi, flowKeys } from "@/lib/flow/api";
import type { FlowCatalog, FlowFieldType } from "@/lib/flow/types";
import { buildGenreTree, flattenTree } from "@/lib/metadata/genre-tree";
import { roleLabel } from "@/lib/auth/permissions";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { migrationPickerApi, migrationPickerKeys } from "@/lib/migration/api";
import { JOB_STATE_LABELS } from "@/lib/migration/types";
import { watchPickerApi, watchPickerKeys } from "@/lib/watch/api";
import { LIFECYCLE_LABELS, TARGET_KIND_LABELS } from "@/lib/watch/types";
import { vaultPickerApi, vaultPickerKeys } from "@/lib/vault/flow";
import { useDashboards } from "@/lib/insights/w4/use-dashboards";
import { useReports } from "@/lib/insights/w4/use-reports";
import { presetHint, vizPickerApi, vizPickerKeys } from "@/lib/viz-app/flow";

export { ENTITY_FIELD_TYPES } from "@/lib/flow/editor/fields";

/** The collections a picker lists: everything the person can see that isn't archived (the API's maximum). */
const PICKER_COLLECTIONS = { scope: "all", state: "current", sort: "name", limit: 200 } as const;

const SEARCHED: ReadonlySet<string> = new Set(["track", "album", "artist", "user", "release_group"]);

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
  subscription: "Choose a subscription",
  storage_location: "Choose a storage location",
  collection: "Choose a collection",
  collection_profile: "Choose a collection profile",
  quality_profile: "Choose a quality profile",
  release_group: "Search for a release",
  monitoring_target: "Choose a monitoring target",
  migration_source: "Choose a migration source",
  migration_job: "Choose a migration",
  vault_policy: "Choose a backup policy",
  vault_destination: "Choose a backup destination",
  vault_recovery_point: "Choose a recovery point",
  blend: "Choose a Blend",
  insights_report: "Choose a report",
  insights_dashboard: "Choose a dashboard",
  visualizer_preset: "Choose a preset",
  visualizer_collection: "Choose a collection of presets",
  visualizer_light: "Choose lights",
};

/** Lists the pickers (and node summaries) read; each loads only when `need` includes its type. */
export function useEntityLists(need: ReadonlySet<string>, catalog: FlowCatalog | undefined, excludeWorkflowId?: string) {
  const playlists = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list, enabled: need.has("playlist") || need.has("playlist_folder"), staleTime: 60_000 });
  const roles = useQuery({ queryKey: queryKeys.roles, queryFn: rolesApi.list, enabled: need.has("role"), staleTime: 300_000, retry: false });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, enabled: need.has("library_root"), staleTime: 60_000, retry: false });
  const devices = useQuery({ queryKey: queryKeys.devices, queryFn: devicesApi.list, enabled: need.has("device"), staleTime: 60_000 });
  const webhooks = useQuery({ queryKey: queryKeys.webhooks, queryFn: webhooksApi.list, enabled: need.has("notification_webhook"), staleTime: 60_000 });
  const workflows = useQuery({ queryKey: flowKeys.list("all", ""), queryFn: () => flowApi.list({ scope: "all" }), enabled: need.has("workflow"), staleTime: 30_000 });
  const subscriptions = useQuery({ queryKey: queryKeys.subscriptions, queryFn: subscriptionsApi.list, enabled: need.has("subscription"), staleTime: 60_000, retry: false });
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), enabled: need.has("storage_location"), staleTime: 60_000, retry: false });
  const collectionsList = useQuery({ queryKey: collectionKeys.list(PICKER_COLLECTIONS), queryFn: () => collectionsApi.list(PICKER_COLLECTIONS), enabled: need.has("collection"), staleTime: 60_000, retry: false });
  const profiles = useQuery({ queryKey: collectionProfileKeys.list, queryFn: collectionProfilesApi.list, enabled: need.has("collection_profile"), staleTime: 60_000, retry: false });
  const qualityProfiles = useQuery({ queryKey: qualityProfileOptionKeys.list, queryFn: qualityProfileOptionsApi.list, enabled: need.has("quality_profile"), staleTime: 60_000, retry: false });
  const targets = useQuery({ queryKey: watchPickerKeys.targets, queryFn: watchPickerApi.targets, enabled: need.has("monitoring_target"), staleTime: 60_000, retry: false });
  const migrationSources = useQuery({ queryKey: migrationPickerKeys.sources, queryFn: migrationPickerApi.sources, enabled: need.has("migration_source"), staleTime: 60_000, retry: false });
  const migrationJobs = useQuery({ queryKey: migrationPickerKeys.jobs, queryFn: migrationPickerApi.jobs, enabled: need.has("migration_job"), staleTime: 60_000, retry: false });
  const vaultPolicies = useQuery({ queryKey: vaultPickerKeys.choices("policy"), queryFn: () => vaultPickerApi.choices("policy"), enabled: need.has("vault_policy"), staleTime: 60_000, retry: false });
  const vaultDestinations = useQuery({ queryKey: vaultPickerKeys.choices("destination"), queryFn: () => vaultPickerApi.choices("destination"), enabled: need.has("vault_destination"), staleTime: 60_000, retry: false });
  const vaultPoints = useQuery({ queryKey: vaultPickerKeys.choices("recovery_point"), queryFn: () => vaultPickerApi.choices("recovery_point"), enabled: need.has("vault_recovery_point"), staleTime: 30_000, retry: false });
  const blends = useQuery({ queryKey: blendPickerKeys.list, queryFn: blendPickerApi.list, enabled: need.has("blend"), staleTime: 60_000, retry: false });
  const insightsReports = useReports(need.has("insights_report"));
  const insightsDashboards = useDashboards(need.has("insights_dashboard"));
  const vizPresets = useQuery({ queryKey: vizPickerKeys.presets, queryFn: ({ signal }) => vizPickerApi.presets(signal), enabled: need.has("visualizer_preset"), staleTime: 60_000, retry: false });
  const vizCollections = useQuery({ queryKey: vizPickerKeys.collections, queryFn: vizPickerApi.collections, enabled: need.has("visualizer_collection"), staleTime: 60_000, retry: false });
  const vizLights = useQuery({ queryKey: vizPickerKeys.lights, queryFn: vizPickerApi.lights, enabled: need.has("visualizer_light"), staleTime: 60_000, retry: false });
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
      subscription: (subscriptions.data?.items ?? []).map((s) => ({ value: s.id, label: s.name, hint: s.enabled ? s.provider : `${s.provider} · off` })),
      storage_location: (locations.data?.items ?? []).map((l) => ({ value: l.id, label: l.name, hint: l.enabled ? `${l.tier} · ${l.provider.name}` : `${l.provider.name} · off` })),
      collection: (collectionsList.data?.items ?? []).map((c) => ({ value: c.id, label: c.name, hint: c.scope === "system" ? `${kindLabel(c.kind)} · for everyone` : kindLabel(c.kind) })),
      collection_profile: (profiles.data?.items ?? []).map((p) => ({ value: p.id, label: p.name, hint: p.scope === "system" ? "Server profile" : undefined })),
      quality_profile: flowQualityProfiles(qualityProfiles.data?.items ?? []).map((p) => ({ value: p.id, label: p.name, hint: qualityProfileHint(p) })),
      monitoring_target: (targets.data?.items ?? []).filter((t) => t.state !== "archived").map((t) => ({ value: t.id, label: t.name, hint: t.state === "paused" ? `${TARGET_KIND_LABELS[t.kind]} · paused` : TARGET_KIND_LABELS[t.kind] })),
      migration_source: (migrationSources.data?.items ?? []).map((s) => ({ value: s.id, label: s.name, hint: s.scope === "server" ? `${s.adapter} · server` : s.adapter })),
      migration_job: (migrationJobs.data?.items ?? []).map((j) => ({ value: j.id, label: `${j.kind === "sync" ? "Sync" : "Migration"} of ${new Date(j.created_at).toLocaleDateString()}`, hint: JOB_STATE_LABELS[j.state] })),
      vault_policy: (vaultPolicies.data?.items ?? []).map((c) => ({ value: c.id, label: c.name, hint: c.hint ?? undefined })),
      vault_destination: (vaultDestinations.data?.items ?? []).map((c) => ({ value: c.id, label: c.name, hint: c.hint ?? undefined })),
      vault_recovery_point: (vaultPoints.data?.items ?? []).map((c) => ({ value: c.id, label: c.name, hint: c.hint ?? undefined })),
      blend: (blends.data ?? []).map((b) => ({ value: b.id, label: b.name, hint: blendPickerHint(b) })),
      insights_report: (insightsReports.data?.items ?? []).map((r) => ({ value: r.id, label: r.name, hint: r.scope === "administrative" ? "administrative" : undefined })),
      insights_dashboard: (insightsDashboards.data?.items ?? []).map((d) => ({ value: d.id, label: d.name, hint: d.administrative ? "administrative" : undefined })),
      visualizer_preset: (vizPresets.data ?? []).map((p) => ({ value: p.ref, label: p.name, hint: presetHint(p) })),
      visualizer_collection: (vizCollections.data?.items ?? []).map((c) => ({ value: c.id, label: c.name })),
      visualizer_light: (vizLights.data?.items ?? []).map((l) => ({ value: l.id, label: l.name })),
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
      subscription: subscriptions.isLoading,
      storage_location: locations.isLoading,
      collection: collectionsList.isLoading,
      collection_profile: profiles.isLoading,
      quality_profile: qualityProfiles.isLoading,
      monitoring_target: targets.isLoading,
      migration_source: migrationSources.isLoading,
      migration_job: migrationJobs.isLoading,
      vault_policy: vaultPolicies.isLoading,
      vault_destination: vaultDestinations.isLoading,
      vault_recovery_point: vaultPoints.isLoading,
      blend: blends.isLoading,
      insights_report: insightsReports.isLoading,
      insights_dashboard: insightsDashboards.isLoading,
      visualizer_preset: vizPresets.isLoading,
      visualizer_collection: vizCollections.isLoading,
      visualizer_light: vizLights.isLoading,
      genre: genres.isLoading,
      mood: moods.isLoading,
      version_type: versionTypes.isLoading,
    };
    const errors: Record<string, unknown> = { role: roles.error, library_root: roots.error, notification_webhook: webhooks.error, workflow: workflows.error, subscription: subscriptions.error, storage_location: locations.error, collection: collectionsList.error, collection_profile: profiles.error, quality_profile: qualityProfiles.error, monitoring_target: targets.error, migration_source: migrationSources.error, migration_job: migrationJobs.error, vault_policy: vaultPolicies.error, vault_destination: vaultDestinations.error, vault_recovery_point: vaultPoints.error, blend: blends.error, insights_report: insightsReports.error, insights_dashboard: insightsDashboards.error, visualizer_preset: vizPresets.error, visualizer_collection: vizCollections.error, visualizer_light: vizLights.error };
    return { options, loading, errors };
  }, [vizPresets.data, vizPresets.error, vizPresets.isLoading, vizCollections.data, vizCollections.error, vizCollections.isLoading, vizLights.data, vizLights.error, vizLights.isLoading, insightsReports.data, insightsReports.error, insightsReports.isLoading, insightsDashboards.data, insightsDashboards.error, insightsDashboards.isLoading, blends.data, blends.error, blends.isLoading, catalog, collectionsList.data, collectionsList.error, collectionsList.isLoading, profiles.data, profiles.error, profiles.isLoading, qualityProfiles.data, qualityProfiles.error, qualityProfiles.isLoading, targets.data, targets.error, targets.isLoading, migrationSources.data, migrationSources.error, migrationSources.isLoading, migrationJobs.data, migrationJobs.error, migrationJobs.isLoading, vaultPolicies.data, vaultPolicies.error, vaultPolicies.isLoading, vaultDestinations.data, vaultDestinations.error, vaultDestinations.isLoading, vaultPoints.data, vaultPoints.error, vaultPoints.isLoading, devices.data, devices.isLoading, excludeWorkflowId, genres.data, genres.isLoading, locations.data, locations.error, locations.isLoading, moods.data, moods.isLoading, playlists.data, playlists.isLoading, roles.data, roles.error, roles.isLoading, roots.data, roots.error, roots.isLoading, subscriptions.data, subscriptions.error, subscriptions.isLoading, versionTypes.data, versionTypes.isLoading, webhooks.data, webhooks.error, webhooks.isLoading, workflows.data, workflows.error, workflows.isLoading]);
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
    queryKey: flowKeys.people(q),
    queryFn: ({ signal }) => flowApi.people({ q }, signal),
    enabled: q.length > 0 && type === "user",
  });
  const releases = useQuery({
    queryKey: watchPickerKeys.releases(q),
    queryFn: ({ signal }) => watchPickerApi.releases(q, signal),
    enabled: q.length > 0 && type === "release_group",
    retry: false,
  });
  let options: SelectOption[] = [];
  if (type === "track") options = (library.data?.tracks ?? []).map((t) => ({ value: t.id, label: t.title, hint: t.artists.map((a) => a.name).join(", ") }));
  if (type === "album") options = (library.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  if (type === "artist") options = (library.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  if (type === "user") options = (people.data?.items ?? []).map((p) => ({ value: p.id, label: p.display_name, hint: `@${p.username}` }));
  if (type === "release_group") options = (releases.data?.items ?? []).map((r) => ({ value: r.release_group_id, label: r.title, hint: [r.artist_name, LIFECYCLE_LABELS[r.lifecycle]].filter(Boolean).join(" · ") }));
  return { options, loading: (library.isFetching || people.isFetching || releases.isFetching) && options.length === 0 };
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Names of people chosen earlier (`GET /flow/people?ids=`), by id. */
function usePeopleNames(ids: string[]): Record<string, string> {
  const wanted = ids.filter((id) => UUID_RE.test(id)).sort();
  const key = wanted.join(",");
  const people = useQuery({
    queryKey: flowKeys.peopleByIds(key),
    queryFn: ({ signal }) => flowApi.people({ ids: wanted }, signal),
    enabled: wanted.length > 0,
    staleTime: 300_000,
    retry: false,
  });
  return useMemo(() => Object.fromEntries((people.data?.items ?? []).map((p) => [p.id, p.display_name])), [people.data]);
}

/** The name of a searched entity that's already chosen (tracks, albums, artists, people and releases are read by id). */
function useChosenName(type: string, id: string | null, known: string | undefined): string | undefined {
  const enabled = Boolean(id) && !known;
  const track = useQuery({ queryKey: queryKeys.track(id ?? ""), queryFn: () => tracksApi.get(id as string), enabled: enabled && type === "track", staleTime: 300_000, retry: false });
  const album = useQuery({ queryKey: queryKeys.album(id ?? ""), queryFn: () => albumsApi.get(id as string), enabled: enabled && type === "album", staleTime: 300_000, retry: false });
  const artist = useQuery({ queryKey: queryKeys.artist(id ?? ""), queryFn: () => artistsApi.get(id as string), enabled: enabled && type === "artist", staleTime: 300_000, retry: false });
  const release = useQuery({ queryKey: watchPickerKeys.release(id ?? ""), queryFn: () => watchPickerApi.release(id as string), enabled: enabled && type === "release_group", staleTime: 300_000, retry: false });
  const people = usePeopleNames(enabled && type === "user" && id ? [id] : []);
  return known ?? track.data?.title ?? album.data?.title ?? artist.data?.name ?? release.data?.summary.title ?? (id ? people[id] : undefined);
}

/**
 * A searchable picker for an entity field. Lists come from the existing APIs (playlists, roles, library folders,
 * devices, webhooks, workflows, genres, moods, version types, monitoring targets, Vault policies, destinations and
 * recovery points, Blends, Insights reports and dashboards); tracks, albums, artists, people and releases (Sonara Watch's release groups) are searched.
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
        selectedLabel={chosen ?? (value ? (type === "user" ? "A person who can’t be found (removed or disabled)" : value) : undefined)}
        placeholder={PLACEHOLDERS[type] ?? "Choose"}
        label={label}
        nameWithValue
        loading={searched ? search.loading : lists.loading[type]}
        onQueryChange={searched ? setQuery : undefined}
        emptyText={searched ? "Nothing found." : "Nothing to choose from yet."}
        invalid={invalid}
      />
      {Boolean(error) && <p className="text-xs text-destructive">Couldn’t load the list. You may not have access to it.</p>}
    </div>
  );
}

/**
 * A list of people (an approval's deciders): each chosen person as a removable chip, a search to add more, and with
 * `renderTemplate` values from the workflow (each one must give a person's id).
 */
export function PeoplePicker({
  value,
  onChange,
  label,
  labels,
  onLabel,
  invalid,
  disabled,
  renderTemplate,
}: {
  value: unknown;
  onChange: (value: string[]) => void;
  label: string;
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  invalid?: boolean;
  disabled?: boolean;
  /** Renders an entry that is a `{{ … }}` value (absent: such entries can only be removed). */
  renderTemplate?: (entry: string, index: number, set: (next: string) => void) => ReactNode;
}) {
  const entries = Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
  const [query, setQuery] = useState("");
  const search = useSearchOptions("user", query);
  const names = usePeopleNames(entries.filter((e) => !labels[e]));
  const isTemplate = (e: string) => e.includes("{{");
  const people = entries.map((e, i) => ({ e, i })).filter(({ e }) => !isTemplate(e));
  const templates = entries.map((e, i) => ({ e, i })).filter(({ e }) => isTemplate(e));
  const remove = (index: number) => onChange(entries.filter((_, j) => j !== index));
  return (
    <div className="grid gap-1.5">
      {people.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={`${label}: chosen`}>
          {people.map(({ e, i }) => {
            const name = labels[e] ?? names[e] ?? "A person who can’t be found";
            return (
              <li key={`${e}-${i}`} className="inline-flex items-center gap-1 rounded-full border bg-muted/50 py-0.5 pr-0.5 pl-2.5 text-sm">
                {name}
                {!disabled && (
                  <Button type="button" size="icon-sm" variant="ghost" className="size-6 rounded-full" onClick={() => remove(i)} aria-label={`Remove ${name}`}>
                    <X aria-hidden />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {templates.map(({ e, i }) => (
        <div key={`t-${i}`} className="flex items-start gap-1.5">
          <div className="min-w-0 flex-1">{renderTemplate ? renderTemplate(e, i, (next) => onChange(entries.map((x, j) => (j === i ? next : x)))) : <code className="text-xs">{e}</code>}</div>
          {!disabled && (
            <Button type="button" size="icon-sm" variant="ghost" onClick={() => remove(i)} aria-label={`Remove ${label} value ${i + 1}`}>
              <X aria-hidden />
            </Button>
          )}
        </div>
      ))}
      {!disabled && (
        <SingleSelect
          value={null}
          onChange={(v, option) => {
            onLabel(v, option.label);
            if (!entries.includes(v)) onChange([...entries, v]);
          }}
          options={search.options.filter((o) => !entries.includes(o.value))}
          placeholder={entries.length ? "Add another person" : "Search for a person"}
          label={`Add to ${label}`}
          loading={search.loading}
          onQueryChange={setQuery}
          emptyText="Nothing found."
          invalid={invalid}
        />
      )}
      {!disabled && renderTemplate && (
        <button
          type="button"
          className="justify-self-start text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
          onClick={() => onChange([...entries, "{{ }}"])}
        >
          Add a value from the workflow
        </button>
      )}
    </div>
  );
}
