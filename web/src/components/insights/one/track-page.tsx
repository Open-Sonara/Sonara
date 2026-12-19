"use client";

/**
 * Sonara Insights (Phase 43, 58.13): `/insights/tracks/{id or key}`: how much and when somebody plays one track, its story
 * (first listen, likes, times on repeat, other versions) and which recordings of the song they play. Also for tracks that
 * aren't in the library (any more).
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  Ban,
  CalendarPlus,
  Check,
  Heart,
  HeartOff,
  ListMinus,
  ListPlus,
  type LucideIcon,
  Pause,
  Play,
  Repeat,
  Repeat1,
  RotateCcw,
  Shuffle,
  Star,
  StarOff,
  TrendingUp,
  Undo2,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { type ReactNode, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { retryInsights } from "@/lib/insights/api";
import { keepPeriod } from "@/lib/insights/period";
import type { Period } from "@/lib/insights/types";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import { oneHref } from "@/lib/insights/w2/links";
import type { TrackEvent, TrackEventKind, TrackPage as TrackData } from "@/lib/insights/w2/types";
import { daysText, figureOf, inDays, inText, lengthText, numberOf, playsAndTime, plural, shareText } from "@/lib/insights/w2/words";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { ExplainButton } from "../methodology";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { BehindNumbers, Ends, type Fact, Facts, figureNumbers, KeyNumbers, Lead, MusicList, Notes, PageBody, Part, TextLink } from "../w2/parts";
import { usePlayFromHere } from "../w2/use-play";
import { Activity, ALL_TIME, lifeFacts, OneHeader, RecordingLink } from "./shared";

const MAIN = ["plays", "listened_ms", "share_plays", "completion_rate", "skip_rate", "active_days"];
const STORY = 12;

export function TrackPage({ trackKey }: { trackKey: string }) {
  const view = useInsightsView("listening", ALL_TIME);
  const { period, compare } = view;
  const ask = { period, compare, filter: view.ask?.filters ?? null };
  const query = useQuery({
    queryKey: playedKeys.track(trackKey, ask),
    queryFn: () => playedApi.track(trackKey, ask),
    enabled: view.ask !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-track">
      <PageBody query={query} title="this track">
        {(data) => (
          <BehindNumbers period={period} filter={view.ask?.filters}>
            <Body data={data} view={view} />
          </BehindNumbers>
        )}
      </PageBody>
    </div>
  );
}

function leadOf(data: TrackData): string {
  const name = `“${inText(data.track.title)}”`;
  const plays = numberOf(figureOf(data.figures, "plays")?.value) ?? 0;
  const days = inDays(data.period);
  if (data.plays_ever === 0) return `You haven’t played ${name} yet.`;
  if (plays === 0) return `You didn’t play ${name} ${days || "in these days"}.`;
  return days ? `You played ${name} ${plural(plays, "time")} ${days}.` : `You’ve played ${name} ${plural(plays, "time")}${data.first_listen ? ` since ${formatDay(data.first_listen.day)}` : ""}.`;
}

/** The last months against the ones before: in plays, not in liking. */
function latelyFact({ lately: l }: TrackData): Fact {
  const before = `${plural(l.plays, "play")} in the last ${l.days} days, ${formatCount(l.before)} in the ${l.days} days before.`;
  return { key: "lately", label: "Lately", term: "less_often", value: l.less === true ? "Less often than before" : plural(l.plays, "play"), note: l.less === null ? `${before} Plays may be missing, so it can’t be said whether that is less often.` : before };
}

function Body({ data, view }: { data: TrackData; view: ReturnType<typeof useInsightsView> }) {
  const back = keepPeriod(useSearchParams());
  const players = usePlayFromHere();
  const { track, figures } = data;
  const enough = data.comparison?.enough_data !== false;
  const id = track.in_library ? track.track_id : null;
  return (
    <>
      <OneHeader
        back={{ href: `/insights/tracks${back}`, label: "Tracks" }}
        image={track.image}
        title={track.title}
        detail={<TrackNames track={track} period={view.period} />}
        library={track.track_id ? `/tracks/${track.track_id}` : null}
        actions={
          id && (
            <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.tracks([id])}>
              <Play aria-hidden /> Play
            </Button>
          )
        }
      />
      <InsightsToolbar view={view} labels={data.labels} />
      <Lead testId="track-lead">{leadOf(data)}</Lead>
      {data.plays_ever > 0 && (
        <>
          <div className="grid gap-4">
            <KeyNumbers items={figureNumbers(figures, MAIN, { enough })} comparison={data.comparison} testId="track-numbers" />
            <Activity result={data.activity} steps={data.steps} about={track.title} />
          </div>
          <Part title="Over all the years" description="From everything Sonara knows, whichever days are chosen above.">
            <Facts
              items={[
                ...lifeFacts({ first: data.first_listen, last: data.last_listen, peak: data.peak, streak: data.streak, named: false, choosePeriod: view.setPeriod }),
                ...(data.best_day && data.best_day.plays > 1 ? [{ key: "best_day", label: "Most plays in a day", value: plural(data.best_day.plays, "play"), note: formatDay(data.best_day.day) }] : []),
                latelyFact(data),
              ]}
              label={`You and ${track.title}`}
              testId="track-life"
            />
          </Part>
        </>
      )}
      {data.timeline.length > 0 && <Story data={data} />}
      {data.versions.length > 1 && <Versions data={data} period={view.period} players={players} />}
      {data.plays_ever > 0 && <Notes warnings={data.warnings} />}
    </>
  );
}

function TrackNames({ track, period }: { track: TrackData["track"]; period: Period }) {
  const artists: ReactNode =
    track.artists.length > 0
      ? track.artists.map((a, i) => (
          <span key={a.id}>
            {i > 0 && ", "}
            <TextLink href={oneHref("artist", a.id ?? "", period)} className="font-normal">
              <bdi>{a.label}</bdi>
            </TextLink>
          </span>
        ))
      : track.artist && <bdi>{track.artist}</bdi>;
  return (
    <>
      {artists}
      {track.album?.id && (
        <>
          {artists && " · "}
          <TextLink href={oneHref("album", track.album.id, period)} className="font-normal">
            <bdi>{track.album.label}</bdi>
          </TextLink>
        </>
      )}
      {!track.in_library && <span className="block">Not in your library{track.track_id ? " any more" : ""}.</span>}
    </>
  );
}

// --- its story --------------------------------------------------------------------------------------------------------------------

const ICONS: Record<TrackEventKind, LucideIcon> = {
  added: CalendarPlus,
  first_listen: Play,
  first_completed: Check,
  liked: Heart,
  unliked: HeartOff,
  rated: Star,
  unrated: StarOff,
  playlist_added: ListPlus,
  playlist_removed: ListMinus,
  hidden: Ban,
  unhidden: Undo2,
  peak: TrendingUp,
  on_repeat: Repeat1,
  came_back: RotateCcw,
  less_often: Pause,
  version_switch: Shuffle,
};
const TERMS: Partial<Record<TrackEventKind, string>> = { peak: "peak", on_repeat: "on_repeat", came_back: "came_back", less_often: "less_often", version_switch: "version_switch" };

/** What an event says besides its name. */
export function eventText(e: TrackEvent): ReactNode {
  switch (e.kind) {
    case "rated":
      return e.old !== null ? `${e.new} of 5, ${e.old} before` : `${e.new} of 5`;
    case "playlist_added":
    case "playlist_removed":
      return e.playlist && <bdi>{e.playlist.label}</bdi>;
    case "peak":
    case "on_repeat":
      return e.plays !== null && plural(e.plays, "play");
    case "came_back":
      return e.days !== null && `After ${lengthText(e.days)} without a play`;
    case "less_often":
      return e.plays !== null && `${plural(e.plays, "play")} in that time`;
    case "version_switch":
      return (
        e.versions && (
          <>
            You played <RecordingLink recording={e.versions.to} /> most, <RecordingLink recording={e.versions.from} /> before that
          </>
        )
      );
    default:
      return null;
  }
}

function Story({ data }: { data: TrackData }) {
  const [all, setAll] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  // Newest first: what changed lately is what people look for.
  const events = [...data.timeline].reverse();
  const shown = all ? events : events.slice(0, STORY);
  const showAll = () => {
    setAll(true);
    // The button goes away: reading goes on with the first one that came.
    requestAnimationFrame(() => list.current?.querySelector<HTMLElement>("li[tabindex]")?.focus());
  };
  return (
    <Part title="Its story" description={data.changes_since ? `Likes, ratings and playlist changes are known from ${formatDay(data.changes_since)} on.` : undefined} testId="track-story">
      <ol ref={list} className="min-w-0 rounded-2xl border bg-card px-4 py-1" aria-label={`What happened with ${data.track.title}, newest first`}>
        {shown.map((e, i) => {
          const Icon = ICONS[e.kind] ?? Repeat;
          const more = eventText(e);
          return (
            <li key={`${e.kind}-${e.day}-${i}`} tabIndex={i === STORY ? -1 : undefined} className="flex min-w-0 items-start gap-3 border-b py-2.5 text-sm outline-none last:border-b-0" data-testid={`event-${e.kind}`}>
              <Icon className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
              <div className="grid min-w-0 flex-1 gap-0.5">
                <span className="flex min-h-6 items-center gap-0.5 font-medium">
                  {e.label}
                  {TERMS[e.kind] && <ExplainButton term={TERMS[e.kind]} label={e.label} />}
                </span>
                {more && <span className="text-pretty break-words text-muted-foreground">{more}</span>}
              </div>
              <span className="max-w-[45%] shrink-0 pt-0.5 text-right text-muted-foreground">
                {daysText(e.day, e.to)}
                {!e.date_known && <span className="block text-xs">The day it was imported</span>}
                {e.imported && e.date_known && <span className="block text-xs">Imported</span>}
              </span>
            </li>
          );
        })}
      </ol>
      {events.length > STORY && !all && (
        <Button variant="outline" size="sm" className="w-fit" onClick={showAll}>
          Show all {events.length}
        </Button>
      )}
    </Part>
  );
}

function Versions({ data, period, players }: { data: TrackData; period: Period; players: ReturnType<typeof usePlayFromHere> }) {
  const total = data.versions.reduce((sum, v) => sum + v.plays, 0);
  return (
    <Part title="The song’s recordings" description={`Plays of each recording of this song ${inDays(data.period) || "of all time"}.`} testId="track-versions">
      <MusicList
        label="Recordings of this song"
        busy={players.busy}
        rows={data.versions.map((v) => ({
          key: v.key,
          title: v.title,
          image: v.image,
          href: v.this ? null : oneHref("track", v.track_id ?? v.key, period),
          detail: [v.artist, v.types.map((t) => t.label).join(", ")].filter(Boolean).join(" · "),
          note: v.this ? "This track" : undefined,
          value: (
            <Ends>
              <span>{v.last_day === null ? "Never played" : playsAndTime(v.plays, v.listened_ms)}</span>
              {total >= 20 && v.plays > 0 && <span>{shareText((v.plays / total) * 100)} of them</span>}
            </Ends>
          ),
          onPlay: v.track_id ? () => void players.tracks([v.track_id!]) : undefined,
        }))}
      />
    </Part>
  );
}
