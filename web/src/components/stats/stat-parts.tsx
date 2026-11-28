"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { usePlayAlbum } from "@/components/library/cards";
import { Artwork } from "@/components/player/artwork";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { HistoryBucket, StatsHistory } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";
import { bucketLabel, expectedKeys, formatCount, formatDay, formatHourRange, formatListening, formatMonthKey, weekdayName, zeroFill } from "@/lib/stats/stats";
import type { BarDatum } from "./bar-chart";

/** A labelled figure: "Listening time · 12 h 5 min". */
export function StatTile({ label, value, detail, testId }: { label: string; value: ReactNode; detail?: ReactNode; testId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4" data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <p className="text-xl font-semibold leading-tight tracking-tight tabular-nums break-words md:text-2xl">{value}</p>
      {detail && <p className="text-xs text-muted-foreground text-pretty">{detail}</p>}
    </div>
  );
}

export function StatSection({ title, description, children, actions, testId }: { title: string; description?: string; children: ReactNode; actions?: ReactNode; testId?: string }) {
  return (
    <section className="grid min-w-0 content-start gap-3" aria-label={title} data-testid={testId}>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid gap-0.5">
          <h2 className="text-base font-semibold tracking-tight">{title}</h2>
          {description && <p className="text-xs text-muted-foreground">{description}</p>}
        </div>
        {actions}
      </div>
      {children}
    </section>
  );
}

/** "12 plays · 40 min" */
export function playsAndTime(plays: number, ms: number): string {
  return `${formatCount(plays)} play${plays === 1 ? "" : "s"} · ${formatListening(ms)}`;
}

/** History buckets as chart data, zero-filled, with axis and tooltip labels. */
export function chartData(history: StatsHistory | undefined, bucket: HistoryBucket): BarDatum[] {
  if (!history) return [];
  const multiYear = bucket === "month" && new Set(history.items.map((i) => i.key.slice(0, 4))).size > 1;
  return zeroFill(history.items, expectedKeys(bucket)).map((item) => ({
    key: item.key,
    label: bucketLabel(bucket, item.key, { monthYear: multiYear }),
    longLabel:
      bucket === "hour"
        ? formatHourRange(Number(item.key), "en-US")
        : bucket === "weekday"
          ? weekdayName(Number(item.key))
          : bucket === "day"
            ? formatDay(item.key)
            : bucket === "month"
              ? `${formatMonthKey(item.key, "long")} ${item.key.slice(0, 4)}`
              : item.key,
    listening_ms: item.listening_ms,
    plays: item.plays,
  }));
}

/** A row in a ranked list: rank, artwork, name (linked), meta, and a play button. */
export function RankedRow({
  rank,
  href,
  title,
  subtitle,
  meta,
  artwork,
  round = false,
  onPlay,
  playLabel,
}: {
  rank: number;
  href: string;
  title: string;
  subtitle?: string;
  meta: string;
  artwork?: string | null;
  round?: boolean;
  onPlay?: () => Promise<void> | void;
  playLabel?: string;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <li className="group flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
      <span className="w-5 shrink-0 text-right font-mono text-xs tabular-nums text-muted-foreground">{rank}</span>
      {artwork !== undefined && <Artwork src={artwork} size={64} className="size-10 shrink-0" rounded={round ? "rounded-full" : "rounded-md"} sizes="40px" />}
      <div className="grid min-w-0 flex-1">
        <Link href={href} className="truncate rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          {title}
        </Link>
        {subtitle && <span className="truncate text-xs text-muted-foreground">{subtitle}</span>}
      </div>
      <span className="hidden shrink-0 text-right text-xs tabular-nums text-muted-foreground sm:inline">{meta}</span>
      {onPlay && (
        <button
          type="button"
          aria-label={playLabel ?? `Play ${title}`}
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            try {
              await onPlay();
            } finally {
              setBusy(false);
            }
          }}
          className={cn(
            "grid size-8 shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
          )}
        >
          <Play className="size-4" fill="currentColor" aria-hidden />
        </button>
      )}
    </li>
  );
}

/** Play an album, an artist's tracks or a genre's tracks from a statistics list. */
export function useStatPlayers() {
  const queryClient = useQueryClient();
  const playAlbum = usePlayAlbum();
  const playFiltered = async (filter: { artist_id?: string; genre_id?: string }, context: { type: string; id: string }, shuffle: boolean) => {
    try {
      const page = await queryClient.fetchQuery({
        queryKey: ["statistics", "play", filter],
        queryFn: () => tracksApi.list({ ...filter, limit: 200, sort: "title" }),
        staleTime: 60_000,
      });
      if (page.items.length === 0) {
        toast.info("Nothing to play here.");
        return;
      }
      playTracks(page.items, 0, { context, shuffle });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t start playback."));
    }
  };
  return {
    album: (id: string) => playAlbum(id),
    artist: (id: string) => playFiltered({ artist_id: id }, { type: "artist", id }, true),
    genre: (id: string) => playFiltered({ genre_id: id }, { type: "genre", id }, true),
  };
}
