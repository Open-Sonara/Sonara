"use client";

/**
 * Sonara Time Machine (Phase 41), W2: a Historical Rewind report: its name and period, how much of the period Sonara
 * covers and where the plays came from, Rewind's story of cards, the milestones card, and a comparison with another
 * report of the same period (Rewind's own report for a year, month or week, or a new generation of a saved one).
 */
import { useQuery } from "@tanstack/react-query";
import { History, ListMusic } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Story } from "@/components/rewind/story";
import { Button } from "@/components/ui/button";
import { EmptyState, ListSkeleton } from "@/components/ui/states";
import { PlayAsVisuals } from "@/components/visualizer/rewind/play-as-visuals";
import { rewindApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { storySlides } from "@/lib/rewind/rewind";
import { formatDay } from "@/lib/timemachine/format";
import { changeWords, compareHeadlines, headline, rewindOwnKey, sourcesText, type HistoricalReport } from "@/lib/timemachine/rewind";
import { formatDateTime } from "@/lib/utils/format";
import { CoverageNote } from "../shared/coverage-note";
import { LoadError } from "../w2/common";
import { MilestonesCard } from "./milestones-card";

/** Headline numbers of two reports side by side. */
export function HeadlineComparison({ before, after, beforeLabel, afterLabel, caption }: { before: HistoricalReport | Parameters<typeof headline>[0]; after: Parameters<typeof headline>[0]; beforeLabel: string; afterLabel: string; caption: string }) {
  const rows = compareHeadlines(headline(before), headline(after));
  return (
    <div className="overflow-x-auto rounded-xl border" role="region" aria-label={caption} tabIndex={0} data-testid="timemachine-rewind-comparison">
      <table className="w-full text-left text-sm">
        <caption className="px-3 pt-2 text-left text-sm font-medium">{caption}</caption>
        <thead>
          <tr className="border-b">
            <th scope="col" className="px-3 py-1.5 font-medium">
              <span className="sr-only">Number</span>
            </th>
            <th scope="col" className="px-3 py-1.5 text-right font-medium">
              {beforeLabel}
            </th>
            <th scope="col" className="px-3 py-1.5 text-right font-medium">
              {afterLabel}
            </th>
            <th scope="col" className="px-3 py-1.5 text-right font-medium">
              Change
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} className="border-b last:border-0">
              <th scope="row" className="px-3 py-1 font-normal">
                {r.label}
              </th>
              <td className="px-3 py-1 text-right tabular-nums">{r.before.toLocaleString("en-US")}</td>
              <td className="px-3 py-1 text-right tabular-nums">{r.after.toLocaleString("en-US")}</td>
              <td className="px-3 py-1 text-right tabular-nums">{changeWords(r.change)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Rewind's own report of the same period (a year, a month or a week), compared on its headline numbers. */
function RewindOwn({ report }: { report: HistoricalReport }) {
  const key = rewindOwnKey(report.historical?.period.spec);
  const [open, setOpen] = useState(false);
  const own = useQuery({ queryKey: queryKeys.rewindReport(key ?? ""), queryFn: () => rewindApi.report(key as string), enabled: open && Boolean(key), retry: false });
  if (!key) return null;
  return (
    <div className="grid min-w-0 gap-2" data-testid="timemachine-rewind-own">
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
          {open ? "Hide the comparison" : "Compare with Rewind’s own report"}
        </Button>
        <Button variant="ghost" asChild>
          <Link href={`/rewind/${key}`}>Open Rewind’s own report</Link>
        </Button>
      </div>
      {open &&
        (own.isPending ? (
          <ListSkeleton rows={2} />
        ) : own.isError ? (
          <LoadError error={own.error} title="Couldn’t load Rewind’s own report" />
        ) : (
          <>
            <HeadlineComparison before={own.data} after={report} beforeLabel="Rewind" afterLabel="This report" caption="This report and Rewind’s own for the same period" />
            <p className="text-xs text-muted-foreground">They can differ: Rewind reads the imported history you chose for Rewind, Time Machine the imported history you chose for Time Machine{own.data.generated_at ? `; Rewind’s was made ${formatDateTime(own.data.generated_at)}` : ""}.</p>
          </>
        ))}
    </div>
  );
}

export function ReportView({ report }: { report: HistoricalReport }) {
  const h = report.historical;
  const slides = report.available ? storySlides(report as Parameters<typeof storySlides>[0]) : [];
  const sources = sourcesText(h?.sources);
  const title = h?.title ?? "Historical Rewind";
  return (
    <div className="grid min-w-0 gap-4" data-testid="timemachine-rewind-report">
      <div className="grid gap-1">
        <p className="text-sm text-muted-foreground">
          {formatDay(report.period.first_day, "long")} to {formatDay(report.period.last_day, "long")}
          {h?.tz ? ` (${h.tz})` : ""}
        </p>
        {sources && <p className="text-sm text-muted-foreground">Where the plays came from: {sources}.</p>}
      </div>
      {report.stale && (
        <p className="flex items-start gap-2 rounded-xl border bg-card p-3 text-sm" role="status" data-testid="timemachine-rewind-stale">
          <History className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          Imported listening history changed some of this period’s days after this report was saved, so it may not include all of it. Generate it again to see the difference.
        </p>
      )}
      {report.counted_before && !report.stale && (
        <p className="flex items-start gap-2 rounded-xl border bg-card p-3 text-sm" role="status" data-testid="timemachine-rewind-counted-before">
          <History className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          Counted before Sonara {report.counted_before}, which counts some things differently. Generate it again to see the difference.
        </p>
      )}
      <CoverageNote coverage={h?.coverage} variant="expanded" label={h?.period.label} />
      {report.recounting ? (
        <EmptyState icon={ListMusic} title="Being counted again" description="You deleted listening this Rewind was counted from. It’s counted again from what’s left; look back in a few minutes." />
      ) : !report.available ? (
        <EmptyState icon={ListMusic} title="Not enough listening in this period" description="A Rewind needs at least five plays in the period, as far as Sonara knows." />
      ) : (
        <>
          {slides.length > 0 && <Story slides={slides} report={report} title={title} extra={<PlayAsVisuals title={title} report={report} slides={slides} cardReport={report} />} />}
          <MilestonesCard report={report} />
        </>
      )}
      <RewindOwn report={report} />
    </div>
  );
}
