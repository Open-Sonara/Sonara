"use client";

/**
 * Sonara Insights (Phase 43), W5: what a link shows (`SharedLinkPage`): a card, a report's charts or a profile. The public page
 * draws it, and the share dialog and the profile's preview draw the same thing, so nobody is shown something else than what
 * others get. It loads nothing: the pictures are in the answer, and the card's own picture is given to it.
 */
import type { ReactNode } from "react";
import { formatDay } from "@/lib/stats/stats";
import type { PublicStatistic, SharedLinkPage, SharedReport } from "@/lib/insights/w5/types";
import { cn } from "@/lib/utils";
import { SimpleMarkdown } from "../dashboards/simple-markdown";
import { CardPictureView } from "./card-picture";
import { CardText } from "./card-text";
import { OutsideChart } from "./outside-chart";

type Level = 2 | 3;

/** Two columns where there's room, each filled from the top: the parts are of very different heights. */
const COLUMNS = "min-w-0 gap-4 @2xl:columns-2 [&>*:last-child]:mb-0";

/** Whether the days a text names ("19 September to 17 December 2026") already say where the counting ends. */
export function saysDay(text: string, day: string): boolean {
  return text.includes(new Date(`${day}T12:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }));
}

/** The charts and texts of a report, in its order. */
export function ReportBlocks({ report, level = 2 }: { report: SharedReport; level?: Level }) {
  const Heading = `h${level}` as "h2";
  return (
    <div className="@container grid min-w-0 gap-8">
      {report.sections.map((section, at) => (
        <section key={at} className="grid min-w-0 gap-4" aria-label={section.title || undefined}>
          {section.title && (
            <Heading className="text-base font-semibold break-words" dir="auto">
              {section.title}
            </Heading>
          )}
          <div className={COLUMNS}>
            {section.blocks.map((block, n) => (
              <div key={n} className={cn("mb-4 min-w-0 break-inside-avoid", (block.text !== null || section.blocks.length === 1) && "[column-span:all]")} data-testid="shared-block">
                {block.chart ? (
                  <OutsideChart chart={block.chart} title={block.title} headingLevel={section.title ? ((level + 1) as 3) : level} />
                ) : (
                  <div className="grid gap-2">
                    {block.title && (
                      <p className="text-sm font-semibold break-words" dir="auto">
                        {block.title}
                      </p>
                    )}
                    <SimpleMarkdown text={block.text ?? ""} level={3} />
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

/** One statistic of a profile. `message` says why there is nothing: to visitors only that there isn't enough yet. */
export function StatisticCard({ statistic, level = 2 }: { statistic: PublicStatistic; level?: Level }) {
  const Heading = `h${level}` as "h2";
  const through = statistic.through && !saysDay(statistic.content?.period ?? "", statistic.through) && <p className="text-xs text-muted-foreground">Counted up to {formatDay(statistic.through)}.</p>;
  return (
    <article className="mb-4 min-w-0 break-inside-avoid rounded-2xl border bg-card p-5" data-testid={`profile-${statistic.key}`}>
      {statistic.content ? (
        <CardText content={statistic.content} pictures={statistic.pictures} heading={level} after={through} />
      ) : (
        <div className="grid gap-3">
          <Heading className="text-base font-semibold">{statistic.label}</Heading>
          {statistic.achievements.length > 0 ? (
            <ul className="grid gap-2">
              {statistic.achievements.map((one, at) => (
                <li key={at} className="flex flex-wrap items-baseline justify-between gap-x-4 text-sm">
                  <span className="font-medium">{one.title}</span>
                  <span className="text-muted-foreground">{one.reached}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">{statistic.message}</p>
          )}
        </div>
      )}
    </article>
  );
}

export function ProfileStatistics({ statistics, level = 2 }: { statistics: PublicStatistic[]; level?: Level }) {
  return (
    <div className="@container">
      <div className={COLUMNS}>
        {statistics.map((s) => (
          <StatisticCard key={s.key} statistic={s} level={level} />
        ))}
      </div>
    </div>
  );
}

/** What to call the page: "Top tracks", a report's title, "Listening statistics". */
export function linkPageTitle(page: SharedLinkPage): string {
  if (page.report) return page.report.title;
  if (page.card?.content) return page.card.content.heading;
  return page.kind === "profile" ? "Listening statistics" : "Shared card";
}

/** Below the title: whose it is (only when they show it) and what time it counts. */
export function linkPageAbout(page: SharedLinkPage): string {
  const name = page.name ?? page.profile?.name ?? null;
  const period = page.report?.period || page.card?.content?.period || "";
  return [name && `From ${name}`, period].filter(Boolean).join(" · ");
}

export function LinkPageBody({ page, picture, busy, problem, level = 2 }: { page: SharedLinkPage; picture: string | null; busy?: boolean; problem?: ReactNode; level?: Level }) {
  if (page.report) return <ReportBlocks report={page.report} level={level} />;
  if (page.profile) return page.profile.statistics.length > 0 ? <ProfileStatistics statistics={page.profile.statistics} level={level} /> : <p className="text-sm text-muted-foreground">There isn’t anything here yet.</p>;
  if (page.card?.content) return <CardPictureView src={picture} content={page.card.content} pictures={page.card.pictures} design={page.card.design} busy={busy} problem={problem} />;
  return <p className="text-sm text-muted-foreground">There isn’t enough to show here yet.</p>;
}
