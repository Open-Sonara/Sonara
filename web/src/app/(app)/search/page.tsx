"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Search, SearchX } from "lucide-react";
import { Suspense, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { AlbumCard, ArtistCard, CARD_GRID } from "@/components/library/cards";
import { TrackList } from "@/components/library/track-list";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const RESULT_SELECTOR = "[data-testid=track-row], [data-testid=album-card] a[href], [data-testid=artist-card] a[href]";

function SearchView() {
  const params = useSearchParams();
  const router = useRouter();
  const [text, setText] = useState(() => params.get("q") ?? "");
  const q = useDebouncedValue(text.trim(), 250);
  const inputRef = useRef<HTMLInputElement>(null);
  const resultsRef = useRef<HTMLDivElement>(null);

  // Keep ?q= shareable without adding history entries per keystroke.
  useEffect(() => {
    const url = q ? `/search?q=${encodeURIComponent(q)}` : "/search";
    router.replace(url, { scroll: false });
  }, [q, router]);

  const results = useQuery({
    queryKey: queryKeys.search(q),
    queryFn: ({ signal }) => searchApi.search(q, 12, signal),
    enabled: q.length > 0,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });

  const focusables = () => Array.from(resultsRef.current?.querySelectorAll<HTMLElement>(RESULT_SELECTOR) ?? []);

  const onInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      const first = focusables()[0];
      if (first) {
        event.preventDefault();
        first.focus();
      }
    }
  };

  const onResultsKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!["ArrowDown", "ArrowUp", "Escape"].includes(event.key)) return;
    if ((event.target as HTMLElement).closest("[role=menu]")) return;
    const items = focusables();
    const index = items.indexOf(document.activeElement as HTMLElement);
    if (event.key === "Escape") {
      event.preventDefault();
      inputRef.current?.focus();
      return;
    }
    if (index === -1) return;
    event.preventDefault();
    if (event.key === "ArrowDown") items[Math.min(items.length - 1, index + 1)]?.focus();
    else if (index === 0) inputRef.current?.focus();
    else items[index - 1]?.focus();
  };

  const data = results.data;
  const empty = data && data.tracks.length === 0 && data.albums.length === 0 && data.artists.length === 0;

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <h1 className="sr-only">Search</h1>
      <div className="relative max-w-2xl" role="search">
        <Search className="pointer-events-none absolute left-3 top-1/2 size-5 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          ref={inputRef}
          type="search"
          aria-label="Search your library"
          aria-describedby="search-hint"
          placeholder="Songs, albums or artists"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onInputKeyDown}
          autoFocus
          className="h-12 rounded-full pl-11 text-base"
          spellCheck={false}
          autoComplete="off"
        />
        <p id="search-hint" className="sr-only">
          Results update as you type. Press the down arrow to move into the results and Escape to return here.
        </p>
      </div>

      <div ref={resultsRef} onKeyDown={onResultsKeyDown} aria-live="polite" aria-busy={results.isFetching} className="min-w-0">
        {!q ? (
          <EmptyState icon={Search} title="Search your library" description="Find tracks, albums and artists. Typos and accents are handled for you." />
        ) : results.isPending ? (
          <div className="grid gap-2" aria-hidden>
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : results.isError ? (
          <ErrorState error={results.error} title="Search failed" onRetry={() => void results.refetch()} />
        ) : empty ? (
          <EmptyState icon={SearchX} title={`No results for “${data.query}”`} description="Check the spelling or try fewer words. Search covers titles, artists and album names." />
        ) : (
          data && (
            <div className="grid min-w-0 gap-8">
              {data.tracks.length > 0 && (
                <section aria-label="Tracks" className="grid min-w-0 gap-3">
                  <h2 className="text-lg font-semibold tracking-tight">Tracks</h2>
                  <TrackList tracks={data.tracks} context={{ type: "search", id: null }} label="Tracks" showAlbum showArtwork numbering="index" />
                </section>
              )}
              {data.albums.length > 0 && (
                <section aria-label="Albums" className="grid min-w-0 gap-3">
                  <h2 className="text-lg font-semibold tracking-tight">Albums</h2>
                  <div className={CARD_GRID} role="list">
                    {data.albums.map((album) => (
                      <div role="listitem" key={album.id} className="min-w-0">
                        <AlbumCard album={album} />
                      </div>
                    ))}
                  </div>
                </section>
              )}
              {data.artists.length > 0 && (
                <section aria-label="Artists" className="grid min-w-0 gap-3">
                  <h2 className="text-lg font-semibold tracking-tight">Artists</h2>
                  <div className={CARD_GRID} role="list">
                    {data.artists.map((artist) => (
                      <div role="listitem" key={artist.id} className="min-w-0">
                        <ArtistCard artist={artist} />
                      </div>
                    ))}
                  </div>
                </section>
              )}
            </div>
          )
        )}
      </div>
    </div>
  );
}

export default function SearchPage() {
  return (
    <Suspense fallback={null}>
      <SearchView />
    </Suspense>
  );
}
