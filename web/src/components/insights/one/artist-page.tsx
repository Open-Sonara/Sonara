"use client";

/**
 * Sonara Insights (Phase 43, 58.11): `/insights/artists/{id}`: how much and when somebody plays one artist, how much of what
 * the library has of them was heard, and who was first played after them. It's about everything that is known unless the
 * address names other days; first and last listen are always about everything.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { History, Play, Scale } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { retryInsights } from "@/lib/insights/api";
import { keepPeriod } from "@/lib/insights/period";
import type { InsightsResult, Period } from "@/lib/insights/types";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import { comparedHref, inLibrary, oneHref } from "@/lib/insights/w2/links";
import type { ArtistPage as ArtistData, FoundAfter } from "@/lib/insights/w2/types";
import { figureOf, inDays, inText, listed, numberOf, playsAndTime, plural, shareText, spanName } from "@/lib/insights/w2/words";
import { formatDay } from "@/lib/stats/stats";
import { canUseTimeMachine, timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { PlaylistButton } from "../playlist-dialog";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { BehindNumbers, Facts, figureNumbers, KeyNumbers, Lead, MusicList, type MusicRow, Notes, numberFact, PageBody, Pair, Part, Quiet } from "../w2/parts";
import { usePlayFromHere } from "../w2/use-play";
import { HeardAlbums } from "./heard-albums";
import { Activity, ALL_TIME, lifeFacts, OneHeader, useOpenFigure } from "./shared";

const MAIN = ["plays", "listened_ms", "share_plays", "unique_tracks", "completion_rate", "active_days"];
const MORE = ["share_listened_ms", "unique_albums", "replay_rate", "skip_rate", "rating"];

export function ArtistPage({ id }: { id: string }) {
  const view = useInsightsView("listening", ALL_TIME);
  const { period, compare } = view;
  const ask = { period, compare, filter: view.ask?.filters ?? null };
  const query = useQuery({ queryKey: playedKeys.artist(id, ask), queryFn: () => playedApi.artist(id, ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-artist">
      <PageBody query={query} title="this artist">
        {(data) => (
          <BehindNumbers period={period} filter={view.ask?.filters}>
            <Body data={data} view={view} id={id} />
          </BehindNumbers>
        )}
      </PageBody>
    </div>
  );
}

/** The page's question in one sentence: how much of one's listening it is. */
function leadOf(data: ArtistData): string {
  const name = inText(data.artist.label);
  const plays = numberOf(figureOf(data.figures, "plays")?.value) ?? 0;
  const share = numberOf(figureOf(data.figures, "share_plays")?.value);
  const days = inDays(data.period);
  if (data.plays_ever === 0) return `You haven’t played ${name} yet.`;
  if (plays === 0) return `You didn’t play ${name} ${days || "in these days"}.`;
  const part = share !== null && !data.warnings.some((w) => w.code === "too_little_data") ? `, ${shareText(share)} of everything you played` : "";
  if (days) return `You played ${name} ${plural(plays, "time")} ${days}${part}.`;
  return `You’ve played ${name} ${plural(plays, "time")}${data.first_listen ? ` since ${formatDay(data.first_listen.day)}` : ""}${part}.`;
}

function Body({ data, view, id }: { data: ArtistData; view: ReturnType<typeof useInsightsView>; id: string }) {
  const back = keepPeriod(useSearchParams());
  const user = useCurrentUser();
  const open = useOpenFigure(data.artist.label);
  const players = usePlayFromHere();
  const { artist, figures } = data;
  const enough = data.comparison?.enough_data !== false;
  const played = Number(figureOf(figures, "plays")?.value ?? 0) > 0;
  const journey = timeMachinePageBuilt("artists") && canUseTimeMachine(user) && data.plays_ever > 0;
  const more = figureNumbers(figures, MORE, { enough });
  return (
    <>
      <OneHeader
        back={{ href: `/insights/artists${back}`, label: "Artists" }}
        image={artist.image}
        round
        title={artist.label}
        library={`/artists/${id}`}
        actions={
          <>
            {played && (
              <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.behind("all", data.request)}>
                <Play aria-hidden /> Play what you played
              </Button>
            )}
            {played && <PlaylistButton size="sm" source={{ items: data.request }} name={`${artist.label}, ${spanName(data.period)}`} />}
            <Button asChild size="sm" variant="outline">
              <Link href={comparedHref([id], view.period)}>
                <Scale aria-hidden /> Compare
              </Link>
            </Button>
            {journey && (
              <Button asChild size="sm" variant="outline">
                <Link href={`/time-machine/artists/${id}`}>
                  <History aria-hidden /> In Time Machine
                </Link>
              </Button>
            )}
          </>
        }
      />
      <InsightsToolbar view={view} labels={data.labels} />
      <Lead testId="artist-lead">{leadOf(data)}</Lead>
      {data.plays_ever > 0 && (
        <>
          <div className="grid gap-4">
            <KeyNumbers items={figureNumbers(figures, MAIN, { open, enough })} comparison={data.comparison} testId="artist-numbers" />
            <Activity result={data.activity} steps={data.steps} about={artist.label} />
          </div>
          {played && (
            <Pair>
              <Played title="Tracks you played most" result={data.tracks} kind="track" of={artist.label} period={view.period} players={players} />
              <Played title="Albums you played most" result={data.albums} kind="album" of={artist.label} period={view.period} players={players} />
            </Pair>
          )}
          <Part title="Over all the years" description="From everything Sonara knows, whichever days are chosen above.">
            <Facts items={lifeFacts({ first: data.first_listen, last: data.last_listen, peak: data.peak, streak: data.streak, named: true, choosePeriod: view.setPeriod })} label={`You and ${artist.label}`} testId="artist-life" />
          </Part>
        </>
      )}
      <FromLibrary data={data} period={view.period} />
      {data.found_after.length > 0 && <FoundLater found={data.found_after} name={artist.label} period={view.period} />}
      {more.length > 0 && played && (
        <Part title="More numbers" description={data.period.kind === "lifetime" ? undefined : spanName(data.period)}>
          <Facts items={more.map(numberFact)} testId="artist-more" />
        </Part>
      )}
      {data.plays_ever > 0 && <Notes warnings={data.warnings} />}
    </>
  );
}

/** The ten played most, from an answer of the engine. Whose they are is said only when it isn’t this artist alone. */
function Played({ title, result, kind, of, period, players }: { title: string; result: InsightsResult; kind: "track" | "album"; of: string; period: Period; players: ReturnType<typeof usePlayFromHere> }) {
  const ids = kind === "track" ? result.rows.flatMap((r) => (r.keys.track.id ? (inLibrary(r.keys.track.id) ?? []) : [])) : [];
  // What belongs to no album is no album.
  const rows = result.rows.filter((r) => r.keys[kind].id !== null).map((r): MusicRow => {
    const name = r.keys[kind];
    const track = kind === "track" && name.id ? inLibrary(name.id) : null;
    return {
      key: name.id ?? name.label,
      title: name.label,
      detail: (
        <>
          {playsAndTime(Number(r.values.plays.value ?? 0), Number(r.values.listened_ms.value ?? 0))}
          {name.detail && name.detail !== of && (
            <>
              {" · "}
              <bdi>{name.detail}</bdi>
            </>
          )}
        </>
      ),
      image: name.image,
      href: name.id ? oneHref(kind, name.id, period) : null,
      onPlay: track ? () => void players.tracks(ids, track) : undefined,
    };
  });
  return (
    <Part title={title}>
      {rows.length ? <MusicList label={title} rows={rows} rank={1} busy={players.busy} /> : <Quiet>{kind === "album" ? "None of it belongs to an album." : "Nothing in these days."}</Quiet>}
    </Part>
  );
}

function FromLibrary({ data, period }: { data: ArtistData; period: Period }) {
  const { library: l, artist } = data;
  const albums = l.albums_list ?? [];
  if (l.tracks === 0) return null;
  const states = [l.albums_heard > 0 && `${plural(l.albums_heard, "album")} heard in full`, l.albums_started > 0 && `${l.albums_started} in part`, l.albums_untouched > 0 && `${l.albums_untouched} not played yet`].filter((s): s is string => Boolean(s));
  return (
    <Part
      title="Of what the library has"
      description={
        <>
          {l.tracks_played === 0 ? `${plural(l.tracks, "track")} by them ${l.tracks === 1 ? "is" : "are"} here, and you haven’t played any yet.` : `You played ${l.tracks_played} of their ${plural(l.tracks, "track")} here and heard ${l.tracks_heard} to the end.${states.length > 0 ? ` ${listed(states)}.` : ""}`} This is what your library has, not everything they made.
        </>
      }
      testId="artist-library"
    >
      {albums.length > 0 ? (
        <HeardAlbums albums={albums} label={`Albums by ${artist.label}`} period={period} />
      ) : (
        <Quiet>Their tracks here belong to no album.</Quiet>
      )}
    </Part>
  );
}

const REASONS: Record<string, string> = { same_genres: "similar genres", same_recordings: "on the same recordings" };

function FoundLater({ found, name, period }: { found: readonly FoundAfter[]; name: string; period: Period }) {
  return (
    <Part title="First played after them" description={`Artists like ${inText(name)} that you first played later. It says what came after, not that one led to the other.`} testId="artist-found-after">
      <MusicList
        round
        label="First played after them"
        rows={found.map((f) => ({
          key: f.id ?? f.label,
          title: f.label,
          image: f.image,
          href: f.id ? oneHref("artist", f.id, period) : null,
          detail: `First played ${formatDay(f.first_day)}: ${listed(f.reasons.map((r) => REASONS[r] ?? r))}`,
          value: plural(f.plays, "play"),
        }))}
      />
    </Part>
  );
}
