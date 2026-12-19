"use client";

/**
 * Sonara Insights (Phase 43): what can be chosen for a field of a filter. Short lists come with the vocabulary; artists,
 * albums and tracks are searched in the library; everything else (codecs, devices, places, people …) is what the data holds:
 * the dataset itself, by that field.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { useGenres } from "@/components/metadata/genre-picker";
import { searchApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { SearchResults } from "@/lib/api/types";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { insightsApi, retryInsights } from "../api";
import { valueName } from "../filters";
import { insightsKeys } from "../keys";
import type { DatasetInfo, FieldInfo, FilterNode, InsightsResult } from "../types";
import type { PageFields } from "./dashboard";
import { entitiesOf, knownNames, rememberNames, useNames } from "./names";

export interface ValueOption {
  id: string;
  label: string;
  detail?: string | null;
}

export interface FieldValues {
  options: ValueOption[];
  loading: boolean;
  failed: boolean;
  /** What is typed is looked up in the library; otherwise the list is narrowed down here. */
  searches: boolean;
  /** There are more than are listed. */
  cut: boolean;
}

const SEARCHED: ReadonlySet<string> = new Set(["artist", "album", "track"]);
const LISTED = 200;
const TRIES = 12;

const withoutMarks = (text: string) => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLocaleLowerCase();

export function matchesText(text: string, query: string): boolean {
  return withoutMarks(text).includes(withoutMarks(query.trim()));
}

/** The artists, albums or tracks a search of the library found. */
export function optionsFound(entity: string, found: SearchResults | undefined): ValueOption[] {
  if (entity === "artist") return (found?.artists ?? []).map((a) => ({ id: a.id, label: a.name }));
  if (entity === "album") return (found?.albums ?? []).map((a) => ({ id: a.id, label: a.title, detail: a.artist?.name }));
  return (found?.tracks ?? []).map((t) => ({ id: t.id, label: t.title, detail: t.artists.map((a) => a.name).join(", ") }));
}

/** The dataset by one of its fields: the values it has, the largest first. Some measures aren't known by every field. */
export async function valuesInData(dataset: DatasetInfo, key: string): Promise<{ options: ValueOption[]; cut: boolean }> {
  let refused: unknown = new Error("Nothing to ask for.");
  for (const metric of dataset.metrics.slice(0, TRIES)) {
    try {
      const result: InsightsResult = await insightsApi.query({ dataset: dataset.key, metrics: [metric.key], dimensions: [key], limit: LISTED, ...(dataset.timeless ? {} : { period: { preset: "lifetime" } }) });
      const options = result.rows.flatMap((row) => {
        const of = row.keys[key];
        return of?.id ? [{ id: of.id, label: of.label, detail: of.detail }] : [];
      });
      const entity = dataset.fields.find((f) => f.key === key)?.kind === "entity";
      rememberNames(Object.fromEntries(options.map((o) => [entity ? o.id : valueName(key, o.id), o.label])));
      return { options, cut: (result.total_rows ?? 0) > result.rows.length };
    } catch (error) {
      refused = error;
      if (!isApiError(error) || error.status !== 422 || error.code !== "validation_error") throw error;
    }
  }
  throw refused;
}

/** For a filter over a whole page (`pageFields`) each field has the dataset its values come from. */
const homeOf = (dataset: DatasetInfo, key: string): DatasetInfo => (dataset as Partial<PageFields>).homes?.[key] ?? dataset;

export function useFieldValues(space: DatasetInfo, field: FieldInfo, query: string, open: boolean): FieldValues {
  const dataset = homeOf(space, field.key);
  const entity = field.kind === "entity" ? field.entity : null;
  const searches = entity !== null && SEARCHED.has(entity);
  const q = useDebouncedValue(query.trim(), 250);
  const dimension = dataset.dimensions.some((d) => d.key === field.key);
  const listed = field.values.length > 0;
  const genres = useGenres();
  const searched = useQuery({ queryKey: ["search", "insights", q], queryFn: ({ signal }) => searchApi.search(q, 25, signal), enabled: open && searches && q.length > 0, staleTime: 60_000 });
  const data = useQuery({
    queryKey: [...insightsKeys.numbers, "values", dataset.key, field.key],
    queryFn: () => valuesInData(dataset, field.key),
    enabled: open && !listed && dimension && entity !== "genre",
    staleTime: 5 * 60_000,
    retry: retryInsights,
  });
  if (listed) return { options: field.values.map((v) => ({ id: v.id, label: v.label })), loading: false, failed: false, searches: false, cut: false };
  if (entity === "genre")
    return { options: (genres.data?.items ?? []).map((g) => ({ id: g.id, label: g.name })).sort((a, b) => a.label.localeCompare(b.label)), loading: genres.isPending, failed: genres.isError, searches: false, cut: false };
  if (searches && query.trim()) {
    return { options: optionsFound(entity, searched.data), loading: searched.isPending || q !== query.trim(), failed: searched.isError, searches, cut: false };
  }
  return { options: data.data?.options ?? [], loading: data.isLoading, failed: data.isError, searches, cut: !searches && (data.data?.cut ?? false) };
}

/**
 * The names of what a filter names: the given ones (an answer's `labels`), the ones known in this session, and what is still
 * missing asked for. null while they're on their way.
 */
export function useFilterNames(dataset: DatasetInfo | null | undefined, filter: FilterNode | null | undefined, given?: Readonly<Record<string, string>>): { names: Record<string, string>; waiting: boolean } {
  const known = useNames();
  useEffect(() => rememberNames(given), [given]);
  const missing = dataset ? entitiesOf(filter, dataset.fields).filter(({ id }) => !given?.[id] && !known[id]) : [];
  const ask = useQuery({
    queryKey: [...insightsKeys.numbers, "names", missing.map(({ field, id }) => `${homeOf(dataset!, field).key}:${field}:${id}`).sort()],
    queryFn: async () => {
      // An answer's `labels` name everything its filter names that is still there.
      const homes = new Map<DatasetInfo, Map<string, string[]>>();
      for (const { field, id } of missing) {
        const fields = homes.get(homeOf(dataset!, field)) ?? new Map<string, string[]>();
        homes.set(homeOf(dataset!, field), fields.set(field, [...(fields.get(field) ?? []), id]));
      }
      const answers = await Promise.all(
        [...homes].map(([ds, fields]) => {
          const parts = [...fields].map(([field, ids]): FilterNode => ({ field, op: "in", value: ids }));
          return insightsApi.query({ dataset: ds.key, metrics: [ds.metrics[0].key], filters: parts.length > 1 ? { any: parts } : parts[0], ...(ds.timeless ? {} : { period: { preset: "today" } }) });
        }),
      );
      const labels: Record<string, string> = Object.assign({}, ...answers.map((a) => a.labels));
      rememberNames(labels);
      return labels;
    },
    enabled: Boolean(dataset) && given === undefined && missing.length > 0,
    staleTime: 5 * 60_000,
    retry: false,
  });
  return { names: { ...knownNames(), ...ask.data, ...given }, waiting: given === undefined && missing.length > 0 && !ask.isFetched };
}
