"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { CatalogBrowse } from "@/components/library/catalog-browse";
import { useGenres } from "@/components/metadata/genre-picker";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { erasApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { eraCounts, eraRange, eraTitle, isEraId } from "@/lib/metadata/eras";

function Crumb({ label }: { label: string }) {
  return (
    <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
      <Link href="/genres" className="rounded-sm outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
        Genres
      </Link>
      <ChevronRight className="size-3.5" aria-hidden />
      <span>{label}</span>
    </nav>
  );
}

/** Tracks without any genre. Not a genre itself. */
export function UncategorizedTracks() {
  const genres = useGenres();
  const canEdit = useCanEditMetadata();
  const count = genres.data?.uncategorized_count;
  return (
    <CatalogBrowse
      eyebrow="Not a genre"
      title="Uncategorized"
      breadcrumb={<Crumb label="Uncategorized" />}
      description={
        <p>
          {count === undefined ? "Tracks" : `${count.toLocaleString()} track${count === 1 ? "" : "s"}`} without any genre: their files have no genre tag
          (or only ignored ones) and nobody has added one.
          {canEdit && " Select tracks and choose Edit to give them genres; they leave this list once they have one."}
        </p>
      }
      trackFilter={{ uncategorized: true, sort: "title" }}
      context={{ type: "genre", id: "uncategorized" }}
      emptyTitle="Every track has a genre"
      emptyDescription="Nothing is uncategorized right now."
    />
  );
}

export function EraDetail({ id }: { id: string }) {
  const eras = useQuery({ queryKey: queryKeys.eras, queryFn: erasApi.list, staleTime: 60_000 });
  if (!isEraId(id)) return <ErrorState className="mt-8" error={new Error("Eras look like “1990s”, “before-1950” or “unknown”.")} title="That isn’t an era" />;
  if (eras.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-12 w-1/3" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (eras.isError) return <ErrorState className="mt-8" error={eras.error} title="Couldn’t load this era" onRetry={() => void eras.refetch()} />;
  const era = eras.data.items.find((e) => e.id === id);
  const title = era ? eraTitle(era) : id;
  return (
    <CatalogBrowse
      eyebrow="Era"
      title={title}
      breadcrumb={<Crumb label={title} />}
      description={era ? <p>{`${eraRange(era)} · ${eraCounts(era)}`}</p> : <p>No tracks in this era right now.</p>}
      trackFilter={{ era: id, sort: "title" }}
      albumFilter={{ era: id }}
      context={{ type: "era", id }}
      emptyTitle={`Nothing from ${title}`}
      emptyDescription="Tracks appear here when their release year falls in this era."
    />
  );
}
