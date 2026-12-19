"use client";

/**
 * Sonara Insights (Phase 43, 58.13): `/insights/tracks/favorites`: tracks somebody likes, or rated 4 or 5, without a play for
 * a while: to play them again, or to make a playlist of them. How long "a while" is can be chosen.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { HeartOff, ListMusic, Play } from "lucide-react";
import { useRef } from "react";
import { dropdownKit } from "@/components/library/menu-kit";
import { AddToPlaylistItems } from "@/components/library/track-menu";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { EmptyState } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import { oneHref } from "@/lib/insights/w2/links";
import type { UnplayedFavorite, UnplayedFavorites as Favorites } from "@/lib/insights/w2/types";
import { agoText, plural } from "@/lib/insights/w2/words";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { ExplainButton } from "../methodology";
import { Note } from "../parts";
import { BackLink, Ends, Lead, MusicList, Notes, PageBody, Pager } from "../w2/parts";
import { pageOf, useAddress } from "../w2/use-address";
import { usePlayFromHere } from "../w2/use-play";

const ROWS = 50;
const DAYS = [30, 90, 183, 365, 730, 1825] as const;
const DAY_LABELS: Record<number, string> = { 30: "30 days", 90: "90 days", 183: "6 months", 365: "12 months", 730: "2 years", 1825: "5 years" };
const ORDERS = ["most_plays", "longest_ago"] as const;

const dayLabel = (days: number) => DAY_LABELS[days] ?? `${formatCount(days)} days`;

export function UnplayedFavorites() {
  const address = useAddress();
  const page = pageOf(address);
  const order = address.one("order", ORDERS);
  const written = Number(address.get("days"));
  const days = Number.isInteger(written) && written >= 1 && written <= 3650 ? written : undefined;
  const ask = { days, order, limit: ROWS, offset: (page - 1) * ROWS };
  const query = useQuery({ queryKey: playedKeys.unplayed(ask), queryFn: () => playedApi.unplayed(ask), staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  const shown = query.data?.days ?? days;
  const options = [...new Set([...(shown ? [shown] : []), ...DAYS])].sort((a, b) => a - b);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-unplayed-favorites">
      <div className="grid gap-4">
        <BackLink href="/insights/tracks">Tracks</BackLink>
        <PageIntro title="Favorites you haven’t played lately" description="Tracks you like, or rated 4 or 5. It says nothing about whether you still like them." />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2 text-sm">
          <span>Not played for</span>
          <SelectField aria-label="Not played for" className="w-36" value={shown ? String(shown) : ""} onValueChange={(next) => address.set({ days: next, page: null })} options={options.map((d) => ({ value: String(d), label: dayLabel(d) }))} placeholder="…" />
        </label>
        <SelectField
          aria-label="Order by"
          className="w-40"
          value={order}
          onValueChange={(next) => address.set({ order: next === ORDERS[0] ? null : next, page: null })}
          options={ORDERS.map((o) => ({ value: o, label: query.data?.orders.find((s) => s.id === o)?.label ?? (o === "most_plays" ? "Most plays" : "Longest ago") }))}
        />
        <ExplainButton term="unplayed_favorites" label="Favorites you haven’t played lately" />
      </div>
      <PageBody query={query} title="your favorites">
        {(data) => <Body data={data} page={page} href={(n) => address.href({ page: n === 1 ? null : String(n) })} />}
      </PageBody>
    </div>
  );
}

const whyFavorite = (f: UnplayedFavorite) => [f.liked && "Liked", f.rating !== null && `Rated ${f.rating} of 5`].filter(Boolean).join(", ");

function Body({ data, page, href }: { data: Favorites; page: number; href: (page: number) => string }) {
  const players = usePlayFromHere();
  const canPlaylist = useCanCreatePlaylists();
  const top = useRef<HTMLParagraphElement>(null);
  const offset = (page - 1) * ROWS;
  if (data.favorites === 0) return <EmptyState icon={HeartOff} title="No favorites yet" description="Like a track, or rate it 4 or 5, and it counts here." />;
  if (data.total === 0)
    return (
      <>
        {data.uncertain && <Note>{data.uncertain.message}</Note>}
        <EmptyState title={`You played all ${formatCount(data.favorites)} of your favorites`} description={`Each of them was played in the last ${dayLabel(data.days)}.`} />
      </>
    );
  return (
    <>
      <Lead testId="favorites-lead">
        {formatCount(data.total)} of your {plural(data.favorites, "favorite")} {data.total === 1 ? "hasn’t" : "haven’t"} been played for {dayLabel(data.days)} or longer
        {data.never_played > 0 ? `, ${formatCount(data.never_played)} of them never as far as Sonara knows.` : "."}
      </Lead>
      {data.uncertain && <Note testId="favorites-uncertain">{data.uncertain.message}</Note>}
      <div className="grid gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p ref={top} tabIndex={-1} className="scroll-mt-24 text-sm text-muted-foreground outline-none" role="status">
            {data.items.length === 0 ? "Nothing more." : `${formatCount(offset + 1)} to ${formatCount(offset + data.items.length)} of ${formatCount(data.total)}`}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.tracks(data.track_ids)}>
              <Play aria-hidden /> Play them
            </Button>
            {canPlaylist && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="sm" variant="outline">
                    <ListMusic aria-hidden /> Add to playlist
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="max-h-80 w-60 overflow-y-auto">
                  <AddToPlaylistItems kit={dropdownKit} payload={{ track_ids: data.track_ids }} label={plural(data.track_ids.length, "track")} />
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </div>
        <MusicList
          label="Favorites not played lately"
          testId="unplayed-favorites"
          busy={players.busy}
          rows={data.items.map((f) => ({
            key: f.key,
            title: f.title,
            detail: (
              <>
                {f.artist && (
                  <>
                    <bdi>{f.artist}</bdi>
                    {" · "}
                  </>
                )}
                {whyFavorite(f)}
              </>
            ),
            image: f.image,
            href: oneHref("track", f.track_id ?? f.key),
            value: (
              <Ends>
                <span>{f.last_day ? `Last played ${f.days_ago === null ? formatDay(f.last_day) : agoText(f.days_ago)}` : "No known play"}</span>
                {f.plays > 0 && <span>{plural(f.plays, "play")} in all</span>}
              </Ends>
            ),
            onPlay: f.track_id ? () => void players.tracks(data.items.flatMap((i) => i.track_id ?? []), f.track_id!) : undefined,
          }))}
        />
        <Pager page={page} size={ROWS} next={data.next_offset !== null} href={href} focus={() => top.current?.focus()} />
      </div>
      <Notes warnings={data.warnings} />
    </>
  );
}
