"use client";

import { ChevronRight, Settings2 } from "lucide-react";
import Link from "next/link";
import { useMemo } from "react";
import { CatalogBrowse } from "@/components/library/catalog-browse";
import { useGenres } from "@/components/metadata/genre-picker";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { GenreCompositions } from "@/components/versions/version-pages";
import { buildGenreTree, flattenTree, genrePath } from "@/lib/metadata/genre-tree";

export function GenreDetail({ id }: { id: string }) {
  const genres = useGenres();
  const canEdit = useCanEditMetadata();
  const node = useMemo(() => flattenTree(buildGenreTree(genres.data?.items ?? [])).find((g) => g.id === id), [genres.data, id]);

  if (genres.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-12 w-1/2" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (genres.isError) return <ErrorState className="mt-8" error={genres.error} title="Couldn’t load this genre" onRetry={() => void genres.refetch()} />;
  if (!node) return <ErrorState className="mt-8" error={new Error("It may have been merged into another genre or deleted.")} title="This genre doesn’t exist" />;

  const path = genrePath(genres.data.items, id).slice(0, -1);
  return (
    <CatalogBrowse
      eyebrow="Genre"
      title={node.name}
      breadcrumb={
        <nav aria-label="Genre path" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
          <Link href="/genres" className="rounded-sm outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            Genres
          </Link>
          {path.map((g) => (
            <span key={g.id} className="flex items-center gap-1">
              <ChevronRight className="size-3.5" aria-hidden />
              <Link href={`/genres/${g.id}`} className="rounded-sm outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                {g.name}
              </Link>
            </span>
          ))}
        </nav>
      }
      description={
        <>
          {node.description && <p className="pb-1">{node.description}</p>}
          <p>
            {node.track_count.toLocaleString()} track{node.track_count === 1 ? "" : "s"} tagged {node.name}
            {node.children.length > 0 ? "; the list below includes its sub-genres." : "."}
          </p>
        </>
      }
      extra={
        <div className="grid min-w-0 gap-3">
          {(node.children.length > 0 || canEdit) && (
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              {node.children.map((child) => (
                <Link
                  key={child.id}
                  href={`/genres/${child.id}`}
                  className="inline-flex h-7 items-center gap-1.5 rounded-full border bg-background/50 px-3 text-sm outline-none hover:border-foreground/30 focus-visible:ring-2 focus-visible:ring-ring"
                >
                  {child.name}
                  {child.subtreeCount > 0 && <span className="font-mono text-xs text-muted-foreground">{child.subtreeCount}</span>}
                </Link>
              ))}
              {canEdit && (
                <Button asChild variant="ghost" size="sm">
                  <Link href={`/settings/genres?genre=${node.id}`}>
                    <Settings2 aria-hidden /> Manage
                  </Link>
                </Button>
              )}
            </div>
          )}
          <GenreCompositions genreId={id} genreName={node.name} />
        </div>
      }
      trackFilter={{ genre_id: id, sort: "title" }}
      albumFilter={{ genre_id: id }}
      context={{ type: "genre", id }}
      emptyTitle={`No tracks in ${node.name} yet`}
      emptyDescription="Tracks appear here when their tags or your edits give them this genre or one of its sub-genres."
    />
  );
}
