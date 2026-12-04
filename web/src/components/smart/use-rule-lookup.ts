"use client";

import { useQueries } from "@tanstack/react-query";
import { useMemo } from "react";
import { useGenres } from "@/components/metadata/genre-picker";
import { useMoods } from "@/components/metadata/mood-picker";
import { albumsApi, artistsApi } from "@/lib/api/endpoints";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { queryKeys } from "@/lib/api/query-keys";
import type { RuleGroup } from "@/lib/api/types";
import type { Lookup } from "@/lib/smart/format";
import { isGroup } from "@/lib/smart/rules";
import { useTags } from "@/components/metadata/use-tags";
import { useVersionTypes } from "@/components/versions/versions";

const ALBUM_TYPE_NAMES: Record<string, string> = { album: "Album", single: "Single", ep: "EP", compilation: "Compilation", live: "Live album", soundtrack: "Soundtrack", remix: "Remix album", other: "Other" };

/** Every value used with an exact artist/album field in the tree. */
function entityIds(tree: RuleGroup | null | undefined, field: "artist_id" | "album_id" | "collection"): string[] {
  const out = new Set<string>();
  const walk = (group: RuleGroup) => {
    for (const node of group.rules) {
      if (isGroup(node)) walk(node);
      else if (node.field === field && typeof node.value === "string" && node.value) out.add(node.value);
    }
  };
  if (tree) walk(tree);
  return [...out];
}

/** Names for genre, mood, tag, artist and album ids in a rule tree (for summaries and the builder). */
export function useRuleLookup(tree: RuleGroup | null | undefined, extra: Record<string, string> = {}): { lookup: Lookup; labels: Record<string, string> } {
  const genres = useGenres();
  const moods = useMoods();
  const tags = useTags();
  const versionTypes = useVersionTypes();
  const artistIds = useMemo(() => entityIds(tree, "artist_id"), [tree]);
  const albumIds = useMemo(() => entityIds(tree, "album_id"), [tree]);
  const artists = useQueries({ queries: artistIds.map((id) => ({ queryKey: queryKeys.artist(id), queryFn: () => artistsApi.get(id), staleTime: 300_000, retry: false })) });
  const albums = useQueries({ queries: albumIds.map((id) => ({ queryKey: queryKeys.album(id), queryFn: () => albumsApi.get(id), staleTime: 300_000, retry: false })) });
  const collectionIds = useMemo(() => entityIds(tree, "collection"), [tree]);
  const collections = useQueries({ queries: collectionIds.map((id) => ({ queryKey: collectionKeys.detail(id), queryFn: () => collectionsApi.get(id), staleTime: 300_000, retry: false })) });

  const labels: Record<string, string> = {};
  artists.forEach((q, i) => {
    if (q.data) labels[artistIds[i]] = q.data.name;
  });
  albums.forEach((q, i) => {
    if (q.data) labels[albumIds[i]] = q.data.title;
  });
  collections.forEach((q, i) => {
    if (q.data) labels[collectionIds[i]] = q.data.name;
  });
  Object.assign(labels, extra);

  const lookup: Lookup = (kind, value) => {
    if (kind === "genre") return genres.data?.items.find((g) => g.id === value)?.name;
    if (kind === "mood") return [...(moods.data?.moods ?? []), ...(moods.data?.activities ?? [])].find((m) => m.id === value)?.name;
    if (kind === "tag") return tags.data?.items.find((t) => t.id === value)?.name;
    if (kind === "version") return versionTypes.data?.items.find((t) => t.slug === value)?.name;
    if (kind === "album_type") return ALBUM_TYPE_NAMES[value];
    return labels[value];
  };
  return { lookup, labels };
}
