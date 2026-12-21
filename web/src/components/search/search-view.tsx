"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Blend, ChartColumn, Clock, Disc3, FileText, Hash, ListMusic, Mic2, Music, Search, SearchX, Smile, Sparkles, Tags, Waves, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { AlbumCard, ArtistCard, CARD_GRID } from "@/components/library/cards";
import { TrackList } from "@/components/library/track-list";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { SearchExtras, SearchSuggestion } from "@/lib/api/types";
import { queryWithoutChip, smartPlaylistHref } from "@/lib/discovery/discovery";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { presetHref } from "@/lib/viz-app/nav";
import { ModuleSlot } from "@/components/modules/slots";
import { TopResult } from "./top-result";

const RESULT_SELECTOR = "[data-testid=track-row], [data-testid=album-card] a[href], [data-testid=artist-card] a[href], [data-search-result]";

const SUGGESTION_ICONS: Record<string, typeof Music> = { artist: Mic2, album: Disc3, track: Music, genre: Tags, mood: Smile };

function suggestionHref(s: SearchSuggestion): string | null {
  switch (s.type) {
    case "artist":
      return `/artists/${s.id}`;
    case "album":
      return `/albums/${s.id}`;
    case "genre":
      return `/genres/${s.id}`;
    case "mood":
      return `/moods/${s.id}`;
    default:
      return null;
  }
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="grid min-w-0 gap-3">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      {children}
    </section>
  );
}

function ChipLinks({ items, icon: Icon, hrefFor, label }: { items: { id: string; name: string }[]; icon: typeof Music; hrefFor: (id: string) => string; label: string }) {
  return (
    <ul className="flex flex-wrap gap-2" aria-label={label}>
      {items.map((item) => (
        <li key={item.id}>
          <Link
            href={hrefFor(item.id)}
            data-search-result
            className="inline-flex h-9 max-w-full items-center gap-2 rounded-full border bg-card px-3.5 text-sm outline-none hover:border-foreground/30 focus-visible:ring-2 focus-visible:ring-ring"
          >
            <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="truncate">{item.name}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Interpretation({ extras, query, onRemove }: { extras: SearchExtras; query: string; onRemove: (words: string) => void }) {
  const canCreate = useCanCreatePlaylists();
  const i = extras.interpretation;
  if (!i) return null;
  return (
    <section aria-label="Understood as" className="grid min-w-0 gap-3" data-testid="search-interpretation">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-sm text-muted-foreground">Understood as</span>
        <ul className="flex flex-wrap gap-1.5" aria-label="Search filters">
          {i.chips.map((chip, n) => (
            <li key={`${chip.words}-${n}`}>
              <span className="inline-flex h-7 items-center gap-1 rounded-full border border-brand/40 bg-brand/10 pl-3 pr-1 text-sm font-medium text-brand-text" data-testid="search-chip">
                {chip.label}
                <button
                  type="button"
                  onClick={() => onRemove(chip.words)}
                  className="grid size-5 place-items-center rounded-full outline-none hover:bg-brand/20 focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Remove “${chip.label}”`}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </span>
            </li>
          ))}
          {i.text.trim() && (
            <li className="inline-flex h-7 items-center rounded-full border px-3 text-sm text-muted-foreground">“{i.text.trim()}” in names</li>
          )}
        </ul>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm" data-testid="search-matched">
          <span className="font-semibold tabular-nums">{i.matched.toLocaleString()}</span> track{i.matched === 1 ? "" : "s"} match
        </p>
        {canCreate && i.chips.length > 0 && (
          <Button asChild variant="outline" size="sm">
            <Link href={smartPlaylistHref(query, i)}>
              <Sparkles aria-hidden /> Save as smart playlist
            </Link>
          </Button>
        )}
      </div>
      {i.tracks.length > 0 && <TrackList tracks={i.tracks} context={{ type: "search", id: null }} label="Matching tracks" showAlbum showArtwork numbering="index" />}
    </section>
  );
}

export function SearchView() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [text, setText] = useState(() => params.get("q") ?? "");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const q = useDebouncedValue(text.trim(), 250);
  const settled = useDebouncedValue(q, 1500);
  const inputRef = useRef<HTMLInputElement>(null);
  const resultsRef = useRef<HTMLDivElement>(null);
  const listId = useId();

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
  const extras = useQuery({
    queryKey: queryKeys.searchExtras(q),
    queryFn: ({ signal }) => searchApi.extras(q, 50, signal),
    enabled: q.length > 0,
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
  const suggest = useQuery({
    queryKey: queryKeys.searchSuggest(q),
    queryFn: ({ signal }) => searchApi.suggest(q, 8, signal),
    enabled: q.length > 0 && open,
    staleTime: 30_000,
  });
  const recent = useQuery({ queryKey: queryKeys.searchRecent, queryFn: searchApi.recent, enabled: !text.trim() });
  const remember = useMutation({
    mutationFn: (query: string) => searchApi.addRecent(query),
    onSuccess: (data) => queryClient.setQueryData(queryKeys.searchRecent, data),
  });
  const clearRecent = useMutation({
    mutationFn: searchApi.clearRecent,
    onSuccess: () => queryClient.setQueryData(queryKeys.searchRecent, { items: [] }),
  });

  // Remember a search once it has settled and found something.
  const settledHasResults = Boolean(results.data && results.data.query === settled && (results.data.tracks.length || results.data.albums.length || results.data.artists.length));
  const { mutate: rememberMutate } = remember;
  useEffect(() => {
    if (settled.length >= 2 && settledHasResults) rememberMutate(settled);
  }, [settled, settledHasResults, rememberMutate]);

  const suggestions = open && q && text.trim() ? (suggest.data?.items ?? []) : [];
  const showSuggestions = suggestions.length > 0;

  const choose = (s: SearchSuggestion) => {
    setOpen(false);
    setActive(-1);
    remember.mutate(s.label);
    const href = suggestionHref(s);
    if (href) router.push(href);
    else setText(s.label);
  };

  const focusables = () => Array.from(resultsRef.current?.querySelectorAll<HTMLElement>(RESULT_SELECTOR) ?? []);

  const onInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (showSuggestions && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      setActive((i) => (event.key === "ArrowDown" ? Math.min(suggestions.length - 1, i + 1) : Math.max(-1, i - 1)));
      return;
    }
    if (showSuggestions && event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(suggestions[active]);
      return;
    }
    if (event.key === "Enter" && q) {
      setOpen(false);
      remember.mutate(q);
      return;
    }
    if (event.key === "Escape" && showSuggestions) {
      event.preventDefault();
      setOpen(false);
      setActive(-1);
      return;
    }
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
  const ex = extras.data && extras.data.query === q ? extras.data : undefined;
  const dashboards = insightsPageBuilt("dashboards") ? (ex?.insights_dashboards ?? []) : [];
  const reports = insightsPageBuilt("reports") ? (ex?.insights_reports ?? []) : [];
  const presets = (ex?.visualizer_presets ?? []).map((p) => ({ id: p.ref, name: p.name }));
  const hasExtras = Boolean(ex && (ex.interpretation || ex.playlists.length || ex.genres.length || ex.moods.length || ex.tags.length || ex.blends?.length || dashboards.length || reports.length || presets.length));
  const empty = data && data.tracks.length === 0 && data.albums.length === 0 && data.artists.length === 0 && !hasExtras;
  const interpreted = Boolean(ex?.interpretation);

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <h1 className="sr-only">Search</h1>
      <ModuleSlot slot="search.top" />
      <div className="relative max-w-2xl" role="search">
        <Search className="pointer-events-none absolute left-3 top-1/2 z-10 size-5 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          ref={inputRef}
          type="search"
          role="combobox"
          aria-expanded={showSuggestions}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={showSuggestions && active >= 0 ? `${listId}-${active}` : undefined}
          aria-label="Search your library"
          aria-describedby="search-hint"
          placeholder="Songs, artists, or try “chill 90s under 4 minutes”"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setOpen(true);
            setActive(-1);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => window.setTimeout(() => setOpen(false), 150)}
          onKeyDown={onInputKeyDown}
          autoFocus
          className="h-12 rounded-full pl-11 text-base"
          spellCheck={false}
          autoComplete="off"
        />
        <p id="search-hint" className="sr-only">
          Suggestions appear as you type; use the arrow keys to pick one. Phrases like “2010s electronic” or “recently added” become filters.
        </p>
        {showSuggestions && (
          <ul id={listId} role="listbox" aria-label="Suggestions" className="absolute inset-x-0 top-full z-20 mt-1 grid max-h-80 overflow-y-auto rounded-2xl border bg-popover p-1 shadow-lg" data-testid="search-suggestions">
            {suggestions.map((s, i) => {
              const Icon = SUGGESTION_ICONS[s.type] ?? Search;
              return (
                <li
                  key={`${s.type}-${s.id}`}
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    choose(s);
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={cn("flex cursor-pointer items-center gap-2.5 rounded-xl px-3 py-2 text-sm", i === active && "bg-accent")}
                >
                  <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="min-w-0 flex-1 truncate">{s.label}</span>
                  <span className="shrink-0 text-xs capitalize text-muted-foreground">{s.type}</span>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <div ref={resultsRef} onKeyDown={onResultsKeyDown} aria-live="polite" aria-busy={results.isFetching || extras.isFetching} className="min-w-0">
        {!q ? (
          recent.data && recent.data.items.length > 0 ? (
            <section aria-label="Recent searches" className="grid max-w-2xl gap-2" data-testid="recent-searches">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold">Recent searches</h2>
                <Button variant="ghost" size="sm" onClick={() => clearRecent.mutate()} disabled={clearRecent.isPending}>
                  Clear
                </Button>
              </div>
              <ul className="grid gap-0.5">
                {recent.data.items.map((item) => (
                  <li key={item}>
                    <button
                      type="button"
                      data-search-result
                      onClick={() => setText(item)}
                      className="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left text-sm outline-none hover:bg-accent focus-visible:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <Clock className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="truncate">{item}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ) : (
            <EmptyState icon={Search} title="Search your library" description="Find tracks, albums and artists, or describe what you want: “2010s electronic”, “unplayed jazz”, “recently added”." />
          )
        ) : results.isPending ? (
          <div className="grid gap-2" aria-hidden>
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : results.isError ? (
          <ErrorState error={results.error} title="Search failed" onRetry={() => void results.refetch()} />
        ) : empty ? (
          <EmptyState icon={SearchX} title={`No results for “${data.query}”`} description="Check the spelling or try fewer words. Search covers titles, artists, album names, genres, moods and tags." />
        ) : (
          data && (
            <div className="grid min-w-0 gap-8">
              {ex && <Interpretation extras={ex} query={q} onRemove={(words) => setText(queryWithoutChip(text, { words }))} />}
              {!interpreted && <TopResult data={data} />}
              {data.tracks.length > 0 && (
                <Group title={interpreted ? "Tracks matching the words" : "Tracks"}>
                  <TrackList tracks={data.tracks} context={{ type: "search", id: null }} label="Tracks" showAlbum showArtwork numbering="index" />
                </Group>
              )}
              {data.albums.length > 0 && (
                <Group title="Albums">
                  <div className={CARD_GRID} role="list">
                    {data.albums.map((album) => (
                      <div role="listitem" key={album.id} className="min-w-0">
                        <AlbumCard album={album} />
                      </div>
                    ))}
                  </div>
                </Group>
              )}
              {data.artists.length > 0 && (
                <Group title="Artists">
                  <div className={CARD_GRID} role="list">
                    {data.artists.map((artist) => (
                      <div role="listitem" key={artist.id} className="min-w-0">
                        <ArtistCard artist={artist} />
                      </div>
                    ))}
                  </div>
                </Group>
              )}
              {ex && ex.playlists.length > 0 && (
                <Group title="Playlists">
                  <ChipLinks items={ex.playlists} icon={ListMusic} hrefFor={(id) => `/playlists/${id}`} label="Playlists" />
                </Group>
              )}
              {ex?.blends && ex.blends.length > 0 && (
                <Group title="Blends">
                  <ChipLinks items={ex.blends} icon={Blend} hrefFor={(id) => `/blends/${id}`} label="Blends" />
                </Group>
              )}
              {dashboards.length > 0 && (
                <Group title="Insights dashboards">
                  <ChipLinks items={dashboards} icon={ChartColumn} hrefFor={(id) => `/insights/dashboards/${id}`} label="Insights dashboards" />
                </Group>
              )}
              {reports.length > 0 && (
                <Group title="Insights reports">
                  <ChipLinks items={reports} icon={FileText} hrefFor={(id) => `/insights/reports/${id}`} label="Insights reports" />
                </Group>
              )}
              {presets.length > 0 && (
                <Group title="Visualizer presets">
                  <ChipLinks items={presets} icon={Waves} hrefFor={presetHref} label="Visualizer presets" />
                </Group>
              )}
              {ex && ex.genres.length > 0 && (
                <Group title="Genres">
                  <ChipLinks items={ex.genres} icon={Tags} hrefFor={(id) => `/genres/${id}`} label="Genres" />
                </Group>
              )}
              {ex && ex.moods.length > 0 && (
                <Group title="Moods and activities">
                  <ChipLinks items={ex.moods} icon={Smile} hrefFor={(id) => `/moods/${id}`} label="Moods and activities" />
                </Group>
              )}
              {ex && ex.tags.length > 0 && (
                <Group title="Tags">
                  <ChipLinks items={ex.tags} icon={Hash} hrefFor={(id) => `/tags/${id}`} label="Tags" />
                </Group>
              )}
            </div>
          )
        )}
      </div>
    </div>
  );
}
