"use client";

/** Sonara Insights (Phase 43), W1: two to four sessions side by side (58.8), and what was played in all of them. */
import { Headphones } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys, MOST_COMPARED } from "@/lib/insights/w1/api";
import type { SessionComparison, SessionParts, SharedNames } from "@/lib/insights/w1/types";
import { usePage } from "@/lib/insights/w1/use-page";
import { dayText, sessionLength, sessionTimes, SUMMARIZED_SESSION, UNKNOWN, whereText } from "@/lib/insights/w1/words";
import { formatCount, formatListening } from "@/lib/stats/stats";
import { Answered, BackLink, LINK, Named, Section } from "../listening/common";
import { energyText, outcomesText, playsText, SplitList } from "./session-page";

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function CompareSessionsPage() {
  const params = useSearchParams();
  const search = keepPeriod(params);
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const ids = [...new Set(params.getAll("ids").flatMap((v) => v.split(",")).filter((id) => ID.test(id)))].slice(0, MOST_COMPARED);
  const enough = ids.length >= 2;
  const answer = usePage(listeningKeys.sessionComparison(ids), enough ? (signal) => listeningApi.compareSessions(ids, signal) : null, { keep: false });
  const gone = isApiError(answer.error) && answer.error.status === 404 ? answer.error : null;
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-6" data-testid="sessions-compare">
      <BackLink href={`/insights/listening/sessions${search}`}>All sessions</BackLink>
      <h2 className="text-lg font-semibold tracking-tight">{enough ? `${ids.length} sessions compared` : "Sessions compared"}</h2>
      {!enough || gone ? (
        <EmptyState
          icon={Headphones}
          title={gone?.details?.reason === "summarized" ? "One of these sessions can’t be opened any more" : gone ? "One of these sessions isn’t there any more" : "Choose the sessions to compare"}
          description={gone?.details?.reason === "summarized" ? SUMMARIZED_SESSION : gone ? "Sessions are put together again when plays are added or removed, or when you change the break between them." : `Two to ${MOST_COMPARED} sessions can be put side by side.`}
          action={
            <Button asChild variant="outline">
              <Link href={`/insights/listening/sessions${search}`}>Choose sessions</Link>
            </Button>
          }
        />
      ) : (
        <Answered answer={answer} title="these sessions" rows={8}>
          {(data) => <Comparison data={data} zone={zone} search={search} />}
        </Answered>
      )}
    </div>
  );
}

const rate = (value: number | null) => (value === null ? "Not known" : `${Math.round(value)}%`);

const ROWS: readonly { label: string; of: (item: SessionParts, zone: string) => ReactNode }[] = [
  { label: "When", of: ({ session }, zone) => sessionTimes(session, zone) },
  { label: "Device", of: ({ session }) => whereText(session) ?? "Not known" },
  { label: "Length", of: ({ session }) => sessionLength(session) },
  { label: "Music heard", of: ({ session }) => (session.listened_ms > 0 ? formatListening(session.listened_ms) : "Not known") },
  { label: "Plays", of: ({ session }) => playsText(session) },
  { label: "Different songs", of: ({ session }) => formatCount(session.tracks) },
  { label: "Artists", of: ({ session }) => (session.different_artists === null ? UNKNOWN : formatCount(session.different_artists)) },
  { label: "Completion rate", of: ({ session }) => rate(session.completion_rate) },
  { label: "How songs ended", of: (item) => outcomesText(item) },
  { label: "Energy", of: (item) => energyText(item) },
  { label: "Played more than once", of: ({ repeated }) => (repeated.length ? repeated.map((r) => `${r.title} (${r.plays} times)`).join(", ") : "Nothing") },
];

function Comparison({ data, zone, search }: { data: SessionComparison; zone: string; search: string }) {
  const { items, common } = data;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-10">
      <div className="scrollbar-thin min-w-0 overflow-x-auto rounded-2xl border bg-card outline-none focus-visible:ring-2 focus-visible:ring-ring" role="region" aria-label="The sessions side by side" tabIndex={0}>
        <table className="w-full text-left text-sm" data-testid="session-table">
          <caption className="sr-only">The sessions side by side</caption>
          <thead>
            <tr className="border-b align-bottom">
              <td className="sticky left-0 w-28 min-w-28 bg-card px-3 py-3" />
              {items.map(({ session }) => (
                <th key={session.id} scope="col" className="min-w-34 px-3 py-3 font-semibold">
                  <Link href={`/insights/listening/sessions/${session.id}${search}`} className={LINK}>
                    {dayText(session.day)}
                  </Link>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROWS.map((r) => (
              <tr key={r.label} className="border-b align-top last:border-0">
                <th scope="row" className="sticky left-0 w-28 min-w-28 bg-card px-3 py-2.5 text-xs font-normal text-muted-foreground">
                  {r.label}
                </th>
                {items.map((item) => (
                  <td key={item.session.id} className="px-3 py-2.5 break-words tabular-nums">
                    {r.of(item, zone)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Section title="In all of them" testId="sessions-common">
        <div className="grid min-w-0 gap-x-10 gap-y-6 @xl:grid-cols-3">
          <Shared title="Songs" entity="track" names={common.tracks} none="No song was in all of them." />
          <Shared title="Artists" entity="artist" names={common.artists} none="No artist was in all of them." />
          <Shared title="Genres" entity="genre" names={common.genres} none="No genre was in all of them." />
        </div>
      </Section>

      <div className="grid min-w-0 gap-x-10 gap-y-10 @xl:grid-cols-2">
        {items.map((item) => (
          <section key={item.session.id} className="grid min-w-0 content-start gap-6" aria-label={dayText(item.session.day)}>
            <h3 className="text-base font-semibold tracking-tight">
              {dayText(item.session.day)}, {sessionTimes(item.session, zone).replace(/^About/, "about")}
            </h3>
            <SplitList title="Artists" entity="artist" split={item.breakdowns.artists} most={3} />
            <SplitList title="Genres" entity="genre" split={item.breakdowns.genres} most={3} />
          </section>
        ))}
      </div>
    </div>
  );
}

function Shared({ title, entity, names, none }: { title: string; entity: string; names: SharedNames; none: string }) {
  return (
    <section className="grid min-w-0 content-start gap-2" aria-label={`${title} in all of them`}>
      <h3 className="text-sm font-semibold">{title}</h3>
      {names.total === 0 ? (
        <p className="text-sm text-muted-foreground">{none}</p>
      ) : (
        <>
          <ul className="grid gap-1 text-sm">
            {names.items.map((n) => {
              const name = "label" in n ? { id: n.id, label: n.label } : { id: n.track_id, label: n.title };
              return (
                <li key={name.id ?? name.label} className="min-w-0 truncate">
                  <Named entity={entity} name={name} />
                </li>
              );
            })}
          </ul>
          {names.total > names.items.length && <p className="text-xs text-muted-foreground">and {formatCount(names.total - names.items.length)} more</p>}
        </>
      )}
    </section>
  );
}
