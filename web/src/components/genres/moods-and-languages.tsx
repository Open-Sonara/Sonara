"use client";

import { useQuery } from "@tanstack/react-query";
import { Languages, Smile, Sparkles } from "lucide-react";
import Link from "next/link";
import { useMoods } from "@/components/metadata/mood-picker";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { languagesApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { Mood } from "@/lib/api/types";
import { languageHasFilter, languageLabel } from "@/lib/metadata/languages";
import { cn } from "@/lib/utils";

const tile =
  "relative grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4 outline-none transition-colors duration-150 hover:border-foreground/25 focus-within:ring-2 focus-within:ring-ring";
const GRID = "grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5";
const count = (n: number) => `${n.toLocaleString()} track${n === 1 ? "" : "s"}`;

export function useLanguages() {
  return useQuery({ queryKey: queryKeys.languages, queryFn: languagesApi.list, staleTime: 60_000 });
}

function TileSkeleton() {
  return (
    <div className={GRID} aria-hidden>
      {Array.from({ length: 5 }, (_, i) => (
        <Skeleton key={i} className="h-20 rounded-2xl" />
      ))}
    </div>
  );
}

function MoodTiles({ items, label }: { items: Mood[]; label: string }) {
  return (
    <ul className={GRID} aria-label={label}>
      {items.map((mood) => (
        <li key={mood.id} className={cn(tile, mood.track_count === 0 && "opacity-70")} data-testid="mood-tile">
          <Link href={`/moods/${mood.id}`} className="rounded-sm text-base font-semibold tracking-tight outline-none after:absolute after:inset-0 hover:underline">
            {mood.name}
          </Link>
          <p className="text-xs text-muted-foreground">{count(mood.track_count)}</p>
          {mood.description && <p className="line-clamp-2 text-xs text-muted-foreground">{mood.description}</p>}
        </li>
      ))}
    </ul>
  );
}

/** Moods and activities sections for the browse overview. */
export function MoodSections() {
  const moods = useMoods();
  return (
    <>
      <section aria-labelledby="moods-title" className="grid min-w-0 gap-4">
        <div className="grid gap-1">
          <h2 id="moods-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
            <Smile className="size-4 text-muted-foreground" aria-hidden /> Moods
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">
            From your files’ mood tags, MusicBrainz and Last.fm tags and, when enabled, audio analysis. Moods are subjective, so each one keeps where it came from and how sure Sonara is.
          </p>
        </div>
        {moods.isPending ? <TileSkeleton /> : moods.isError ? <ErrorState error={moods.error} title="Couldn’t load moods" onRetry={() => void moods.refetch()} /> : <MoodTiles items={moods.data.moods} label="Moods" />}
      </section>
      <section aria-labelledby="activities-title" className="grid min-w-0 gap-4">
        <div className="grid gap-1">
          <h2 id="activities-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
            <Sparkles className="size-4 text-muted-foreground" aria-hidden /> Activities
          </h2>
          <p className="text-sm text-muted-foreground">Music for what you’re doing, from tags, genres and audio features.</p>
        </div>
        {moods.isPending ? (
          <TileSkeleton />
        ) : moods.isError ? null : (
          <MoodTiles items={moods.data.activities} label="Activities" />
        )}
      </section>
    </>
  );
}

export function LanguageSection() {
  const languages = useLanguages();
  return (
    <section aria-labelledby="languages-title" className="grid min-w-0 gap-4">
      <div className="grid gap-1">
        <h2 id="languages-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <Languages className="size-4 text-muted-foreground" aria-hidden /> Languages
        </h2>
        <p className="text-sm text-muted-foreground text-pretty">
          From your files’ language tags, MusicBrainz and the title’s writing system. An artist’s nationality is never used.
        </p>
      </div>
      {languages.isPending ? (
        <TileSkeleton />
      ) : languages.isError ? (
        <ErrorState error={languages.error} title="Couldn’t load languages" onRetry={() => void languages.refetch()} />
      ) : languages.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Languages appear once the library has tracks.</p>
      ) : (
        <ul className={GRID} aria-label="Languages">
          {languages.data.items.map((lang) => (
            <li key={lang.code} className={cn(tile, !languageHasFilter(lang.code) && "border-dashed hover:border-border")} data-testid="language-tile">
              {languageHasFilter(lang.code) ? (
                <Link href={`/languages/${encodeURIComponent(lang.code)}`} className="rounded-sm text-base font-semibold tracking-tight outline-none after:absolute after:inset-0 hover:underline">
                  {languageLabel(lang.code)}
                </Link>
              ) : (
                <span className="text-base font-semibold tracking-tight">{languageLabel(lang.code)}</span>
              )}
              <p className="text-xs text-muted-foreground">
                {count(lang.track_count)}
                {lang.code === "und" ? " without a known language" : ""}
              </p>
              <p className="font-mono text-[0.65rem] text-muted-foreground">{lang.code}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
