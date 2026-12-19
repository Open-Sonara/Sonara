"use client";

/**
 * Sonara Insights (Phase 43): what is behind a number: the recordings, to play or to make a playlist of; for data without
 * recordings (traffic, storage, jobs) the same number split another way. Opened from a mark or a total:
 *
 *     <BehindSheet behind={{ title: "FLAC", question: answer.query, drill: row.drill }} onClose={close} />
 */
import { ChevronLeft, ChevronRight, Play } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { countUnit, formatValue } from "@/lib/insights/chart";
import { both, nodeText } from "@/lib/insights/filters";
import type { DatasetInfo, FilterNode, InsightsItem, InsightsQuery, MetricInfo, Period } from "@/lib/insights/types";
import { useDataset, useInsightsItems, useInsightsQuery } from "@/lib/insights/use-insights";
import { notHere } from "@/lib/insights/w1/offline";
import { useOpener } from "@/lib/insights/w4/use-opener";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { playTracks } from "@/lib/library/play";
import { formatCount } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { ResultChart } from "../charts";
import { NotHere } from "../offline/answers-from";
import { PlaylistButton } from "../playlist-dialog";

const PAGE = 50;
/** Where older plays don't say any more what is asked of them. */
const SUMMARIZED = "Only newer plays are in this: of older ones only sums are kept, which don’t say this.";
/** The most tracks one request gives by id. */
const PLAYED = 200;

export interface Behind {
  /** What was chosen: "FLAC", "March 2026". */
  title: string;
  /** The whole question it was an answer to. */
  question: InsightsQuery;
  /** The filter of the mark; null: everything the question is about. */
  drill: FilterNode | null;
  /** What it was chosen in: "Space by format". */
  from?: string;
  /** Where the plays themselves are listed (the history). */
  plays?: string;
}

export function BehindSheet({ behind, onClose }: { behind: Behind; onClose: () => void }) {
  const dataset = useDataset(behind.question.dataset);
  const filters = both(behind.question.filters, behind.drill);
  const { names, waiting } = useFilterNames(dataset, filters);
  const back = useOpener();
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-lg" onCloseAutoFocus={back} data-testid="insights-behind">
        <SheetHeader className="pr-12">
          <SheetTitle className="break-words" dir="auto">
            {behind.title}
          </SheetTitle>
          <SheetDescription className="text-pretty">
            {behind.from && `${behind.from}. `}
            {filters && dataset ? nodeText(filters, dataset.fields, names, waiting ? "…" : undefined) : (dataset?.label ?? "")}
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-6">
          {dataset === undefined ? (
            <Loading />
          ) : dataset === null ? (
            <EmptyState title="This data isn’t there any more" description="It may have come from a module that was removed, or your permissions changed." />
          ) : dataset.has_items ? (
            <Recordings dataset={dataset} filters={filters} period={behind.question.period} name={behind.title} plays={behind.plays} />
          ) : (
            <Split dataset={dataset} question={behind.question} filters={filters} />
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function Loading() {
  return (
    <LoadingRegion label="Loading what is behind this">
      <ListSkeleton rows={6} />
    </LoadingRegion>
  );
}

/** What the list says beside each recording, for the measures the data knows: "15 plays, 39 min, 1 skip". Nothing of a kind isn't said. */
export function itemValues(item: Pick<InsightsItem, "values">, metrics: readonly MetricInfo[]): string {
  return Object.entries(item.values)
    .flatMap(([key, value]) => {
      const metric = metrics.find((m) => m.key === key);
      if (!metric || typeof value !== "number") return [];
      if (metric.unit !== "count") return formatValue(value, metric.unit);
      if (value === 0 || (key === "starts" && value === item.values.plays)) return [];
      const unit = countUnit(metric.unit, key);
      const label = metric.label.toLocaleLowerCase();
      return unit === metric.unit ? `${formatCount(value)} ${value === 1 ? label.replace(/s$/, "") : label}` : formatValue(value, unit);
    })
    .join(", ");
}

function Recordings({ dataset, filters, period, name, plays }: { dataset: DatasetInfo; filters: FilterNode | null; period?: Period; name: string; plays?: string }) {
  const [offset, setOffset] = useState(0);
  const top = useRef<HTMLParagraphElement>(null);
  const source = { dataset: dataset.key, ...(filters ? { filters } : {}), ...(period && !dataset.timeless ? { period } : {}) };
  const found = useInsightsItems({ ...source, limit: PAGE, offset });
  if (notHere(found)) return <NotHere />;
  if (found.isPending) return <Loading />;
  if (found.isError) return <ErrorState error={found.error} title="Couldn’t load the recordings" onRetry={() => void found.refetch()} />;
  const { items, total, hidden, summarized, next_offset: next } = found.data;
  if (items.length === 0 && offset === 0)
    return <EmptyState title="No recordings behind this" description={summarized ? SUMMARIZED : hidden > 0 ? `${formatCount(hidden)} can’t be shown to your account.` : "Nothing in these days matches."} />;
  const play = async (from?: InsightsItem) => {
    const ids = items.slice(from ? items.indexOf(from) : 0).flatMap((i) => i.track_id ?? []);
    try {
      const { items: tracks } = await tracksApi.byIds(ids.slice(0, PLAYED));
      if (tracks.length) playTracks(tracks, 0, { source: { kind: "insights" } });
      else toast.error("None of these are in your library.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t play this."));
    }
  };
  const go = (to: number) => {
    setOffset(to);
    top.current?.focus();
  };
  return (
    <div className="grid gap-4" aria-busy={found.isPlaceholderData || undefined}>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={() => void play()} disabled={!items.some((i) => i.track_id)}>
          <Play aria-hidden /> Play
        </Button>
        <PlaylistButton size="sm" source={{ items: source }} name={name} count={total} />
        {plays && (
          <Button asChild variant="outline" size="sm">
            <Link href={plays}>See the plays</Link>
          </Button>
        )}
      </div>
      <p ref={top} tabIndex={-1} className="text-sm text-muted-foreground outline-none" role="status">
        {items.length === 0 ? "Nothing more." : `${formatCount(offset + 1)} to ${formatCount(offset + items.length)}${total !== null ? ` of ${formatCount(total)} recordings` : ""}`}
        {hidden > 0 && ` (${formatCount(hidden)} more can’t be shown to your account)`}
      </p>
      {summarized && <p className="text-xs text-pretty text-muted-foreground">{SUMMARIZED}</p>}
      <ul className={cn("grid gap-0.5", found.isPlaceholderData && "opacity-60")} data-testid="behind-recordings">
        {items.map((item) => {
          const title = item.title ?? "Unknown title";
          const values = itemValues(item, dataset.metrics);
          return (
            <li key={item.key} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/50">
              <Artwork src={item.image} size={64} className="size-10" sizes="40px" />
              <div className="grid min-w-0 flex-1">
                {item.track_id ? (
                  <Link href={`/tracks/${item.track_id}`} className="truncate rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring" dir="auto" title={title}>
                    {title}
                  </Link>
                ) : (
                  <span className="truncate text-sm font-medium" dir="auto" title={title}>
                    {title}
                  </span>
                )}
                <span className="truncate text-xs text-muted-foreground" dir="auto">
                  {[item.artist ?? "Unknown artist", item.track_id ? null : "Not in your library"].filter(Boolean).join(" · ")}
                </span>
              </div>
              {values && <span className="max-w-[40%] shrink-0 text-right text-xs text-muted-foreground tabular-nums">{values}</span>}
              {item.track_id && (
                <Button variant="ghost" size="icon-sm" aria-label={`Play from ${title}`} onClick={() => void play(item)}>
                  <Play aria-hidden />
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {(offset > 0 || next !== null) && (
        <div className="flex gap-2">
          <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => go(Math.max(0, offset - PAGE))}>
            <ChevronLeft aria-hidden /> Earlier
          </Button>
          <Button variant="outline" size="sm" disabled={next === null} onClick={() => next !== null && go(next)}>
            Next <ChevronRight aria-hidden />
          </Button>
        </div>
      )}
    </div>
  );
}

/** Data without recordings: the same measures for what was chosen, by something else. */
function Split({ dataset, question, filters }: { dataset: DatasetInfo; question: InsightsQuery; filters: FilterNode | null }) {
  const used = new Set(question.dimensions ?? []);
  const options = dataset.dimensions.filter((d) => !used.has(d.key));
  const [by, setBy] = useState(options[0]?.key ?? "");
  const time = options.find((d) => d.key === by)?.kind === "time";
  const answer = useInsightsQuery(by ? { dataset: dataset.key, metrics: question.metrics, dimensions: [by], filters, period: question.period, limit: time ? 400 : 20, ...(time ? { sort: [{ by, direction: "asc" as const }] } : { other: true }) } : null);
  if (options.length === 0) return <EmptyState title="There is nothing more behind this" />;
  return (
    <div className="grid gap-4">
      <label className="flex items-center gap-2 text-sm">
        <span className="shrink-0">Split by</span>
        <SelectField aria-label="Split by" className="w-52" value={by} onValueChange={setBy} options={options.map((d) => ({ value: d.key, label: d.label }))} />
      </label>
      <ResultChart
        type={time && question.metrics.length === 1 ? "line" : "table"}
        result={answer.result ?? null}
        title={options.find((d) => d.key === by)?.label ?? ""}
        bare
        state={answer.state === "error" || answer.state === "too_heavy" ? { kind: "error", error: answer.error, onRetry: answer.retry } : !answer.result || answer.refreshing ? { kind: "loading" } : undefined}
      />
    </div>
  );
}
