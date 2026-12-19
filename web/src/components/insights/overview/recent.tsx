"use client";

/**
 * Sonara Insights (Phase 43), W1: what is playing in this browser, and the last plays that were recorded. Newly recorded
 * plays appear by themselves (`insights.updated`); the list always has the same number of rows, so nothing moves.
 */
import { Volume2 } from "lucide-react";
import Link from "next/link";
import { Artwork } from "@/components/player/artwork";
import { Skeleton } from "@/components/ui/skeleton";
import type { Period } from "@/lib/insights/types";
import { useDataset, useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys } from "@/lib/insights/w1/api";
import type { PlayedRecording } from "@/lib/insights/w1/types";
import { usePage } from "@/lib/insights/w1/use-page";
import { codeLabel, OUTCOMES, playTime } from "@/lib/insights/w1/words";
import { formatDay } from "@/lib/stats/stats";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { Answered, LINK, Section, TEXT_LINK } from "../listening/common";

const ROWS = 5;
const WEEK: Period = { preset: "last_7" };

function Row({ image, title, href, detail, when, live }: { image?: string | null; title: string; href: string | null; detail: string; when: string; live?: boolean }) {
  return (
    <li className="flex h-14 min-w-0 items-center gap-3 px-2">
      <Artwork src={image ?? null} size={64} className="size-10 shrink-0" sizes="40px" />
      <div className="grid min-w-0 flex-1">
        {href ? (
          <Link href={href} className={`truncate text-left text-sm font-medium ${LINK}`} dir="auto" title={title}>
            {title}
          </Link>
        ) : (
          <span className="truncate text-left text-sm font-medium" dir="auto" title={title}>
            {title}
          </span>
        )}
        <span className="truncate text-left text-xs text-muted-foreground" dir="auto">
          {detail}
        </span>
      </div>
      <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground tabular-nums">
        {live && <Volume2 className="size-3.5" aria-hidden />}
        {when}
      </span>
    </li>
  );
}

export function RecentPlays({ today }: { today: string }) {
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const dataset = useDataset("listening");
  const answer = usePage(listeningKeys.recent, (signal) => listeningApi.history({ period: WEEK }, "", null, signal, ROWS));
  const playing = usePlayerStore((s) => (s.isPlaying ? (selectCurrentEntry(s)?.track ?? null) : null));
  const when = (play: PlayedRecording) => (play.day === today ? playTime(play, zone) : `${formatDay(play.day, { year: false })}${play.time_precision === "day" ? "" : `, ${playTime(play, zone)}`}`);
  const how = (play: PlayedRecording) => [play.artist ?? "Unknown artist", play.outcome && play.outcome !== "completed" ? (codeLabel(dataset, "outcome", play.outcome) ?? OUTCOMES[play.outcome]) : null].filter(Boolean).join(" · ");
  return (
    <Section
      title="Last played"
      description="A play is listed once it ended or went on to the next song."
      testId="insights-recent"
      actions={
        <Link href="/insights/history" className={`text-sm ${TEXT_LINK}`}>
          Your history
        </Link>
      }
    >
      <Answered
        answer={answer}
        title="what you played last"
        placeholder={
          <div className="grid rounded-2xl border bg-card p-2">
            {Array.from({ length: ROWS }, (_, i) => (
              <div key={i} className="flex h-14 items-center px-2">
                <Skeleton className="h-10 w-full rounded-lg" />
              </div>
            ))}
          </div>
        }
      >
        {(data) => {
          const rows = data.items.slice(0, playing ? ROWS - 1 : ROWS);
          if (rows.length === 0 && !playing) return <p className="rounded-2xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">Nothing played in the last 7 days.</p>;
          return (
            <ol className="grid rounded-2xl border bg-card p-2" aria-label="Last plays">
              {playing && <Row image={playing.artwork_url} title={playing.title} href={`/tracks/${playing.id}`} detail={playing.artists.map((a) => a.name).join(", ")} when="Playing now" live />}
              {rows.map((play) => (
                <Row key={play.id} image={play.image} title={play.title} href={play.track_id ? `/tracks/${play.track_id}` : null} detail={how(play)} when={when(play)} />
              ))}
            </ol>
          );
        }}
      </Answered>
    </Section>
  );
}
