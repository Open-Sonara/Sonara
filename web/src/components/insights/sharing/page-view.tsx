"use client";

/**
 * Sonara Insights (Phase 43), W5: a report or a dashboard as the people of this server get it: its widgets with the numbers
 * they had then, without links into the owner's listening. The preview in the share dialog is the same view.
 */
import { ResultChart } from "@/components/insights/charts";
import type { ChartType } from "@/lib/insights/chart";
import type { SharedPage, SharedWidget } from "@/lib/insights/w5/types";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { SimpleMarkdown } from "../dashboards/simple-markdown";

const HEIGHTS = [200, 440, 680] as const;

const daysOf = ({ result }: SharedWidget) => (result ? (result.period.from === result.period.to ? formatDay(result.period.from) : `${formatDay(result.period.from)} to ${formatDay(result.period.to)}`) : null);

function Widget({ widget, level, weekStarts, time }: { widget: SharedWidget; level: 3 | 4; weekStarts?: string; /** The days it is about, where they aren't the same for all. */ time: string | null }) {
  const asTable = (widget.reasons?.length ?? 0) > 0;
  const Heading = `h${level}` as "h3";
  return (
    <div className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4">
      {widget.type === "text" ? (
        <>
          {widget.title && (
            <Heading className="text-sm font-semibold break-words" dir="auto">
              {widget.title}
            </Heading>
          )}
          <SimpleMarkdown text={widget.text ?? ""} />
        </>
      ) : (
        <ResultChart
          bare
          type={asTable ? "table" : (widget.type as ChartType)}
          result={widget.result}
          title={widget.title}
          headingLevel={level}
          height={HEIGHTS[Math.max(1, Math.min(3, widget.size?.h ?? 1)) - 1]}
          options={{ metric: widget.metric ?? undefined }}
          weekStarts={weekStarts}
        />
      )}
      {time && <p className="text-xs text-muted-foreground">{time}</p>}
      {widget.note && (
        <p className="text-sm text-pretty text-muted-foreground" dir="auto">
          {widget.note}
        </p>
      )}
      {widget.notes?.map((note) => (
        <p key={note} className="text-xs text-pretty text-muted-foreground">
          {note}
        </p>
      ))}
    </div>
  );
}

export function SharedPageView({ page, level = 2, weekStarts }: { page: SharedPage; level?: 2 | 3; weekStarts?: string }) {
  const widgets = new Map(page.widgets.map((w) => [w.id, w]));
  const Heading = `h${level}` as "h2";
  const sameTime = new Set(page.widgets.map(daysOf).filter(Boolean)).size < 2;
  return (
    <div className="@container grid min-w-0 gap-6" data-testid="shared-page">
      {page.sections.map((section, at) => {
        const shown = section.widgets.flatMap((id) => widgets.get(id) ?? []);
        if (shown.length === 0) return null;
        return (
          <section key={at} className="grid min-w-0 gap-3" aria-label={section.title || undefined}>
            {section.title && (
              <Heading className="text-base font-semibold break-words" dir="auto">
                {section.title}
              </Heading>
            )}
            <div className="grid min-w-0 grid-cols-1 gap-4 @2xl:grid-cols-4">
              {shown.map((w) => (
                <div key={w.id} className={cn("min-w-0", (w.size?.w ?? 2) >= 3 ? "@2xl:col-span-4" : (w.size?.w ?? 2) === 2 ? "@2xl:col-span-2" : "@2xl:col-span-1")} data-testid="shared-widget">
                  <Widget widget={w} level={(section.title ? level + 1 : level) as 3} weekStarts={weekStarts} time={sameTime ? null : daysOf(w)} />
                </div>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}
