"use client";

/**
 * Sonara Insights (Phase 43): what every page says when it can't show numbers (off, nothing played yet, loading, too much to
 * count, an error) and what it says next to them (how much is known, warnings, how they compare).
 */
import { ArrowDownRight, ArrowUpRight, ChartNoAxesColumn, Info, PowerOff } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { INSIGHTS_SETTINGS } from "@/lib/insights/nav";
import type { InsightsResult, InsightsStatus, ResultColumn, ResultValue } from "@/lib/insights/types";
import { NOT_HERE } from "@/lib/insights/w1/offline";
import { type InsightsAnswer, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";
import { NotHere } from "./offline/answers-from";

const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

// --- instead of a page --------------------------------------------------------------------------------------------------

/** Insights is off: for everyone (an administrator can change that), or because the person turned it off. */
export function InsightsOff({ by }: { by: "server" | "person" }) {
  const save = useSaveInsightsPreferences();
  const own = by === "person";
  return (
    <EmptyState
      icon={PowerOff}
      title={own ? "You turned Insights off" : "Insights is turned off on this server"}
      description={own ? "Your plays are still recorded, so nothing is missing when you turn it on again." : "An administrator can turn it on again. Your plays are still recorded, and the Statistics page works as before."}
      action={
        <div className="flex flex-wrap justify-center gap-2">
          {own && (
            <Button
              onClick={() => save.mutate({ enabled: true }, { onError: (error) => toast.error(errorMessage(error, "Couldn’t turn it on.")) })}
              disabled={save.isPending}
              data-testid="insights-turn-on"
            >
              {save.isPending ? "Turning on…" : "Turn Insights on"}
            </Button>
          )}
          <Button asChild variant="outline">
            <Link href="/stats">Open Statistics</Link>
          </Button>
        </div>
      }
      className="mt-2"
    />
  );
}

/** Instead of the center for people without `library.stream`. */
export function InsightsAccessNeeded() {
  return (
    <EmptyState
      icon={ChartNoAxesColumn}
      title="Insights isn’t available for your account"
      description="Insights needs the library.stream permission. Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

/** Instead of a page whose permission somebody doesn't hold (they followed a link). */
export function PageAccessNeeded({ permission }: { permission: string }) {
  return <EmptyState icon={ChartNoAxesColumn} title="You can’t open this page" description={`It needs the ${permission} permission. Ask an administrator to add it to your role.`} />;
}

/** Nothing was ever played. */
export function NoHistory({ status }: { status: Pick<InsightsStatus, "recording"> }) {
  return (
    <EmptyState
      icon={ChartNoAxesColumn}
      title="Nothing played yet"
      description={status.recording ? "Play some music and your numbers start here." : "Your listening history is off, so plays aren’t recorded."}
      action={
        status.recording ? undefined : (
          <Button asChild variant="outline">
            <Link href="/settings/privacy">Open privacy settings</Link>
          </Button>
        )
      }
    />
  );
}

/** Said above a page while the person's history is off: the numbers stop where it was turned off. */
export function RecordingOff() {
  return (
    <Note testId="insights-recording-off">
      Your listening history is off, so new plays aren’t recorded.{" "}
      <Link href="/settings/privacy" className={LINK}>
        Change this in Privacy
      </Link>
    </Note>
  );
}

export function Note({ children, testId, className }: { children: ReactNode; testId?: string; className?: string }) {
  return (
    <div className={cn("flex items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm", className)} role="note" data-testid={testId}>
      <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="min-w-0 text-pretty">{children}</div>
    </div>
  );
}

// --- around an answer ----------------------------------------------------------------------------------------------------

/**
 * Draws an answer once it's there, and says what is going on until then. While another period loads, the old numbers stay,
 * dimmed and marked busy.
 */
export function AnswerBody<M extends string, D extends string>({
  answer,
  title,
  rows = 4,
  children,
}: {
  answer: InsightsAnswer<M, D>;
  /** What it is, for its messages: "your listening time". */
  title: string;
  /** How tall the placeholder is. */
  rows?: number;
  children: (result: InsightsResult<M, D>) => ReactNode;
}) {
  if (answer.state === "idle" || answer.state === "loading")
    return (
      <LoadingRegion label={`Loading ${title}`}>
        <ListSkeleton rows={rows} />
      </LoadingRegion>
    );
  if (answer.state === "counting")
    return (
      <div role="status" data-testid="insights-counting">
        <EmptyState icon={ChartNoAxesColumn} title="Counting in the background" description="This can take a few minutes. You can leave the page: the same question finds its answer later." />
      </div>
    );
  if (answer.state === "too_heavy")
    return (
      <div data-testid="insights-too-heavy">
        <EmptyState
          icon={ChartNoAxesColumn}
          title="This takes too long to count while you wait"
          description={answer.canQueue ? "Choose a shorter period or fewer filters, or have it counted in the background." : "Choose a shorter period or fewer filters."}
          action={
            answer.canQueue ? (
              <Button variant="outline" onClick={answer.countInBackground}>
                Count in the background
              </Button>
            ) : undefined
          }
        />
      </div>
    );
  if (answer.error === NOT_HERE) return <NotHere />;
  if (answer.state === "off" || !answer.result) return <ErrorState error={answer.error} title={`Couldn’t load ${title}`} onRetry={answer.retry} />;
  return (
    <div aria-busy={answer.refreshing || undefined} className={cn("grid min-w-0 content-start gap-3 transition-opacity motion-reduce:transition-none", answer.refreshing && "opacity-60")}>
      {children(answer.result)}
    </div>
  );
}

/** How much is known ("Listening time is known for 1,200 of 1,500 starts"), and what else there is to say. */
export function AnswerNotes({ result, except = [] }: { result: InsightsResult; except?: readonly string[] }) {
  const label = (key: string) => result.columns.find((c) => c.key === key)?.label ?? key;
  const amount = ({ known, total, of }: InsightsResult["coverage"][number]) =>
    of === "bytes" ? `${formatBytes(known)} of ${formatBytes(total)}` : `${formatCount(known)} of ${formatCount(total)} ${of}`;
  const notes = [
    ...result.warnings.filter((w) => !except.includes(w.code)).map((w) => ({ key: w.code, text: w.message })),
    ...result.coverage.map((c) => ({
      key: `coverage-${c.key}`,
      text: `${label(c.key)} is known for ${amount(c)}${c.since ? `, recorded since ${formatDay(c.since)}` : ""}.`,
    })),
  ];
  if (notes.length === 0) return null;
  return (
    <ul className="grid gap-1 text-xs text-muted-foreground" aria-label="About these numbers" data-testid="insights-notes">
      {notes.map((n) => (
        <li key={n.key} className="flex items-start gap-1.5">
          <Info className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="text-pretty">{n.text}</span>
        </li>
      ))}
    </ul>
  );
}

/** Beside a list of recordings that is shorter than its number (`InsightsItems.summarized`). */
export const OLDER_SUMMARIZED = "Older plays were summarized, so what was played then isn’t in this list.";

/**
 * What became of a number since the earlier period: "12 % more", "3 fewer", "New". Nothing while the question doesn't
 * compare. `write` puts the difference into words (a percentage needs enough plays in both periods).
 */
export function changeText(value: ResultValue, write: (value: number) => string): string | null {
  if (value.previous === undefined) return null;
  if (value.value === null || value.previous === null) return "Not known before";
  if (value.change === 0) return "The same as before";
  if (value.new) return "Nothing before";
  if (value.change === null || value.change === undefined) return null;
  const more = value.change > 0 ? "more" : "less";
  if (typeof value.percent === "number") {
    const percent = Math.abs(Math.round(value.percent));
    return percent === 0 ? `Less than 1 % ${more}` : `${formatCount(percent)} % ${more}`;
  }
  return `${write(Math.abs(value.change))} ${more}`;
}

export function Change({ value, write }: { value: ResultValue; write: (value: number) => string }) {
  const text = changeText(value, write);
  if (!text) return null;
  const Icon = (value.change ?? 0) > 0 ? ArrowUpRight : (value.change ?? 0) < 0 ? ArrowDownRight : null;
  return (
    <span className="inline-flex items-center gap-1">
      {Icon && <Icon className="size-3.5" aria-hidden />}
      {text}
      {typeof value.previous === "number" && <span>({write(value.previous)} before)</span>}
    </span>
  );
}

export function columnOf(result: InsightsResult, key: string): ResultColumn | undefined {
  return result.columns.find((c) => c.key === key);
}

/** For pages that offer something only Settings can turn on. */
export function SettingsLink({ children }: { children: ReactNode }) {
  return (
    <Link href={INSIGHTS_SETTINGS} className={LINK}>
      {children}
    </Link>
  );
}
