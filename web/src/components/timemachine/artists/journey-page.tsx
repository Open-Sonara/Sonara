"use client";

/**
 * Sonara Time Machine (Phase 41), W2: an artist's journey (`/time-machine/artists/[id]`): your history with one artist
 * as far as Sonara knows it. First and last known listen, plays per month (a chart with the same numbers as a table),
 * your busiest three months, quiet stretches with no known plays and when you came back, how each year compared with the
 * one before, your most played recordings of theirs (play them), their recordings you played a lot and not for a long
 * time, albums with your first known listen, the order they released them beside the order you discovered them, the
 * listening eras where they mattered, versions you played, and Sonara Watch releases since your last known listen.
 * Soundtracks can be made from the journey (kept in Soundtracks).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Music, UserRound } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryUnlessDisabled, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import {
  busiestMonth,
  CHANGE_TEXT,
  erasApi,
  erasOfArtist,
  JOURNEY_MODES,
  journeyErasKey,
  journeyKeys,
  journeyMixApi,
  journeysApi,
  knownListenText,
  quietPeriods,
  releaseText,
  timelineHeights,
  yearTicks,
  type Journey,
  type JourneyMix,
  type JourneyMode,
} from "@/lib/timemachine/journeys";
import { monthLabel, monthSpan, playsText } from "@/lib/timemachine/lists";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { VERSION_TYPE_LABELS } from "@/lib/watch/sources";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { ShareButton } from "../sharing/share-dialog";
import { Fact, LoadError, SectionHeading, useJobSettled } from "../w2/common";

function Block({ title, children, testId }: { title: string; children: ReactNode; testId: string }) {
  const id = `${testId}-title`;
  return (
    <section aria-labelledby={id} className="grid min-w-0 gap-3" data-testid={testId}>
      <h3 id={id} className="text-base font-semibold tracking-tight">
        {title}
      </h3>
      {children}
    </section>
  );
}

/** Plays per month as bars (an image with a summary) and the same numbers in a table behind a disclosure. */
export function JourneyTimeline({ journey }: { journey: Journey }) {
  const timeline = journey.timeline;
  if (timeline.length === 0) return null;
  const heights = timelineHeights(timeline);
  const ticks = yearTicks(timeline);
  const best = busiestMonth(timeline);
  const summary = `Plays per month from ${monthLabel(timeline[0].month)} to ${monthLabel(timeline[timeline.length - 1].month)}${best ? `; the most in ${monthLabel(best.month)} (${playsText(best.plays)})` : ""}.`;
  return (
    <div className="grid min-w-0 gap-2">
      <div role="img" aria-label={summary} className="flex h-32 min-w-0 items-end gap-px overflow-hidden rounded-xl border bg-card p-2" data-testid="timemachine-journey-chart">
        {heights.map((h, i) => (
          <div key={timeline[i].month} className="min-w-px flex-1 rounded-t-sm bg-primary/80" style={{ height: `${Math.max(h * 100, timeline[i].plays > 0 ? 3 : 0)}%` }} />
        ))}
      </div>
      <div className="relative h-4 min-w-0 text-[0.7rem] text-muted-foreground" aria-hidden>
        {ticks
          .filter((_, i) => ticks.length <= 12 || i % Math.ceil(ticks.length / 12) === 0)
          .map((t) => (
            <span key={t.index} className="absolute" style={{ left: `${(t.index / timeline.length) * 100}%` }}>
              {t.year}
            </span>
          ))}
      </div>
      {journey.timeline_truncated && <p className="text-xs text-muted-foreground">Only the last 40 years are shown.</p>}
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">Plays per month as a table</summary>
        <div className="mt-2 max-h-72 overflow-auto rounded-lg border" role="region" aria-label={`Plays of ${journey.artist.name} per month`} tabIndex={0}>
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Plays of {journey.artist.name} per month</caption>
            <thead>
              <tr className="border-b">
                <th scope="col" className="px-3 py-1.5 font-medium">
                  Month
                </th>
                <th scope="col" className="px-3 py-1.5 text-right font-medium">
                  Plays
                </th>
                <th scope="col" className="px-3 py-1.5 text-right font-medium">
                  Recordings
                </th>
              </tr>
            </thead>
            <tbody>
              {timeline
                .filter((m) => m.plays > 0)
                .map((m) => (
                  <tr key={m.month} className="border-b last:border-0">
                    <th scope="row" className="px-3 py-1 font-normal">
                      {monthLabel(m.month)}
                    </th>
                    <td className="px-3 py-1 text-right tabular-nums">{m.plays.toLocaleString("en-US")}</td>
                    <td className="px-3 py-1 text-right tabular-nums">{m.recordings.toLocaleString("en-US")}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

function ModeSoundtrack({ journey, mode, label }: { journey: Journey; mode: JourneyMode; label: string }) {
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [made, setMade] = useState<JourneyMix | null>(null);
  const name = `${journey.artist.name}: ${label}`.slice(0, 120);
  const show = (mix: JourneyMix) => {
    setMade(mix);
    void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
  };
  const generate = useMutation({
    mutationFn: () => journeyMixApi.generate(journey.artist.id, mode, name),
    onSuccess: (answer) => {
      if ("job" in answer) setJobId(answer.job.id);
      else show(answer);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make the soundtrack.")),
  });
  const job = useJobSettled(jobId, (settled) => {
    setJobId(null);
    const mixId = typeof settled.result?.mix_id === "string" ? settled.result.mix_id : null;
    if (settled.status !== "completed" || !mixId) {
      toast.error(settled.error || "Couldn’t make the soundtrack.");
      return;
    }
    void journeyMixApi.get(mixId).then(show, (e) => toast.error(errorMessage(e, "Couldn’t load the soundtrack.")));
  });
  if (made) {
    return (
      <div className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="timemachine-journey-mix">
        <p className="text-sm font-medium">{made.mix.name}</p>
        <ItemActions items={made.snapshot.items} label={made.mix.name} contextId={`mix:${made.mix.id}`} save={false} />
        <p className="text-xs text-muted-foreground">
          {countLabel(made.snapshot.total, "recording")}. Kept in your soundtracks
          {timeMachinePageBuilt("soundtracks") && (
            <>
              {" "}
              (
              <Link href="/time-machine/soundtracks" className="underline underline-offset-4">
                open Soundtracks
              </Link>
              )
            </>
          )}
          .
        </p>
      </div>
    );
  }
  const busy = generate.isPending || Boolean(jobId);
  return (
    <Button variant="outline" className="h-auto justify-start whitespace-normal py-2 text-left" onClick={() => generate.mutate()} disabled={busy} data-testid={`timemachine-journey-mode-${mode}`}>
      <span className="grid gap-0.5">
        <span className="font-medium">{busy ? `Making “${label}”…` : label}</span>
        <span className="text-xs font-normal text-muted-foreground">{jobId && job.data ? "Being made: this may take a moment." : JOURNEY_MODES.find((m) => m.mode === mode)?.description}</span>
      </span>
    </Button>
  );
}

function Eras({ artistId }: { artistId: string }) {
  const eras = useQuery({ queryKey: journeyErasKey, queryFn: erasApi.list, retry: false, staleTime: 5 * 60_000 });
  const found = eras.data ? erasOfArtist(eras.data.items, artistId) : [];
  if (found.length === 0) return null;
  const linked = timeMachinePageBuilt("eras");
  return (
    <Block title="Listening eras where they mattered" testId="timemachine-journey-eras">
      <ul className="grid gap-1">
        {found.map(({ era, share, plays }) => (
          <li key={era.id} className="text-sm">
            {linked ? (
              <Link href={`/time-machine/eras/${era.id}`} className="font-medium underline-offset-4 hover:underline">
                {era.title}
              </Link>
            ) : (
              <span className="font-medium">{era.title}</span>
            )}{" "}
            <span className="text-muted-foreground">
              ({formatDay(era.start_day)} to {formatDay(era.end_day)}): {playsText(plays)}, {Math.round(share * 1000) / 10}% of the era’s plays
              {era.status === "proposed" ? " · a proposed era" : ""}
            </span>
          </li>
        ))}
      </ul>
    </Block>
  );
}

export function JourneyView({ journey }: { journey: Journey }) {
  const quiet = quietPeriods(journey.timeline);
  const peak = journey.peak_quarter;
  const modes = JOURNEY_MODES.filter((m) => (journey.modes[m.mode]?.length ?? 0) > 0);
  const labels = journey.labels ?? {};
  const name = journey.artist.name;
  return (
    <div className="grid min-w-0 gap-8">
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Fact label="Plays">{journey.plays.toLocaleString("en-US")}</Fact>
        <Fact label="Listening time">{formatListening(journey.listened_ms)}</Fact>
        <Fact label="Recordings played">{journey.recordings.toLocaleString("en-US")}</Fact>
      </dl>
      <div className="grid gap-1 text-sm">
        {journey.first_known_listen && <p>{knownListenText("First known listen", journey.first_known_listen)}</p>}
        {journey.last_known_listen && <p>{knownListenText("Last known listen", journey.last_known_listen)}</p>}
      </div>

      <Block title="Plays over time" testId="timemachine-journey-timeline">
        <JourneyTimeline journey={journey} />
        {peak && (
          <p className="text-sm" data-testid="timemachine-journey-peak">
            Your busiest three months with them: {monthSpan(peak.start, peak.end)} ({playsText(peak.plays)}).
          </p>
        )}
        {quiet.length > 0 && (
          <div className="grid gap-1 text-sm" data-testid="timemachine-journey-quiet">
            <p className="font-medium">Quiet stretches and returns</p>
            <ul className="grid gap-0.5 text-muted-foreground">
              {quiet.map((q) => (
                <li key={q.start}>
                  No known plays from {monthSpan(q.start, q.end)} ({countLabel(q.months, "month")}); back in {monthLabel(q.back)}.
                </li>
              ))}
            </ul>
            <p className="text-xs text-muted-foreground">A quiet stretch can also be a time Sonara has no listening history for.</p>
          </div>
        )}
        {journey.years.some((y) => y.change) && (
          <ul className="grid gap-0.5 text-sm" aria-label="Year by year">
            {journey.years.map((y) => (
              <li key={y.year}>
                <span className="font-medium tabular-nums">{y.year}</span>: {playsText(y.plays)}
                {y.change && <span className="text-muted-foreground"> · {CHANGE_TEXT[y.change]}</span>}
              </li>
            ))}
          </ul>
        )}
      </Block>

      {journey.top_recordings.length > 0 && (
        <Block title="Your most played of theirs" testId="timemachine-journey-top">
          <ItemActions items={journey.top_recordings} label={`Your most played of ${name}`} contextId={`journey:${journey.artist.id}`} playlistName={`${name}: your most played`} />
          <ItemList items={journey.top_recordings} label={`Your most played of ${name}`} contextId={`journey:${journey.artist.id}`} numbering="index" />
        </Block>
      )}

      {journey.forgotten.length > 0 && (
        <Block title="Theirs you played a lot and not for a long time" testId="timemachine-journey-forgotten">
          <ItemActions items={journey.forgotten} label={`Forgotten recordings of ${name}`} contextId={`journey-forgotten:${journey.artist.id}`} save={false} />
          <ItemList items={journey.forgotten} label={`Forgotten recordings of ${name}`} contextId={`journey-forgotten:${journey.artist.id}`} numbering="index" />
        </Block>
      )}

      {modes.length > 0 && (
        <Block title="Make a soundtrack from this journey" testId="timemachine-journey-modes">
          <div className="grid gap-2 sm:grid-cols-2">
            {modes.map((m) => (
              <ModeSoundtrack key={m.mode} journey={journey} mode={m.mode} label={m.label} />
            ))}
          </div>
        </Block>
      )}

      {journey.top_albums.length > 0 && (
        <Block title="Albums" testId="timemachine-journey-albums">
          <ul className="grid gap-1">
            {journey.top_albums.map((a) => (
              <li key={a.id} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-3 text-sm">
                <span className="min-w-0">
                  <Link href={`/albums/${a.id}`} className="font-medium underline-offset-4 hover:underline">
                    {a.title}
                  </Link>
                  <span className="block truncate text-xs text-muted-foreground">
                    {releaseText(a.release)} · {knownListenText("First known listen", a.first_known_listen)}
                  </span>
                </span>
                <span className="tabular-nums text-muted-foreground">{playsText(a.plays)}</span>
              </li>
            ))}
          </ul>
        </Block>
      )}

      {(journey.release_chronology.length > 1 || journey.discovery_chronology.length > 1) && (
        <Block title="Their order and yours" testId="timemachine-journey-chronology">
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid content-start gap-1">
              <p className="text-sm font-medium">{labels.release_chronology ?? "When the artist released them"}</p>
              <ol className="grid list-decimal gap-0.5 pl-5 text-sm">
                {journey.release_chronology.map((a) => (
                  <li key={a.id}>
                    {a.title} <span className="text-muted-foreground">({releaseText(a.release)})</span>
                  </li>
                ))}
              </ol>
            </div>
            <div className="grid content-start gap-1">
              <p className="text-sm font-medium">{labels.discovery_chronology ?? "When you first listened (first known listen)"}</p>
              <ol className="grid list-decimal gap-0.5 pl-5 text-sm">
                {journey.discovery_chronology.map((a) => (
                  <li key={a.id}>
                    {a.title} <span className="text-muted-foreground">({formatDay(a.first_known_listen.day)})</span>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        </Block>
      )}

      <Eras artistId={journey.artist.id} />

      {journey.version_types.length > 0 && (
        <Block title="Versions you played" testId="timemachine-journey-versions">
          <ul className="flex flex-wrap gap-2">
            {journey.version_types.map((v) => (
              <li key={v.slug}>
                <ToneBadge tone="neutral">
                  {VERSION_TYPE_LABELS[v.slug as keyof typeof VERSION_TYPE_LABELS] ?? v.slug.replace(/_/g, " ")}: {playsText(v.plays)}
                </ToneBadge>
              </li>
            ))}
          </ul>
        </Block>
      )}

      {journey.releases_after_last_listen.length > 0 && (
        <Block title={labels.releases_after_last_listen ?? "Released after your last known listen"} testId="timemachine-journey-releases">
          <p className="text-xs text-muted-foreground">From Sonara Watch: you haven’t listened to these.</p>
          <ul className="grid gap-1">
            {journey.releases_after_last_listen.map((r) => (
              <li key={r.release_group_id} className="text-sm">
                {r.album_id ? (
                  <Link href={`/albums/${r.album_id}`} className="font-medium underline-offset-4 hover:underline">
                    {r.title}
                  </Link>
                ) : (
                  <span className="font-medium">{r.title}</span>
                )}{" "}
                <span className="text-muted-foreground">
                  ({[r.primary_type, r.date ? releaseText(r.date) : null].filter(Boolean).join(", ")})
                </span>
              </li>
            ))}
          </ul>
        </Block>
      )}
    </div>
  );
}

export function JourneyPage({ artistId }: { artistId: string }) {
  const journey = useQuery({ queryKey: journeyKeys.journey(artistId), queryFn: () => journeysApi.journey(artistId), retry: retryUnlessDisabled, staleTime: 10 * 60_000 });
  const name = journey.data?.artist.name;
  return (
    <div className="grid min-w-0 gap-6" data-testid="timemachine-journey">
      <SectionHeading
        title={name ? `Your history with ${name}` : "Your history with this artist"}
        description="As far as Sonara knows: the listening history it has, from plays in Sonara and the imports you chose."
        actions={
          <>
            {journey.data && journey.data.plays > 0 && <ShareButton subject={{ kind: "artist_journey", id: artistId }} name={`Your history with ${journey.data.artist.name}`} />}
            <Button variant="outline" asChild>
              <Link href={`/artists/${artistId}`}>
                <UserRound aria-hidden /> Artist page
              </Link>
            </Button>
          </>
        }
      />
      {journey.isPending ? (
        <LoadingRegion label="Loading your history with this artist">
          <ListSkeleton rows={5} />
        </LoadingRegion>
      ) : journey.isError ? (
        isApiError(journey.error) && journey.error.status === 404 ? (
          <EmptyState icon={UserRound} title="Artist not found" description="It may have been removed, or your library restrictions hide it." />
        ) : (
          <LoadError error={journey.error} title="Couldn’t load your history with this artist" onRetry={() => void journey.refetch()} />
        )
      ) : journey.data.plays === 0 ? (
        <EmptyState icon={Music} title={`No known plays of ${journey.data.artist.name}`} description="Sonara has no listening history with this artist yet: play them, or import your listening history." />
      ) : (
        <JourneyView journey={journey.data} />
      )}
    </div>
  );
}
