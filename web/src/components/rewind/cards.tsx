"use client";

import Link from "next/link";
import { Artwork } from "@/components/player/artwork";
import type { ReactNode } from "react";
import type { RewindArtistSnap, RewindCard, RewindPersonality, RewindReport, RewindTrackSnap } from "@/lib/api/types";
import { artworkSrc, beforeWords, changeText, plural, sharePercent, slideTitle, spanWords, type StorySlide } from "@/lib/rewind/rewind";
import { formatDay, formatHourRange } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { ModuleSource } from "@/components/modules/blocks";

function Art({ id, alt, className }: { id: string | null | undefined; alt: string; className?: string }) {
  const rounded = className?.includes("rounded-full") ? "rounded-full" : "rounded-2xl";
  return <Artwork src={artworkSrc(id, 512)} alt={alt} sizes="(min-width: 640px) 192px, 160px" rounded={rounded} className={cn("shadow-lg", className)} />;
}

function Big({ children }: { children: ReactNode }) {
  return <p className="text-5xl font-semibold leading-none tracking-tight text-balance break-words sm:text-6xl">{children}</p>;
}

function Line({ children, muted }: { children: ReactNode; muted?: boolean }) {
  return <p className={cn("text-base text-pretty sm:text-lg", muted && "text-muted-foreground")}>{children}</p>;
}

function trackLine(t: RewindTrackSnap): string {
  return t.artists.length > 0 ? `${t.title} — ${t.artists.join(", ")}` : t.title;
}

function TrackHero({ track, children }: { track: RewindTrackSnap; children?: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-4 sm:grid-cols-[minmax(0,12rem)_1fr] sm:items-center">
      <Art id={track.artwork_id} alt={track.album ? `Cover of ${track.album}` : ""} className="aspect-square w-40 sm:w-full" />
      <div className="grid min-w-0 gap-2">
        <p className="text-3xl font-semibold leading-tight tracking-tight text-balance break-words sm:text-4xl">{track.title}</p>
        {track.artists.length > 0 && <Line>{track.artists.join(", ")}</Line>}
        {track.album && (
          <Line muted>
            {track.album_id ? (
              <Link href={`/albums/${track.album_id}`} className="underline-offset-4 hover:underline">
                {track.album}
              </Link>
            ) : (
              track.album
            )}
            {track.year ? ` · ${track.year}` : ""}
          </Line>
        )}
        {children}
      </div>
    </div>
  );
}

function ArtistHero({ artist, children }: { artist: RewindArtistSnap; children?: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-4 sm:grid-cols-[minmax(0,12rem)_1fr] sm:items-center">
      <Art id={artist.artwork_id} alt="" className="aspect-square w-40 rounded-full sm:w-full" />
      <div className="grid min-w-0 gap-2">
        <Link href={`/artists/${artist.id}`} className="w-fit text-3xl font-semibold leading-tight tracking-tight text-balance break-words underline-offset-4 hover:underline sm:text-4xl">
          {artist.name}
        </Link>
        {children}
      </div>
    </div>
  );
}

function RunnersUp({ items }: { items: { label: string; plays: number }[] }) {
  if (items.length === 0) return null;
  return (
    <ol className="grid gap-1 border-t pt-3 text-sm" start={2} aria-label="Runners-up">
      {items.map((item, i) => (
        <li key={`${item.label}-${i}`} className="flex min-w-0 items-baseline gap-2">
          <span className="w-5 shrink-0 text-muted-foreground tabular-nums">{i + 2}</span>
          <span className="min-w-0 flex-1 truncate">{item.label}</span>
          <span className="shrink-0 text-muted-foreground tabular-nums">{plural(item.plays, "play")}</span>
        </li>
      ))}
    </ol>
  );
}

/** What the cards read of the report they're in. */
export type CardReport = Pick<RewindReport, "kind" | "compared_with">;

/** When a first or last track was played: an import may know only the day. */
function playedWhen(card: { played_at: string; date?: string; timed?: boolean }): string {
  if (card.date && card.timed === false) return formatDay(card.date);
  return new Date(card.played_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function CardBody({ card, report }: { card: RewindCard; report: CardReport }) {
  switch (card.type) {
    case "listening_time": {
      const change = changeText(card.minutes, card.previous_minutes, beforeWords(report));
      return (
        <>
          <Big>{card.minutes.toLocaleString("en-US")}</Big>
          <Line>minutes of music{card.hours >= 1 ? `, about ${card.hours.toLocaleString("en-US")} hours` : ""}.</Line>
          {change && <Line muted>{change}.</Line>}
          {card.unknown_duration_plays ? (
            <Line muted>
              {plural(card.unknown_duration_plays, "imported play")} without a duration {card.unknown_duration_plays === 1 ? "isn’t" : "aren’t"} in these minutes
              {card.estimated_minutes != null ? ` (about ${card.estimated_minutes.toLocaleString("en-US")} minutes with the tracks’ full lengths)` : ""}.
            </Line>
          ) : null}
        </>
      );
    }
    case "share_of_listening":
      return (
        <>
          <Big>{sharePercent(card.share)}</Big>
          <Line>
            of your plays were {card.name}: {card.plays.toLocaleString("en-US")} of {card.of_plays.toLocaleString("en-US")}.
          </Line>
          {card.place !== null && card.among !== null && card.among > 1 && (
            <Line muted>{card.place === 1 ? `The artist you played most, of ${card.among.toLocaleString("en-US")}.` : `Number ${card.place.toLocaleString("en-US")} of the ${card.among.toLocaleString("en-US")} artists you played.`}</Line>
          )}
        </>
      );
    case "tracks_discovered":
      return (
        <>
          <Big>{card.count.toLocaleString("en-US")}</Big>
          <Line>
            of the {plural(card.of, "track")} you played {card.count === 1 ? "was" : "were"} new to you.
          </Line>
        </>
      );
    case "first_listen":
      return card.track ? (
        <TrackHero track={card.track}>
          <Line muted>{card.in_period ? `The first time you heard them, as far as Sonara knows: ${formatDay(card.date)}.` : `You first played them on ${formatDay(card.date)}, as far as Sonara knows.`}</Line>
        </TrackHero>
      ) : null;
    case "variety":
      return (
        <>
          <Big>{card.tracks.toLocaleString("en-US")}</Big>
          <Line>different tracks, by {plural(card.artists, "artist")}, from {plural(card.albums, "album")}.</Line>
        </>
      );
    case "albums_discovered":
      return (
        <>
          <Big>{card.count.toLocaleString("en-US")}</Big>
          <Line>{card.count === 1 ? "album you played for the first time ever." : "albums you played for the first time ever."}</Line>
        </>
      );
    case "top_track":
      return card.track ? (
        <>
          <TrackHero track={card.track}>
            <Line muted>{plural(card.plays, "play")}</Line>
          </TrackHero>
          <RunnersUp items={card.runners_up.filter((r) => r.track).map((r) => ({ label: trackLine(r.track!), plays: r.plays }))} />
        </>
      ) : null;
    case "top_artist":
      return (
        <>
          <ArtistHero artist={card.artist}>
            <Line muted>{plural(card.plays, "play")}</Line>
          </ArtistHero>
          <RunnersUp items={card.runners_up.map((r) => ({ label: r.artist.name, plays: r.plays }))} />
        </>
      );
    case "top_album":
      return (
        <>
          <div className="grid min-w-0 gap-4 sm:grid-cols-[minmax(0,12rem)_1fr] sm:items-center">
            <Art id={card.album.artwork_id} alt={`Cover of ${card.album.title}`} className="aspect-square w-40 sm:w-full" />
            <div className="grid min-w-0 gap-2">
              <Link href={`/albums/${card.album.id}`} className="w-fit text-3xl font-semibold leading-tight tracking-tight text-balance break-words underline-offset-4 hover:underline sm:text-4xl">
                {card.album.title}
              </Link>
              {card.album.artist && <Line>{card.album.artist}</Line>}
              <Line muted>
                {plural(card.plays, "play")}
                {card.album.year ? ` · ${card.album.year}` : ""}
              </Line>
            </div>
          </div>
          <RunnersUp items={card.runners_up.map((r) => ({ label: r.album.artist ? `${r.album.title} — ${r.album.artist}` : r.album.title, plays: r.plays }))} />
        </>
      );
    case "top_genre":
      return (
        <>
          <Big>{card.genre}</Big>
          <Line>{sharePercent(card.share)} of your plays.</Line>
          {card.others.length > 0 && <Line muted>Then {card.others.map((o) => `${o.genre} (${sharePercent(o.share)})`).join(", ")}.</Line>}
        </>
      );
    case "top_decade":
      return (
        <>
          <Big>The {card.decade}</Big>
          <Line>{sharePercent(card.share)} of the plays of music with a release year.</Line>
        </>
      );
    case "longest_streak":
      return (
        <>
          <Big>{plural(card.days, "day")}</Big>
          <Line>
            in a row with music, {formatDay(card.start)} to {formatDay(card.end)}.
          </Line>
        </>
      );
    case "busiest_day":
      return (
        <>
          <Big>{formatDay(card.date)}</Big>
          <Line>
            {/* no minutes: an import that knows the plays and not how long they lasted */}
            {card.minutes > 0 ? `${plural(card.minutes, "minute")} and ${plural(card.plays, "play")}` : plural(card.plays, "play")}: your busiest day.
          </Line>
        </>
      );
    case "top_hour":
      return (
        <>
          <Big>{formatHourRange(card.hour)}</Big>
          <Line>is when you listened most.</Line>
        </>
      );
    case "first_track":
    case "last_track":
      return card.track ? (
        <TrackHero track={card.track}>
          <Line muted>
            {card.type === "first_track" ? `The first thing you played in ${spanWords(report.kind)}` : `The last thing you played in ${spanWords(report.kind)}`},{" "}
            {playedWhen(card)}.
          </Line>
        </TrackHero>
      ) : null;
    case "repeat_day":
      return card.track ? (
        <TrackHero track={card.track}>
          <Line muted>
            {plural(card.plays, "time")} on {formatDay(card.date)}.
          </Line>
        </TrackHero>
      ) : null;
    case "rising_artist":
      return (
        <ArtistHero artist={card.artist}>
          <Line muted>
            {plural(card.plays, "play")}, up from {card.previous_plays.toLocaleString("en-US")} in {beforeWords(report)}.
          </Line>
        </ArtistHero>
      );
    case "new_favorites":
      return (
        <>
          <Line>Artists you heard for the first time and kept coming back to:</Line>
          <ol className="grid gap-2">
            {card.artists.map((a) => (
              <li key={a.artist.id} className="flex min-w-0 items-center gap-3">
                <Art id={a.artist.artwork_id} alt="" className="size-12 shrink-0 rounded-full" />
                <Link href={`/artists/${a.artist.id}`} className="min-w-0 flex-1 truncate text-lg font-medium underline-offset-4 hover:underline">
                  {a.artist.name}
                </Link>
                <span className="shrink-0 text-sm text-muted-foreground tabular-nums">{plural(a.plays, "play")}</span>
              </li>
            ))}
          </ol>
        </>
      );
    case "genre_shift":
      return (
        <div className="grid gap-4">
          {card.gained && (
            <div className="grid gap-1">
              <Big>{card.gained.genre}</Big>
              <Line>
                grew from {sharePercent(card.gained.from)} to {sharePercent(card.gained.to)} of your plays.
              </Line>
            </div>
          )}
          {card.lost && (
            <Line muted>
              {card.lost.genre} went from {sharePercent(card.lost.from)} to {sharePercent(card.lost.to)}.
            </Line>
          )}
        </div>
      );
    case "top_composition":
      return (
        <>
          <Big>{card.title}</Big>
          <Line>
            {card.original_artist ? `by ${card.original_artist}: ` : ""}
            {plural(card.plays, "play")} across {plural(card.versions, "version")}.
          </Line>
          <ol className="grid gap-1 border-t pt-3 text-sm" aria-label="Versions you played">
            {card.recordings
              .filter((r) => r.track)
              .map((r, i) => (
                <li key={`${r.track!.id}-${i}`} className="flex min-w-0 items-baseline gap-2">
                  <span className="min-w-0 flex-1 truncate">{trackLine(r.track!)}</span>
                  {r.types.length > 0 && <span className="shrink-0 text-xs text-muted-foreground">{r.types.map((t) => t.replace(/_/g, " ")).join(", ")}</span>}
                  <span className="shrink-0 text-muted-foreground tabular-nums">{plural(r.plays, "play")}</span>
                </li>
              ))}
          </ol>
        </>
      );
    case "version_mix":
      return (
        <>
          <Big>{sharePercent(card.alternative_share)}</Big>
          <Line>
            of your {card.basis === "listening_time" ? "listening time" : "plays"} went to covers, remixes, live recordings and other versions.
          </Line>
          <Line muted>
            Your favorite kind: {card.favorite_type.name.toLowerCase()} ({plural(card.favorite_type.plays, "play")}).
          </Line>
        </>
      );
    case "top_original":
    case "top_cover":
      return card.track ? (
        <TrackHero track={card.track}>
          <Line muted>
            {plural(card.plays, "play")}: {card.type === "top_cover" ? "the cover you played most." : "the original recording you played most."}
          </Line>
        </TrackHero>
      ) : null;
    case "favorite_cover_artist":
      return (
        <ArtistHero artist={card.artist}>
          <Line muted>
            {plural(card.plays, "play")} of {plural(card.covers, "cover")} they performed: the covers you played most.
          </Line>
        </ArtistHero>
      );
    case "favorite_remix":
      return card.track ? (
        <TrackHero track={card.track}>
          <Line muted>
            {plural(card.plays, "play")}: the remix you played most{card.remixers.length > 0 ? `, remixed by ${card.remixers.join(", ")}` : ""}.
          </Line>
        </TrackHero>
      ) : null;
    case "favorite_remixer":
      return (
        <>
          <Big>{card.name}</Big>
          <Line>{plural(card.plays, "play")} of their remixes.</Line>
        </>
      );
    case "most_versions":
      return (
        <>
          <Big>{card.title}</Big>
          <Line>
            {card.original_artist ? `by ${card.original_artist}: ` : ""}
            {card.played === undefined
              ? `${plural(card.count, "version")} in the library, more than any other song.`
              : `you played or liked ${plural(card.count, "version")} of it, more than of any other song.`}
          </Line>
          {card.played !== undefined && (
            <Line muted>
              {plural(card.played, "version")} played{card.liked ? `, ${plural(card.liked, "version")} liked` : ""}.
            </Line>
          )}
        </>
      );
    default:
      return null;
  }
}

function PersonalityBody({ personality }: { personality: RewindPersonality }) {
  return (
    <>
      <Big>{personality.name}</Big>
      <Line>{personality.summary}</Line>
      {personality.reasons.length > 0 && (
        <ul className="grid list-disc gap-1 pl-5 text-sm sm:text-base">
          {personality.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {personality.runner_up && <Line muted>Your listening also fits {personality.runner_up.name}.</Line>}
      <p className="text-xs text-muted-foreground">{personality.note}</p>
    </>
  );
}

/** One slide of the story: the card's own heading and only the numbers the report has. */
export function SlideContent({ slide, report, headingId }: { slide: StorySlide; report: CardReport; headingId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-4">
      <h2 id={headingId} className="text-sm font-semibold uppercase tracking-[0.08em] text-brand-text">
        {slideTitle(slide)}
      </h2>
      {slide.kind === "personality" ? (
        <PersonalityBody personality={slide.personality} />
      ) : slide.kind === "module" ? (
        <div className="grid gap-2" data-testid="rewind-module-card">
          <ModuleSource moduleId={slide.moduleId} moduleName={slide.moduleName} source={slide.source} headingLevel={3} />
          <p className="text-xs text-muted-foreground">From {slide.moduleName}</p>
        </div>
      ) : (
        <CardBody card={slide.card} report={report} />
      )}
    </div>
  );
}
