"use client";

/**
 * Sonara Insights (Phase 43, 58.6): `/insights/tracks`, `/artists`, `/albums` and `/genres`: what is played most, in any order
 * the server has, with the change of place since the period before. The list, its order and its page are in the address
 * (`?by=`, `?order=`, `?page=`). A name opens the page about it, or the recordings behind it where it has none.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Library, ListMusic, ListPlus, Minus, MoreHorizontal, Plus, Scale } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { EmptyState } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import { rankChangeText } from "@/lib/insights/chart";
import { both } from "@/lib/insights/filters";
import type { InsightsQuery, ItemsRequest } from "@/lib/insights/types";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedApi, playedKeys, type RankingAsk } from "@/lib/insights/w2/api";
import { comparedHref, inLibrary, libraryHref, type One, oneHref, search } from "@/lib/insights/w2/links";
import { cellText, columnsFor, KIND_LABELS, KIND_NEEDS, leadText, placeText, RANKING_PAGES, type RankedRow, rankedRows, type RankingsPageKey, tooLittle, underText } from "@/lib/insights/w2/rankings";
import type { Ranking } from "@/lib/insights/w2/types";
import { shareText, spanName } from "@/lib/insights/w2/words";
import { cn } from "@/lib/utils";
import { ExportButton } from "../export-dialog";
import { ExplainButton } from "../methodology";
import { NoHistory } from "../parts";
import { PlaylistButton, PlaylistDialog, useCanMakePlaylists } from "../playlist-dialog";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView, type ViewDefaults } from "../use-view";
import { BehindNumbers, Lead, Notes, PageBody, Pager, PlayButton, useBehind } from "../w2/parts";
import { pageOf, useAddress } from "../w2/use-address";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { type Players, usePlayFromHere } from "../w2/use-play";

const ROWS = 50;
/** How a list moved is half of what it says, so it compares unless somebody turns that off. */
const DEFAULTS: ViewDefaults = { compare: "previous", forget: ["page"] };

/** Lists whose names have a page of their own in Insights. */
const PAGES: Record<string, One> = { tracks: "track", artists: "artist", featured_artists: "artist", albums: "album" };
/** The dimension of a list, for its address in the library. */
const DIMENSIONS: Record<string, string> = {
  tracks: "track",
  works: "work",
  versions: "version_type",
  artists: "artist",
  featured_artists: "featured_artist",
  albums: "album",
  playlists: "playlist",
  collections: "collection",
  genres: "genre",
  subgenres: "subgenre",
  languages: "language",
  moods: "mood",
};
/** Lists that can become a picture to share. */
const CARDS: Record<string, string> = { tracks: "top_tracks", artists: "top_artists" };
const ORDERS = ["plays", "listened_ms", "active_days", "completion_rate", "replay_rate", "recent_plays", "rating", "consistency", "skips"] as const;
const ORDER_LABELS: Record<(typeof ORDERS)[number], string> = {
  plays: "Plays",
  listened_ms: "Listening time",
  active_days: "Active days",
  completion_rate: "Completion rate",
  replay_rate: "Replay rate",
  recent_plays: "Plays lately",
  rating: "Rating",
  consistency: "Consistency",
  skips: "Skips",
};

export function RankingsPage({ page }: { page: RankingsPageKey }) {
  const { title, description, kinds } = RANKING_PAGES[page];
  const status = useInsightsStatus().data;
  const view = useInsightsView("listening", DEFAULTS);
  const address = useAddress();
  const kind = address.one("by", kinds);
  const order = address.one("order", ORDERS);
  const number = pageOf(address);
  const { period, compare } = view;
  const ask: RankingAsk = { kind, order, limit: ROWS, offset: (number - 1) * ROWS, metrics: columnsFor(order), period, compare, filter: view.ask?.filters ?? null };
  const query = useQuery({
    queryKey: playedKeys.ranking(ask),
    queryFn: ({ signal }) => playedApi.ranking(ask, signal),
    enabled: view.ask !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  const kindOptions = kinds.map((k) => ({ value: k, label: query.data?.kinds.find((o) => o.id === k)?.label ?? KIND_LABELS[k] }));
  const orderOptions = ORDERS.map((o) => ({ value: o, label: query.data?.orders.find((s) => s.id === o)?.label ?? ORDER_LABELS[o] }));
  const definition = query.data?.orders.find((o) => o.id === order)?.definition;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid={`insights-${page}`}>
      <PageIntro
        title={title}
        description={description}
        actions={
          <>
            <Elsewhere page={page} period={search(period)} />
            <SoundtrackMenu period={period} />
          </>
        }
      />
      <div className="grid gap-3">
        <InsightsToolbar view={view} labels={query.data?.answer.labels} />
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <SelectField aria-label="List" className="w-full sm:w-60" value={kind} onValueChange={(by) => address.set({ by: by === kinds[0] ? null : by, page: null })} options={kindOptions} />
          <SelectField aria-label="Order by" className="min-w-0 flex-1 sm:w-48 sm:flex-none" value={order} onValueChange={(next) => address.set({ order: next === "plays" ? null : next, page: null })} options={orderOptions} />
          <ExplainButton term={definition} label={orderOptions.find((o) => o.value === order)?.label ?? order} />
        </div>
      </div>
      <PageBody query={query} title="this list">
        {(ranking) => (
          <BehindNumbers period={period} filter={view.ask?.filters}>
            <RankingBody ranking={ranking} number={number} view={view} pageHref={(n) => address.href({ page: n === 1 ? null : String(n) })} />
          </BehindNumbers>
        )}
      </PageBody>
    </div>
  );
}

/** The pages beside each list that answer a question of their own. */
function Elsewhere({ page, period }: { page: RankingsPageKey; period: string }) {
  const at = { tracks: ["/insights/tracks/favorites", "Favorites you haven’t played lately"], artists: [`/insights/artists/compare${period}`, "Compare artists"], albums: ["/insights/albums/unfinished", "Albums you haven’t finished"], genres: null }[page];
  if (!at) return null;
  return (
    <Button asChild variant="outline" size="sm">
      <Link href={at[0]}>{at[1]}</Link>
    </Button>
  );
}

function RankingBody({ ranking, number, view, pageHref }: { ranking: Ranking; number: number; view: ReturnType<typeof useInsightsView>; pageHref: (page: number) => string }) {
  const { answer, kind, order } = ranking;
  const create = useInsightsStatus().data?.can_create ?? false;
  const players = usePlayFromHere();
  const top = useRef<HTMLParagraphElement>(null);
  const rows = rankedRows(ranking);
  const offset = (number - 1) * ROWS;
  const name = `${ranking.label}, ${spanName(answer.period)}`;
  const known = rows.some((r) => r.id !== null);
  if (rows.length === 0 && number === 1) return <NothingHere view={view} kind={kind} played={Number(answer.totals.plays?.value ?? 0) > 0} />;
  const ids = rows.flatMap((r) => (kind === "tracks" && r.id ? (inLibrary(r.id) ?? []) : []));
  const lead = leadText(ranking, rows, number === 1);
  const source = kind === "tracks" ? { query: { ...(answer.query as unknown as InsightsQuery), offset: 0 } } : { items: ranking.request };
  return (
    <section className="grid min-w-0 grid-cols-1 gap-4" aria-label={ranking.label}>
      {lead && <Lead testId="ranking-lead">{lead}</Lead>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p ref={top} tabIndex={-1} className="scroll-mt-24 rounded-sm text-sm text-muted-foreground outline-none" role="status" data-testid="ranking-place">
          {placeText(offset, rows.length, answer.total_rows)}
        </p>
        <div className="flex flex-wrap gap-2">
          {ids.length > 0 && (
            <Button variant="outline" size="sm" disabled={players.busy !== null} onClick={() => void players.tracks(ids)}>
              Play these
            </Button>
          )}
          {known && <PlaylistButton size="sm" source={source} name={name} count={kind === "tracks" ? answer.total_rows : null} />}
          <ExportButton size="sm" canCreate={create} ask={{ kind: "query", query: answer.query as unknown as InsightsQuery }} result={answer} chart={{ type: "bar", metric: order }} name={name} />
          {CARDS[kind] && create && insightsPageBuilt("shared") && (
            <Button asChild variant="outline" size="sm">
              <Link href={`/insights/shared${search(view.period, null, { make: CARDS[kind] })}`}>Make a card</Link>
            </Button>
          )}
        </div>
      </div>
      <RankedTable ranking={ranking} rows={rows} players={players} ids={ids} view={view} />
      <Pager page={number} size={ROWS} next={ranking.next_offset !== null} href={pageHref} focus={() => top.current?.focus()} />
      <Notes warnings={answer.warnings} coverage={answer.coverage.map((c) => ({ ...c, label: answer.columns.find((k) => k.key === c.key)?.label }))}>
        {[
          answer.columns.some((c) => c.kind === "dimension" && !c.additive) && rows.length > 1 && rows.some((r) => r.share !== null) && "A track can belong to several of these, so the parts can add up to more than 100%.",
          answer.columns.some((c) => c.kind === "dimension" && c.basis === "estimated") && "Estimated from the sound of the files.",
        ]
          .filter(Boolean)
          .join(" ")}
      </Notes>
    </section>
  );
}

/** Nothing in these days: something to do about it, not only a statement. */
function NothingHere({ view, kind, played }: { view: ReturnType<typeof useInsightsView>; kind: string; played: boolean }) {
  const filtered = view.filter !== null;
  const ever = "preset" in view.period && view.period.preset === "lifetime";
  if (played && KIND_NEEDS[kind]) return <EmptyState title="Nothing to list" description={KIND_NEEDS[kind]} />;
  return (
    <EmptyState
      title={filtered ? "Nothing you played fits the filter" : "Nothing played in these days"}
      description={filtered ? "Take parts of the filter out, or choose other days." : "Choose other days to see what you played then."}
      action={
        <div className="flex flex-wrap justify-center gap-2">
          {filtered && (
            <Button variant="outline" onClick={() => view.setFilter(null)}>
              Remove the filter
            </Button>
          )}
          {!ever && (
            <Button variant="outline" onClick={() => view.setPeriod({ preset: "lifetime" })}>
              Show all time
            </Button>
          )}
        </div>
      }
    />
  );
}

/** "Up 3", with its direction in the words and in the arrow. */
function Moved({ by }: { by: number | null }) {
  const Icon = by === null ? Plus : by === 0 ? Minus : by > 0 ? ArrowUp : ArrowDown;
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap">
      <Icon className="size-3 shrink-0" aria-hidden /> {rankChangeText(by)}
    </span>
  );
}

/** From which width of the table a column is there; below it stands under the name. */
const FROM = ["", "@max-lg:hidden", "@max-2xl:hidden", "@max-3xl:hidden"];
const UNDER = ["hidden", "@lg:hidden", "@2xl:hidden", "@3xl:hidden"];

function RankedTable({ ranking, rows, players, ids, view }: { ranking: Ranking; rows: readonly RankedRow[]; players: Players; ids: readonly string[]; view: ReturnType<typeof useInsightsView> }) {
  const { answer, kind, order } = ranking;
  const behind = useBehind();
  const [making, setMaking] = useState<RankedRow | null>(null);
  const measures = columnsFor(order);
  const labelOf = (metric: string) => answer.columns.find((c) => c.key === metric)?.label ?? metric;
  const pictures = rows.some((r) => r.image);
  const share = !tooLittle(answer) && rows.some((r) => r.share !== null);
  const one = PAGES[kind];
  const request = (row: RankedRow): ItemsRequest => ({ dataset: "listening", period: view.period, filters: both(view.ask?.filters, row.drill) });
  const open = (row: RankedRow) => behind.plays(row.label, row.drill, ranking.label);
  return (
    <div className="@container min-w-0">
      <table className="w-full text-left text-sm" data-testid="ranking">
        <caption className="sr-only">
          {ranking.label} by {labelOf(order)}, {spanName(answer.period)}
        </caption>
        <thead className="border-b text-xs text-muted-foreground">
          <tr>
            <th scope="col" className="w-px py-2 pr-2 pl-1 text-right font-medium">
              <span aria-hidden>#</span>
              <span className="sr-only">Place</span>
            </th>
            <th scope="col" className="px-1.5 py-2 font-medium">
              {answer.columns.find((c) => c.kind === "dimension")?.label ?? "Name"}
            </th>
            {measures.map((m, i) => (
              <th key={m} scope="col" aria-sort={m === order ? "descending" : undefined} className={cn("py-2 pl-4 text-right font-medium whitespace-nowrap", m === order && "text-foreground", FROM[i])}>
                {labelOf(m)}
              </th>
            ))}
            {share && (
              <th scope="col" className="py-2 pl-4 text-right font-medium whitespace-nowrap @max-xl:hidden">
                Of all you played
              </th>
            )}
            <th scope="col" className="w-px py-2 pl-2">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const href = one && row.id ? oneHref(one, row.id, view.period, view.compare) : null;
            const nameClass = "line-clamp-3 min-w-0 rounded-sm break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring";
            const playable = row.drill !== null && (kind !== "tracks" || (row.id !== null && inLibrary(row.id) !== null));
            return (
              <tr key={row.key} className="border-b last:border-b-0" data-testid="ranking-row">
                <td className="py-2 pr-2 pl-1 text-right align-middle text-muted-foreground tabular-nums">{row.rank ?? ""}</td>
                <th scope="row" className="w-full max-w-0 px-1.5 py-2 align-middle font-medium">
                  <div className="flex min-w-0 items-center gap-3">
                    {pictures && <Artwork src={row.image} size={64} sizes="36px" className="size-9 @max-3xs:hidden" rounded={one === "artist" ? "rounded-full" : "rounded-md"} />}
                    <div className="grid min-w-0 gap-0.5">
                      {href ? (
                        <Link href={href} dir="auto" title={row.label} className={cn(nameClass, "justify-self-start")}>
                          {row.label}
                        </Link>
                      ) : row.drill ? (
                        <button type="button" dir="auto" title={row.label} className={cn(nameClass, "cursor-pointer justify-self-start text-left")} onClick={() => open(row)}>
                          {row.label}
                        </button>
                      ) : (
                        <span dir="auto" className="break-words text-muted-foreground">
                          {row.label}
                        </span>
                      )}
                      <span className="flex min-w-0 flex-wrap items-center gap-x-2.5 text-xs font-normal text-muted-foreground">
                        {row.detail && (
                          <span dir="auto" className="line-clamp-2 min-w-0 break-words">
                            {row.detail}
                          </span>
                        )}
                        {row.moved !== undefined && <Moved by={row.moved} />}
                        {measures.map((m, i) => (
                          <span key={m} className={cn("whitespace-nowrap tabular-nums", UNDER[i])}>
                            {underText(answer, m, row.values[m])}
                          </span>
                        ))}
                        {share && row.share !== null && <span className="whitespace-nowrap tabular-nums @xl:hidden">{shareText(row.share)} of all</span>}
                      </span>
                    </div>
                  </div>
                </th>
                {measures.map((m, i) => (
                  <td key={m} className={cn("py-2 pl-4 text-right align-middle whitespace-nowrap tabular-nums", FROM[i], m !== order && "text-muted-foreground")}>
                    {cellText(answer, m, row.values[m])}
                    {m === order && row.before && <span className="block text-xs text-muted-foreground">{row.before}</span>}
                  </td>
                ))}
                {share && <td className="py-2 pl-4 text-right align-middle whitespace-nowrap text-muted-foreground tabular-nums @max-xl:hidden">{row.share === null ? "" : shareText(row.share)}</td>}
                <td className="py-2 pl-2 align-middle">
                  <div className="flex items-center justify-end @max-3xs:flex-col">
                    {playable && (
                      <PlayButton label={kind === "tracks" ? `Play ${row.label}` : `Play what you played of ${row.label}`} busy={players.busy === row.key} onPlay={() => void (kind === "tracks" && row.id ? players.tracks(ids, inLibrary(row.id)!) : players.behind(row.key, request(row)))} />
                    )}
                    <RowMenu row={row} kind={kind} onOpen={() => open(row)} onPlaylist={() => setMaking(row)} compareHref={one === "artist" && row.id ? comparedHref([row.id], view.period) : null} />
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {making && <PlaylistDialog source={{ items: request(making) }} name={making.label} onClose={() => setMaking(null)} />}
    </div>
  );
}

function RowMenu({ row, kind, onOpen, onPlaylist, compareHref }: { row: RankedRow; kind: string; onOpen: () => void; onPlaylist: () => void; compareHref: string | null }) {
  const make = useCanMakePlaylists().any;
  const library = libraryHref(DIMENSIONS[kind] ?? kind, row.id);
  if (!row.drill && !library) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" className="shrink-0 text-muted-foreground" aria-label={`More for ${row.label}`}>
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        {row.drill && kind !== "tracks" && (
          <DropdownMenuItem onSelect={onOpen}>
            <ListMusic aria-hidden /> What you played of it
          </DropdownMenuItem>
        )}
        {library && (
          <DropdownMenuItem asChild>
            <Link href={library}>
              <Library aria-hidden /> Open it in the library
            </Link>
          </DropdownMenuItem>
        )}
        {compareHref && (
          <DropdownMenuItem asChild>
            <Link href={compareHref}>
              <Scale aria-hidden /> Compare with other artists
            </Link>
          </DropdownMenuItem>
        )}
        {make && row.drill && kind !== "tracks" && (
          <DropdownMenuItem onSelect={onPlaylist}>
            <ListPlus aria-hidden /> Make a playlist of it
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

