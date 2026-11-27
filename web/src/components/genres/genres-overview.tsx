"use client";

import { useQuery } from "@tanstack/react-query";
import { CalendarRange, CircleDashed, Settings2, Tags } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { useGenres } from "@/components/metadata/genre-picker";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { erasApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { eraCounts, eraRange, eraTitle, sortEras } from "@/lib/metadata/eras";
import { buildGenreTree, needsReview, withTracks, type GenreNode } from "@/lib/metadata/genre-tree";
import { cn } from "@/lib/utils";
import { LanguageSection, MoodSections } from "./moods-and-languages";
import { TagSection } from "./tags-browse";

const TILE_GRID = "grid min-w-0 grid-cols-1 items-start gap-3 sm:grid-cols-2 xl:grid-cols-3";
const tileClass =
  "group grid min-w-0 content-start gap-2 rounded-2xl border bg-card p-4 outline-none transition-colors duration-150 hover:border-foreground/25 focus-within:ring-2 focus-within:ring-ring";

const tracks = (n: number) => `${n.toLocaleString()} track${n === 1 ? "" : "s"}`;

function GenreTile({ node, showReview }: { node: GenreNode; showReview: boolean }) {
  const subCount = node.subtreeCount - node.track_count;
  return (
    <li className={tileClass} data-testid="genre-tile">
      <div className="flex min-w-0 items-start justify-between gap-2">
        <Link href={`/genres/${node.id}`} className="min-w-0 rounded-sm text-base font-semibold tracking-tight outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          <span className="break-words">{node.name}</span>
        </Link>
        {showReview && needsReview(node) && (
          <span className="shrink-0 rounded-full border border-warning/40 bg-warning/10 px-1.5 py-px text-[0.65rem] font-medium text-warning">New from tags</span>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        {tracks(node.track_count)}
        {subCount > 0 && ` · ${subCount.toLocaleString()} more in sub-genres`}
      </p>
      {node.children.length > 0 && (
        <ul className="flex flex-wrap gap-1" aria-label={`Sub-genres of ${node.name}`}>
          {node.children.map((child) => (
            <li key={child.id} className="min-w-0">
              <Link
                href={`/genres/${child.id}`}
                className="inline-flex h-6 max-w-full items-center gap-1 truncate rounded-full border bg-background/50 px-2 text-xs text-muted-foreground outline-none hover:border-foreground/30 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="truncate">{child.name}</span>
                {child.subtreeCount > 0 && <span className="font-mono text-[0.65rem] tabular-nums opacity-70">{child.subtreeCount}</span>}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function ErasSection() {
  const eras = useQuery({ queryKey: queryKeys.eras, queryFn: erasApi.list, staleTime: 60_000 });
  return (
    <section aria-labelledby="eras-title" className="grid min-w-0 gap-4">
      <div className="grid gap-1">
        <h2 id="eras-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <CalendarRange className="size-4 text-muted-foreground" aria-hidden /> Eras
        </h2>
        <p className="text-sm text-muted-foreground">By decade of first release: the album’s original year, else the track’s year.</p>
      </div>
      {eras.isPending ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4" aria-hidden>
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-24 rounded-2xl" />
          ))}
        </div>
      ) : eras.isError ? (
        <ErrorState error={eras.error} title="Couldn’t load eras" onRetry={() => void eras.refetch()} />
      ) : eras.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Eras appear once the library has tracks.</p>
      ) : (
        <ul className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5" aria-label="Eras">
          {sortEras(eras.data.items).map((era) => (
            <li key={era.id} className={cn(tileClass, "relative")} data-testid="era-tile">
              <Link href={`/eras/${era.id}`} className="rounded-sm text-xl font-semibold tracking-tight outline-none after:absolute after:inset-0 hover:underline">
                {eraTitle(era)}
              </Link>
              <p className="text-xs text-muted-foreground">{eraRange(era)}</p>
              <p className="text-xs text-muted-foreground">{eraCounts(era)}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function GenresOverview() {
  const genres = useGenres();
  const canEdit = useCanEditMetadata();
  const [showEmpty, setShowEmpty] = useState(false);
  const tree = useMemo(() => buildGenreTree(genres.data?.items ?? []), [genres.data]);
  const shown = showEmpty ? tree : withTracks(tree);
  const review = (genres.data?.items ?? []).filter(needsReview).length;

  return (
    <div className="grid min-w-0 gap-10 pt-4">
      <div className="grid gap-2">
        <PageHeader
          title="Genres"
          description="Browse by genre, mood, activity, era, language and tag. Genres come from your files’ tags (spellings like “Hip-Hop” and “hip hop” are merged), MusicBrainz and your own edits; a track can have several."
          className="pb-0"
          actions={
            canEdit ? (
              <Button asChild variant="outline" size="sm">
                <Link href="/settings/genres">
                  <Settings2 aria-hidden /> Manage genres
                </Link>
              </Button>
            ) : undefined
          }
        />
        {canEdit && review > 0 && (
          <p className="text-sm">
            <Link href="/settings/genres?filter=review" className="font-medium text-warning underline-offset-4 hover:underline">
              {review} new genre{review === 1 ? "" : "s"} from your tags need review
            </Link>
          </p>
        )}
      </div>

      <section aria-labelledby="genres-title" className="grid min-w-0 gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="genres-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
            <Tags className="size-4 text-muted-foreground" aria-hidden /> Genres
          </h2>
          <div className="flex items-center gap-2">
            <Switch id="show-empty-genres" checked={showEmpty} onCheckedChange={setShowEmpty} />
            <Label htmlFor="show-empty-genres" className="text-sm font-normal text-muted-foreground">
              Show genres without tracks
            </Label>
          </div>
        </div>
        {genres.isPending ? (
          <div className={TILE_GRID} aria-hidden>
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-28 rounded-2xl" />
            ))}
          </div>
        ) : genres.isError ? (
          <ErrorState error={genres.error} title="Couldn’t load genres" onRetry={() => void genres.refetch()} />
        ) : (
          <ul className={TILE_GRID} aria-label="Genres">
            <li className={cn(tileClass, "relative border-dashed")} data-testid="uncategorized-tile">
              <Link href="/genres/uncategorized" className="flex items-center gap-2 rounded-sm text-base font-semibold tracking-tight outline-none after:absolute after:inset-0 hover:underline">
                <CircleDashed className="size-4 text-muted-foreground" aria-hidden /> Uncategorized
              </Link>
              <p className="text-xs text-muted-foreground">{tracks(genres.data.uncategorized_count)} without any genre</p>
            </li>
            {shown.map((node) => (
              <GenreTile key={node.id} node={node} showReview={canEdit} />
            ))}
            {shown.length === 0 && (
              <li className="sm:col-span-2 xl:col-span-3">
                <EmptyState
                  icon={Tags}
                  title="No genres in your library yet"
                  description={
                    canEdit
                      ? "None of your files have genre tags. Add genres to tracks with Edit details, or in bulk from any track list."
                      : "None of your files have genre tags yet."
                  }
                />
              </li>
            )}
          </ul>
        )}
      </section>

      <MoodSections />
      <ErasSection />
      <LanguageSection />
      <TagSection />
    </div>
  );
}
