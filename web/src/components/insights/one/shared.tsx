"use client";

/** Sonara Insights (Phase 43, 58.11 to 58.13): what the pages about one artist, album and track share. */
import { Library } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import type { InsightsResult, Period } from "@/lib/insights/types";
import { oneHref } from "@/lib/insights/w2/links";
import type { Figure, Moment, Peak, RecordingName, Streak } from "@/lib/insights/w2/types";
import { agoText, daysText, plural, playsAndTime } from "@/lib/insights/w2/words";
import { formatDay } from "@/lib/stats/stats";
import { Segmented } from "@/components/settings/storage/storage-parts";
import type { ViewDefaults } from "../use-view";
import { BackLink, Chart, type Fact, Quiet, TextLink, useBehind, useOpenMark } from "../w2/parts";
import { useAddress } from "../w2/use-address";

/** These pages are about everything that is known, unless their address says which days. */
export const ALL_TIME: ViewDefaults = { period: { preset: "lifetime" } };

/** What it is, where it came from and where else it is. */
export function OneHeader({ back, image, round, title, detail, library, libraryLabel = "Open in the library", actions }: { back: { href: string; label: string }; image: string | null; round?: boolean; title: string; detail?: ReactNode; library: string | null; libraryLabel?: string; actions?: ReactNode }) {
  return (
    <header className="grid min-w-0 gap-4">
      <BackLink href={back.href}>{back.label}</BackLink>
      <div className="flex min-w-0 flex-wrap items-center gap-x-5 gap-y-3">
        <Artwork src={image} size={256} sizes="80px" className="size-20 shrink-0" rounded={round ? "rounded-full" : "rounded-xl"} />
        <div className="grid min-w-0 flex-1 basis-56 gap-1">
          <h2 className="text-xl font-semibold tracking-tight break-words" dir="auto">
            {title}
          </h2>
          {detail && <div className="text-sm break-words text-muted-foreground">{detail}</div>}
        </div>
        <div className="flex flex-wrap gap-2">
          {library && (
            <Button asChild variant="outline" size="sm">
              <Link href={library}>
                <Library aria-hidden /> {libraryLabel}
              </Link>
            </Button>
          )}
          {actions}
        </div>
      </div>
    </header>
  );
}

const MEASURES = ["plays", "listened_ms"] as const;
const MEASURE_LABELS: Record<(typeof MEASURES)[number], string> = { plays: "Plays", listened_ms: "Listening time" };
const STEPS: Record<string, string> = { day: "day", week: "week", month: "month", quarter: "quarter", year: "year" };

/** When it was played: plays or time per day, week, month or year. A bar opens what was played in it. */
export function Activity({ result, steps, about }: { result: InsightsResult; steps: string; about: string }) {
  const address = useAddress();
  const measure = address.one("show", MEASURES);
  const open = useOpenMark(result, about);
  const played = result.rows.some((r) => Number(r.values.plays?.value ?? 0) > 0);
  if (!played) return <Quiet>Nothing of it was played in these days.</Quiet>;
  return (
    <Chart
      type="column"
      result={result}
      options={{ metric: measure }}
      title={`${MEASURE_LABELS[measure]} by ${STEPS[steps] ?? "step"}`}
      height={220}
      headingLevel={3}
      onSelect={open}
      actions={<Segmented label="Measure" value={measure} options={MEASURES.map((m) => ({ value: m, label: m === "plays" ? "Plays" : "Time" }))} onChange={(next) => address.set({ show: next === "plays" ? null : next })} />}
    />
  );
}

/** The name of a recording, leading to its page here. */
export function RecordingLink({ recording, period }: { recording: RecordingName; period?: Period | null }) {
  return (
    <TextLink href={oneHref("track", recording.track_id ?? recording.key, period ?? null)} className="break-words">
      <bdi>{recording.title}</bdi>
    </TextLink>
  );
}

/** First and last listen, the busiest quarter, the longest run of days: about everything that is known. */
export function lifeFacts({ first, last, peak, streak, named, choosePeriod }: { first: Moment | null; last: Moment | null; peak: Peak | null; streak: Streak | null; named: boolean; choosePeriod: (period: Period) => void }): Fact[] {
  const moment = (m: Moment) => ({
    value: (
      <>
        {formatDay(m.day)} <span className="font-normal whitespace-nowrap text-muted-foreground">({agoText(m.days_ago)})</span>
      </>
    ),
    note: named ? (
      <>
        With <RecordingLink recording={m.recording} />
        {m.time_precision === "day" ? ". Only the day is known." : ""}
      </>
    ) : m.time_precision === "day" ? (
      "Only the day is known."
    ) : undefined,
  });
  return [
    ...(first ? [{ key: "first_listen", label: "First listen", term: "first_listen", ...moment(first) }] : []),
    ...(last ? [{ key: "last_listen", label: "Last listen", ...moment(last) }] : []),
    ...(peak
      ? [
          {
            key: "peak",
            label: "Most plays in a quarter",
            term: "peak",
            value: (
              <button type="button" onClick={() => choosePeriod(peak.period)} className="min-h-6 cursor-pointer rounded-sm text-right font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
                {peak.label}
              </button>
            ),
            note: playsAndTime(peak.plays, peak.listened_ms),
          },
        ]
      : []),
    ...(streak && streak.days > 1
      ? [{ key: "streak", label: "Longest run of days", term: "days_in_a_row", value: plural(streak.days, "day"), note: `${daysText(streak.from, streak.to)}. Played on ${plural(streak.active_days, "day")} in all.` }]
      : []),
  ];
}

/** Opens the recordings a figure is about. Numbers that name a question of their own use it; null ones open nothing. */
export function useOpenFigure(about: string): (figure: Figure) => (() => void) | undefined {
  const behind = useBehind();
  return (figure) => (figure.question ? () => behind.question(figure.label, figure.question!, about) : undefined);
}
