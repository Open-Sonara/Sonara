"use client";

/**
 * Sonara Insights (Phase 43), W1: the overview's lists: most played tracks, artists, albums and genres, artists played for
 * the first time, what was skipped most, and songs that were played in several recordings.
 */
import { Play, Shuffle } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type ReactNode, useState } from "react";
import { TrackRow } from "@/components/library/track-list";
import { Artwork } from "@/components/player/artwork";
import { useStatPlayers } from "@/components/stats/stat-parts";
import { Button } from "@/components/ui/button";
import { ListSkeleton } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import type { ApiTrack } from "@/lib/api/types";
import { rankChangeText } from "@/lib/insights/chart";
import { canOpenPage, type InsightsPageKey } from "@/lib/insights/nav";
import { keepPeriod } from "@/lib/insights/period";
import type { ResultRow } from "@/lib/insights/types";
import { listeningApi, listeningKeys, type PageAsk } from "@/lib/insights/w1/api";
import type { RankingAnswer } from "@/lib/insights/w1/types";
import { type PageAnswer, usePage, useRanking } from "@/lib/insights/w1/use-page";
import { plays } from "@/lib/insights/w1/words";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { playTracks } from "@/lib/library/play";
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { Answered, LINK, placeOf, Section, TEXT_LINK } from "../listening/common";

const FIRST = 10;
const STEPS = [FIRST, 20, 50];

const number = (row: ResultRow, key: string): number | null => {
  const value = row.values[key]?.value;
  return typeof value === "number" ? value : null;
};

/** "31 plays, 2 h 5 min", and how its place changed when that is known. */
function rowText(row: ResultRow, compared: boolean): string {
  const time = number(row, "listened_ms");
  const parts = [`${plays(number(row, "plays") ?? 0)}${time ? `, ${formatListening(time)}` : ""}`];
  if (compared && row.rank_change !== null) parts.push(row.rank_change === 0 ? "same place" : `${rankChangeText(row.rank_change).toLowerCase()} ${Math.abs(row.rank_change) === 1 ? "place" : "places"}`);
  else if (compared && row.values.plays?.new) parts.push("not played before");
  return parts.join(" · ");
}

/** To the page with all of them, with the period; nothing until that page is there. */
function AllLink({ page, label }: { page: InsightsPageKey; label: string }) {
  const search = keepPeriod(useSearchParams());
  if (!canOpenPage(useCurrentUser(), page)) return null;
  return (
    <Link href={`/insights/${page}${search}`} className={`text-sm ${TEXT_LINK}`}>
      {label}
    </Link>
  );
}

function None({ children }: { children: ReactNode }) {
  return <p className="rounded-2xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">{children}</p>;
}

function More({ shown, answer, onMore }: { shown: number; answer: PageAnswer<RankingAnswer>; onMore: (limit: number) => void }) {
  const next = STEPS[STEPS.indexOf(shown) + 1];
  if (!next || !answer.data || answer.data.answer.rows.length < shown || answer.data.next_offset === null) return null;
  return (
    <Button variant="ghost" size="sm" className="justify-self-start" disabled={answer.refreshing} onClick={() => onMore(next)}>
      Show more
    </Button>
  );
}

/** A name with its numbers, artwork and a play button. */
function NameRow({ row, dimension, rank, round, compared, onPlay }: { row: ResultRow; dimension: string; rank: number; round?: boolean; compared: boolean; onPlay: (id: string) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const name = row.keys[dimension];
  const href = placeOf(dimension, name.id);
  return (
    <li className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
      <span className="w-5 shrink-0 text-right font-mono text-xs text-muted-foreground tabular-nums">{rank}</span>
      <Artwork src={name.image} size={64} className="size-10 shrink-0" rounded={round ? "rounded-full" : "rounded-md"} sizes="40px" />
      <div className="grid min-w-0 flex-1">
        {href ? (
          <Link href={href} className={`truncate text-left text-sm font-medium ${LINK}`} dir="auto" title={name.label}>
            {name.label}
          </Link>
        ) : (
          <span className="truncate text-left text-sm font-medium" dir="auto" title={name.label}>
            {name.label}
          </span>
        )}
        {name.detail && (
          <span className="truncate text-left text-xs text-muted-foreground" dir="auto" title={name.detail}>
            {name.detail}
          </span>
        )}
        <span className="text-xs text-muted-foreground tabular-nums">{rowText(row, compared)}</span>
      </div>
      {name.id && (
        <Button
          variant="ghost"
          size="icon-sm"
          className="shrink-0 rounded-full"
          aria-label={`Play ${name.label}`}
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            try {
              await onPlay(name.id!);
            } finally {
              setBusy(false);
            }
          }}
        >
          <Play fill="currentColor" aria-hidden />
        </Button>
      )}
    </li>
  );
}

function NameList({ kind, dimension, title, ask, page, round, testId }: { kind: string; dimension: "artist" | "album"; title: string; ask: PageAsk; page: InsightsPageKey; round?: boolean; testId: string }) {
  const [limit, setLimit] = useState(FIRST);
  const answer = useRanking(kind, ask, "plays", limit);
  const players = useStatPlayers();
  return (
    <Section title={title} testId={testId} actions={<AllLink page={page} label={`All ${kind}`} />}>
      <Answered answer={answer} title={title.toLowerCase()} rows={6}>
        {(data) =>
          data.answer.rows.length === 0 ? (
            <None>No {kind} in this period.</None>
          ) : (
            <>
              <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label={title}>
                {data.answer.rows.map((row, i) => (
                  <NameRow key={row.keys[dimension].id ?? i} row={row} dimension={dimension} rank={row.rank ?? i + 1} round={round} compared={data.comparison !== null} onPlay={async (id) => players[dimension](id)} />
                ))}
              </ol>
              <More shown={limit} answer={answer} onMore={setLimit} />
            </>
          )
        }
      </Answered>
    </Section>
  );
}

export const TopArtists = ({ ask }: { ask: PageAsk }) => <NameList kind="artists" dimension="artist" title="Most played artists" ask={ask} page="artists" round testId="top-artists" />;
export const TopAlbums = ({ ask }: { ask: PageAsk }) => <NameList kind="albums" dimension="album" title="Most played albums" ask={ask} page="albums" testId="top-albums" />;

/** The library's own data of these recordings, to play them and for their menus. */
function useTracksOf(rows: readonly ResultRow[] | undefined) {
  const ids = (rows ?? []).flatMap((r) => (r.keys.track.id && !/^[xs]:/.test(r.keys.track.id) ? [r.keys.track.id.replace(/^t:/, "")] : []));
  const found = usePage(listeningKeys.part("tracks", ids), ids.length > 0 ? () => tracksApi.byIds(ids) : null);
  return { found, by: new Map((found.data?.items ?? []).map((t) => [t.id, t])), waiting: ids.length > 0 && found.data === undefined && !found.error };
}

/** A list of tracks to play, with the same row as everywhere else; recordings that aren't in the library have their name only. */
function Tracks({ rows, label, text }: { rows: readonly ResultRow[]; label: string; text: (row: ResultRow) => string }) {
  const { by, waiting } = useTracksOf(rows);
  if (waiting) return <ListSkeleton rows={Math.min(rows.length, 6)} />;
  const listed = rows.map((row) => ({ row, track: by.get((row.keys.track.id ?? "").replace(/^t:/, "")) ?? null }));
  const playable = listed.flatMap((l) => (l.track ? [l.track] : []));
  const play = (track: ApiTrack) => playTracks(playable, playable.indexOf(track), { context: null, source: { kind: "insights" } });
  return (
    <div role="list" aria-label={label} className="grid min-w-0 gap-0.5 rounded-2xl sm:border sm:bg-card sm:p-2">
      {listed.map(({ row, track }, i) => {
        const rank = row.rank ?? i + 1;
        const name = row.keys.track;
        if (track) return <TrackRow key={track.id} track={track} number={rank} showArtwork onPlay={() => play(track)} note={text(row)} className="max-sm:gap-2 max-sm:px-0" />;
        return (
          <div key={name.id ?? i} role="listitem" className="flex min-w-0 items-center gap-3 rounded-lg py-1.5 pr-2 pl-2 max-sm:gap-2 sm:pl-5">
            <span className="w-8 shrink-0 text-center font-mono text-xs text-muted-foreground tabular-nums">{rank}</span>
            <Artwork src={null} size={64} className="size-10 shrink-0" sizes="40px" />
            <div className="grid min-w-0 flex-1">
              <span className="truncate text-left text-sm font-medium" dir="auto" title={name.label}>
                {name.label}
              </span>
              <span className="truncate text-left text-xs text-muted-foreground" dir="auto">
                {[name.detail, "Not in your library"].filter(Boolean).join(" · ")}
              </span>
              <span className="text-xs text-muted-foreground tabular-nums">{text(row)}</span>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function TopTracks({ ask }: { ask: PageAsk }) {
  const [limit, setLimit] = useState(FIRST);
  const answer = useRanking("tracks", ask, "plays", limit);
  return (
    <Section title="Most played tracks" testId="top-tracks" actions={<AllLink page="tracks" label="All tracks" />}>
      <Answered answer={answer} title="most played tracks" rows={8}>
        {(data) =>
          data.answer.rows.length === 0 ? (
            <None>No plays in this period.</None>
          ) : (
            <>
              <Tracks rows={data.answer.rows} label="Most played tracks" text={(row) => rowText(row, data.comparison !== null)} />
              <More shown={limit} answer={answer} onMore={setLimit} />
            </>
          )
        }
      </Answered>
    </Section>
  );
}

export function MostSkipped({ ask }: { ask: PageAsk }) {
  const answer = useRanking("tracks", { ...ask, compare: null }, "skips", FIRST);
  return (
    <Section title="Most skipped" description="Starts that were skipped. Why isn’t known: a skip doesn’t mean you don’t like it." testId="most-skipped">
      <Answered answer={answer} title="what was skipped" rows={4}>
        {(data) => {
          const rows = data.answer.rows.filter((r) => (number(r, "skips") ?? 0) > 0);
          const text = (row: ResultRow) => {
            const n = number(row, "skips") ?? 0;
            return `${formatCount(n)} ${n === 1 ? "skip" : "skips"}, ${plays(number(row, "plays") ?? 0)}`;
          };
          return rows.length === 0 ? <None>No skips in this period.</None> : <Tracks rows={rows} label="Most skipped" text={text} />;
        }}
      </Answered>
    </Section>
  );
}

export function TopGenres({ ask }: { ask: PageAsk }) {
  const answer = useRanking("genres", ask, "plays", FIRST);
  const whole = { period: ask.period };
  const spread = usePage(listeningKeys.part("diversity", whole), ask.filters ? null : (signal) => listeningApi.diversity(whole, signal));
  const sentence = ask.filters ? null : spread.data?.dimensions.find((d) => d.id === "genres" && d.enough_data)?.sentence;
  const players = useStatPlayers();
  return (
    <Section title="Most played genres" description={sentence} testId="top-genres" actions={<AllLink page="genres" label="All genres" />}>
      <Answered answer={answer} title="most played genres" rows={6}>
        {(data) => {
          const all = data.answer.totals.plays?.value;
          const known = data.answer.coverage.find((c) => c.key === "genre");
          return data.answer.rows.length === 0 ? (
            <None>No genres in this period. Tracks need a genre in their tags.</None>
          ) : (
            <>
              <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="Most played genres">
                {data.answer.rows.map((row, i) => {
                  const name = row.keys.genre;
                  const n = number(row, "plays") ?? 0;
                  const share = typeof all === "number" && all > 0 ? (100 * n) / all : null;
                  return (
                    <li key={name.id ?? i} className="grid gap-1 rounded-lg px-2 py-1.5">
                      <div className="flex min-w-0 items-center gap-3">
                        <span className="w-5 shrink-0 text-right font-mono text-xs text-muted-foreground tabular-nums">{row.rank ?? i + 1}</span>
                        <span className="min-w-0 flex-1 truncate text-sm font-medium" dir="auto" title={name.label}>
                          {name.id ? (
                            <Link href={`/genres/${name.id}`} className={LINK}>
                              {name.label}
                            </Link>
                          ) : (
                            name.label
                          )}
                        </span>
                        <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                          {plays(n)}
                          {share !== null && ` · ${share < 1 ? "under 1" : Math.round(share)}%`}
                        </span>
                        {name.id && (
                          <Button variant="ghost" size="icon-sm" className="shrink-0 rounded-full" aria-label={`Shuffle ${name.label}`} onClick={() => void players.genre(name.id!)}>
                            <Shuffle aria-hidden />
                          </Button>
                        )}
                      </div>
                      {share !== null && (
                        <div className="mr-11 ml-8 h-1.5 rounded-full bg-muted" aria-hidden>
                          <div className="h-full rounded-full bg-chart" style={{ width: `${Math.min(100, Math.max(1, share))}%` }} />
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
              <p className="text-xs text-pretty text-muted-foreground">
                Percent of your plays. A track with two genres counts in both, so they can add up to more than 100.
                {known && known.known < known.total && ` ${formatCount(known.total - known.known)} of ${formatCount(known.total)} plays have no genre.`}
              </p>
            </>
          );
        }}
      </Answered>
    </Section>
  );
}

/** Artists somebody played for the first time, the latest first. */
export function useNewArtists(ask: PageAsk | null) {
  const asked = ask && !ask.filters ? { period: ask.period, compare: ask.compare } : null;
  return usePage(listeningKeys.part("discovery", asked), asked && ((signal) => listeningApi.newArtists(asked, signal)));
}

export function NewArtistsList({ ask }: { ask: PageAsk }) {
  const answer = useNewArtists(ask);
  const players = useStatPlayers();
  return (
    <Section title="New artists" description="Artists you played for the first time in this period, the latest first." testId="discoveries" actions={<AllLink page="discovery" label="All discoveries" />}>
      <Answered answer={answer} title="new artists" rows={4}>
        {(data) =>
          data.newest_artists.length === 0 ? (
            <None>No new artists in this period.</None>
          ) : (
            <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="New artists">
              {data.newest_artists.map((a) => (
                <li key={a.id} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
                  <Artwork src={a.image} size={64} className="size-10 shrink-0" rounded="rounded-full" sizes="40px" />
                  <div className="grid min-w-0 flex-1">
                    <Link href={`/artists/${a.id}`} className={`truncate text-left text-sm font-medium ${LINK}`} dir="auto" title={a.name}>
                      {a.name}
                    </Link>
                    <span className="text-xs text-muted-foreground">First played {formatDay(a.day)}</span>
                  </div>
                  <Button variant="ghost" size="icon-sm" className="shrink-0 rounded-full" aria-label={`Play ${a.name}`} onClick={() => void players.artist(a.id)}>
                    <Play fill="currentColor" aria-hidden />
                  </Button>
                </li>
              ))}
            </ol>
          )
        }
      </Answered>
    </Section>
  );
}

/** Songs played in more than one recording: the original and a live version, say. Nothing when there are none. */
export function SongsAcrossVersions({ ask }: { ask: PageAsk }) {
  const asked = { period: ask.period };
  const answer = usePage(listeningKeys.part("versions", asked), (signal) => listeningApi.songVersions(asked, signal));
  const songs = (answer.data?.works.items ?? []).filter((w) => w.versions.length > 1);
  if (songs.length === 0) return null;
  return (
    <Section title="Songs across versions" description="Songs you played in more than one recording." testId="stats-compositions">
      <ol className="grid gap-2 md:grid-cols-2" aria-label="Songs across versions">
        {songs.slice(0, FIRST).map((w) => (
          <li key={w.work_id} className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4">
            <div className="flex min-w-0 items-baseline gap-2">
              <Link href={`/compositions/${w.work_id}`} className={`min-w-0 truncate text-sm font-medium ${LINK}`} dir="auto" title={w.title}>
                {w.title}
              </Link>
              <span className="ml-auto shrink-0 text-xs text-muted-foreground tabular-nums">{plays(w.plays)}</span>
            </div>
            <p className="text-xs text-pretty break-words text-muted-foreground" dir="auto">
              {w.versions.map((v) => `${v.title}${v.artist ? `, ${v.artist}` : ""} (${formatCount(v.plays)})`).join(" · ")}
            </p>
          </li>
        ))}
      </ol>
      {answer.data && answer.data.works.total > FIRST && (
        <p className="text-xs text-muted-foreground">
          The ten played most of {formatCount(answer.data.works.total)}.
        </p>
      )}
    </Section>
  );
}
