"use client";

/**
 * Sonara Insights (Phase 43), W1: listening sessions (58.8, `/insights/listening/sessions`): plays with no longer break
 * between them than somebody's own limit. Up to four can be chosen and put side by side.
 */
import { Headphones } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { EmptyState } from "@/components/ui/states";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys, MOST_COMPARED, type PageAsk } from "@/lib/insights/w1/api";
import type { ListeningSession, SessionOrder, SessionsAnswer } from "@/lib/insights/w1/types";
import { askOf, usePages } from "@/lib/insights/w1/use-page";
import { plays } from "@/lib/insights/w1/words";
import { daysText } from "@/lib/insights/w4/periods";
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { Answered, BackLink, MoreRows, SmallPrint, warningTexts } from "../listening/common";
import { useAddress, useAddressChoice } from "../listening/use-address";
import { NoHistory } from "../parts";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { SessionList } from "./session-list";

const ORDERS: readonly SessionOrder[] = ["newest", "longest", "most_music", "most_plays"];
const ORDER_NAMES: Record<SessionOrder, string> = { newest: "Newest first", longest: "Longest", most_music: "Most music", most_plays: "Most plays" };

export function useSessions(ask: PageAsk | null, order: SessionOrder) {
  const asked = ask && { period: ask.period, filters: ask.filters };
  return usePages(listeningKeys.sessions(asked, order), asked && ((cursor, signal) => listeningApi.sessions(asked, order, cursor, signal)));
}

/** "29 sessions, 19 min on average, the longest 43 min." */
export function sessionsText(totals: NonNullable<SessionsAnswer["totals"]>): string {
  const parts = [`${formatCount(totals.sessions)} ${totals.sessions === 1 ? "session" : "sessions"}`];
  if (totals.average_length_ms !== null) parts.push(`${formatListening(totals.average_length_ms)} on average`);
  if (totals.longest_ms !== null && totals.sessions > 1) parts.push(`the longest ${formatListening(totals.longest_ms)}`);
  return `${parts.join(", ")}. ${plays(totals.plays)} and ${formatListening(totals.listened_ms)} of music in them.`;
}

export function SessionsPage() {
  const view = useInsightsView("sessions");
  const status = useInsightsStatus().data;
  const search = keepPeriod(useSearchParams());
  const { params, change } = useAddress();
  const [order, setOrder] = useAddressChoice("order", ORDERS, "newest");
  const answer = useSessions(askOf(view), order);
  const items = answer.pages.flatMap((p) => p.items);
  const chosen = params.getAll("chosen").flatMap((v) => v.split(",")).filter(Boolean).slice(0, MOST_COMPARED);
  const choose = (ids: string[]) => change({ chosen: ids.length ? ids.join(",") : null });
  const toggle = (s: ListeningSession) => choose(chosen.includes(s.id) ? chosen.filter((id) => id !== s.id) : [...chosen, s.id]);
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-6" data-testid="sessions-page">
      <BackLink href={`/insights/listening${search}`}>Listening</BackLink>
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Sessions</h2>
        <p className="max-w-prose text-sm text-pretty text-muted-foreground">
          Plays with short breaks between them. A longer break starts a new session
          {items[0] ? `: more than ${items[0].gap_min} minutes, which you can change in Insights’ settings.` : "."}
        </p>
      </div>
      <InsightsToolbar view={view} labels={answer.data?.labels} compare={false} />
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-3">
        <div className="grid min-w-0 gap-0.5">
          <p className="text-sm font-medium" data-testid="insights-period-name">
            {answer.data?.period.label ?? " "}
          </p>
          <p className="text-xs text-pretty text-muted-foreground">{answer.data ? `${daysText(answer.data.period.from, answer.data.period.to)}. ${answer.data.totals?.sessions ? sessionsText(answer.data.totals) : ""}` : " "}</p>
        </div>
        <SelectField aria-label="Order of the sessions" className="h-9 w-40" value={order} onValueChange={setOrder} options={ORDERS.map((o) => ({ value: o, label: ORDER_NAMES[o] }))} />
      </div>
      <Answered answer={answer} title="your sessions" rows={6}>
        {(first) =>
          items.length === 0 ? (
            <EmptyState
              icon={Headphones}
              title="No sessions in this period"
              description={view.filter ? "No session in these days matches the filter." : "Choose a longer period to see older sessions."}
              action={
                view.filter ? (
                  <Button variant="outline" onClick={() => view.setFilter(null)}>
                    Remove the filter
                  </Button>
                ) : (
                  <Button variant="outline" onClick={() => view.setPeriod({ preset: "lifetime" })}>
                    Show all time
                  </Button>
                )
              }
            />
          ) : (
            <>
              <div className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-2" data-testid="session-choice">
                <p className="text-sm text-muted-foreground" role="status">
                  {chosen.length === 0 ? `Choose 2 to ${MOST_COMPARED} sessions to compare them.` : chosen.length === 1 ? "1 session chosen. Choose another one to compare them." : `${chosen.length} sessions chosen${chosen.length === MOST_COMPARED ? ", as many as can be compared" : ""}.`}
                </p>
                {chosen.length >= 2 && (
                  <Button asChild size="sm">
                    <Link href={`/insights/listening/sessions/compare?ids=${chosen.join(",")}${search.replace("?", "&")}`}>Compare them</Link>
                  </Button>
                )}
                {chosen.length > 0 && (
                  <Button variant="ghost" size="sm" onClick={() => choose([])}>
                    Choose none
                  </Button>
                )}
              </div>
              <SessionList sessions={items} zone={status?.timezone ?? "UTC"} search={search} choosing={{ chosen, full: chosen.length >= MOST_COMPARED, toggle }} />
              <MoreRows more={answer.more} shown={items.length} noun="sessions" />
              <SmallPrint
                notes={[
                  ...(first.missing_days > 0 ? ["Some older sessions are still being put together. They appear here as soon as they’re ready."] : []),
                  ...(items.some((s) => s.approximate) ? ["“At least” and “About”: some plays don’t say how long they were or only their minute is known."] : []),
                  ...(items.some((s) => s.summarized) ? ["“Only sums kept”: the single plays of these sessions aren’t kept any more, so they can’t be opened or compared."] : []),
                  ...warningTexts(first.warnings),
                ]}
              />
            </>
          )
        }
      </Answered>
      {status?.history.first_day && <p className="text-xs text-muted-foreground">Your history starts {formatDay(status.history.first_day)}.</p>}
    </div>
  );
}
