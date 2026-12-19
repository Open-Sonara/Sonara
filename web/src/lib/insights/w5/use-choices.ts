"use client";

/**
 * Sonara Insights (Phase 43), W5: what plays can be chosen by, and what is chosen called. Deleting works while Insights is
 * off, so nothing here needs it: devices then come from one's own list of them, and only sessions can't be listed.
 * Not desktop-synced; no `next/*` imports.
 */
import { useQueries, useQuery } from "@tanstack/react-query";
import { albumsApi, artistsApi, devicesApi, searchApi, tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { importedHistoryApi, importedHistoryKeys } from "@/lib/migration/history";
import { formatDay } from "@/lib/stats/stats";
import { localDayOf } from "@/lib/timemachine/sessions";
import { formatDateTime } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { insightsApi, retryInsights } from "../api";
import { useInsightsPreferences } from "../use-insights";
import { knownNames, rememberNames, useNames } from "../w4/names";
import { type FieldValues, optionsFound, type ValueOption } from "../w4/use-values";
import { type ChoiceKind, deletingApi, deletingKeys, type PlayChoice, playsText, type SessionChoice } from "./deleting";

const NONE: FieldValues = { options: [], loading: false, failed: false, searches: false, cut: false };
const ENTITIES = { artists: "artist", albums: "album", tracks: "track" } as const;
type Music = keyof typeof ENTITIES;

const APPS: Record<string, string> = { web: "Website", desktop: "Desktop app" };
const SOURCES: Record<string, string> = { native: "Played in Sonara", imported: "Imports that were removed" };

/** Whether Insights answers questions for this person now. */
export function useInsightsOn(enabled = true): boolean {
  const { data } = useInsightsPreferences(enabled, 60_000);
  return Boolean(data?.available && data.enabled);
}

/** Artists, albums or songs whose name somebody types. */
export function useMusicFound(kind: Music, query: string, open: boolean): FieldValues {
  const q = useDebouncedValue(query.trim(), 250);
  const found = useQuery({ queryKey: ["search", "insights", q], queryFn: ({ signal }) => searchApi.search(q, 25, signal), enabled: open && q.length > 0, staleTime: 60_000 });
  if (!query.trim()) return { ...NONE, searches: true };
  return { options: optionsFound(ENTITIES[kind], found.data), loading: found.isPending || q !== query.trim(), failed: found.isError, searches: true, cut: false };
}

/** What the plays themselves say they were played on (`d:…`, `l:…`, `c:…`), the most used first. */
function usePlayers(enabled: boolean) {
  return useQuery({
    queryKey: deletingKeys.players,
    queryFn: () => insightsApi.query({ dataset: "listening", metrics: ["starts"], dimensions: ["client"], period: { preset: "lifetime" }, limit: 200 }),
    enabled,
    staleTime: 60_000,
    retry: retryInsights,
  });
}

/** One's devices and apps. While Insights is off: the devices in the settings, and Sonara's own apps. */
export function usePlayerOptions(on: boolean, enabled: boolean): { devices: FieldValues; apps: FieldValues } {
  const played = usePlayers(enabled && on);
  const listed = useQuery({ queryKey: queryKeys.devicesAll, queryFn: devicesApi.listAll, enabled, staleTime: 60_000 });
  const known = new Map((listed.data?.items ?? []).map((d) => [`d:${d.id}`, d]));
  const used = (id: string) => {
    const at = known.get(id)?.last_active_at;
    return at ? `last used ${formatDateTime(at)}` : null; // with the time: several browsers have the same name
  };
  const rows = (played.data?.rows ?? []).flatMap((row) => (row.keys.client?.id ? [{ ...row.keys.client, id: row.keys.client.id, starts: Number(row.values.starts?.value ?? 0) }] : []));
  const devices: ValueOption[] =
    on && !played.isError
      ? rows
          .filter((r) => !r.id.startsWith("c:"))
          .map((r) => ({ id: r.id, label: r.label, detail: [playsText(r.starts), r.id.startsWith("l:") || !known.has(r.id) ? (listed.data ? "no longer one of your devices" : null) : used(r.id)].filter(Boolean).join(", ") }))
      : (listed.data?.items ?? []).map((d) => ({ id: `d:${d.id}`, label: d.name, detail: used(`d:${d.id}`)?.replace(/^l/, "L") }));
  const apps: ValueOption[] = Object.entries(APPS).map(([id, label]) => ({ id, label }));
  for (const r of rows) if (r.id.startsWith("c:") && !(r.id.slice(2) in APPS)) apps.push({ id: r.id.slice(2), label: r.label, detail: r.detail });
  const loading = enabled && (listed.isPending || (on && played.isPending));
  return { devices: { ...NONE, options: devices, loading, failed: listed.isError && (!on || played.isError) }, apps: { ...NONE, options: apps } };
}

/** Where plays came from: Sonara itself and each import. Empty without imports: there is nothing to choose then. */
export function useSourceOptions(): FieldValues {
  const { data } = useQuery({ queryKey: importedHistoryKeys.overview, queryFn: importedHistoryApi.get });
  if (!data || (data.sources.length === 0 && data.events_without_source === 0)) return NONE;
  const options: ValueOption[] = [{ id: "native", label: SOURCES.native }];
  for (const s of data.sources) options.push({ id: s.id, label: s.name ?? "A source that was removed", detail: [s.events ? playsText(s.events) : null, s.play_counts ? `play counts of ${s.play_counts.toLocaleString("en-US")} ${s.play_counts === 1 ? "song" : "songs"}` : null].filter(Boolean).join(", ") });
  if (data.events_without_source > 0) options.push({ id: "imported", label: SOURCES.imported, detail: playsText(data.events_without_source) });
  return { ...NONE, options };
}

const clock = (iso: string, timeZone: string) => new Intl.DateTimeFormat("en-US", { timeZone, hour: "numeric", minute: "2-digit" }).format(new Date(iso)).replace("\u202f", " ");

/** "Dec 17, 2026, 2:05 PM to 4:40 PM". */
export function sessionText(session: Pick<SessionChoice, "day" | "started_at" | "ended_at">, timeZone: string): string {
  const next = localDayOf(session.ended_at, timeZone) === session.day ? "" : " the next day";
  return `${formatDay(session.day)}, ${clock(session.started_at, timeZone)} to ${clock(session.ended_at, timeZone)}${next}`;
}

const sessionOption = (s: SessionChoice, timeZone: string): ValueOption => ({
  id: s.id,
  label: sessionText(s, timeZone),
  detail: [playsText(s.starts), s.client?.label, s.artists.map((a) => a.label).join(", ")].filter(Boolean).join(" · "),
});

/** One's sessions in the chosen days, the newest of them. The ones that are only kept as sums can't be chosen. */
export function useSessionOptions(days: { from: string; to: string }, timeZone: string, enabled: boolean): FieldValues {
  const found = useQuery({ queryKey: deletingKeys.sessions(days.from, days.to), queryFn: ({ signal }) => deletingApi.sessions(days.from, days.to, signal), enabled, staleTime: 60_000, retry: retryInsights });
  return { ...NONE, options: (found.data?.items ?? []).filter((s) => !s.summarized).map((s) => sessionOption(s, timeZone)), loading: enabled && found.isPending, failed: found.isError, cut: found.data?.next_cursor != null };
}

// --- names ------------------------------------------------------------------------------------------------------------------

const nameKey = (kind: ChoiceKind, id: string) => `${kind}:${id}`;

export function rememberChoice(kind: ChoiceKind, option: ValueOption): void {
  rememberNames({ [nameKey(kind, option.id)]: option.label });
}

const ASK: Partial<Record<ChoiceKind, (id: string, timeZone: string) => Promise<string>>> = {
  artists: (id) => artistsApi.get(id).then((a) => a.name),
  albums: (id) => albumsApi.get(id).then((a) => a.title),
  tracks: (id) => tracksApi.get(id).then((t) => t.title),
  sessions: (id, timeZone) => deletingApi.session(id).then((s) => sessionText(s, timeZone)),
};
const UNNAMED: Record<ChoiceKind, string> = {
  artists: "An artist no longer in your library",
  albums: "An album no longer in your library",
  tracks: "A song no longer in your library",
  devices: "A device that was removed",
  clients: "An app",
  sources: "A source that was removed",
  sessions: "A listening session",
};

/** What is chosen called. What came with an address has only ids: their names are asked for. */
export function useChoiceNames(choice: PlayChoice, timeZone: string, players: { devices: FieldValues; apps: FieldValues }, sources: FieldValues): (kind: ChoiceKind, id: string) => string {
  const names = useNames();
  const missing = (Object.keys(ASK) as ChoiceKind[]).flatMap((kind) => choice[kind].filter((id) => !knownNames()[nameKey(kind, id)]).map((id) => ({ kind, id })));
  const asked = useQueries({
    queries: missing.map(({ kind, id }) => ({
      queryKey: deletingKeys.name(kind, id),
      queryFn: async () => {
        const name = await ASK[kind]!(id, timeZone);
        rememberNames({ [nameKey(kind, id)]: name });
        return name;
      },
      staleTime: Infinity,
      retry: false,
    })),
  });
  return (kind, id) => {
    const listed = kind === "devices" ? players.devices : kind === "clients" ? players.apps : kind === "sources" ? sources : null;
    const name = names[nameKey(kind, id)] ?? listed?.options.find((o) => o.id === id)?.label ?? (kind === "clients" ? APPS[id] : kind === "sources" ? SOURCES[id] : undefined);
    if (name) return name;
    if (kind === "devices" && id.startsWith("l:")) return id.slice(2);
    if (kind === "clients") return id.replace(/^subsonic:/, "");
    const waiting = asked[missing.findIndex((m) => m.kind === kind && m.id === id)]?.isPending || (kind === "devices" && players.devices.loading);
    return waiting ? "…" : UNNAMED[kind];
  };
}
