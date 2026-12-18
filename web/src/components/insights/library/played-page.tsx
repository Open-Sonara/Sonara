"use client";

/**
 * Sonara Insights (Phase 43), `/insights/library/played`: how much of the library somebody listens to, what waits to be
 * heard, and, for people who manage the library, how much anybody on the server uses of it. The first is counted for the
 * person alone; the second is rounded and names nobody. Nothing here deletes music.
 */
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { Music } from "lucide-react";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { checkHref } from "@/lib/insights/w3/details";
import { useLibraryUse, useLibraryUseByAnybody } from "@/lib/insights/w3/hooks";
import type { LibraryConversion, LibraryFigure, LibraryUse, LibraryUseByAnybody } from "@/lib/insights/w3/types";
import { plural } from "@/lib/insights/w3/words";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { formatDuration } from "@/lib/utils/format";
import { Facts, KeyNumbers, LINK, PageBody, Part, Quiet, TextLink } from "../w3/parts";
import { figureFact, keyNumber, pick } from "./figures";
import { CountedLine, LibraryFrame } from "./library-frame";

const MAIN = ["played", "never_played", "albums_opened", "artists_never_heard"];
const shareFirst = (figures: readonly LibraryFigure[]) => pick(figures, MAIN).map((f) => keyNumber(f));
const rest = (figures: readonly LibraryFigure[]) => figures.filter((f) => !MAIN.includes(f.key)).map((f) => figureFact(f));

export function LibraryPlayed() {
  const query = useLibraryUse();
  const manages = hasPermission(useCurrentUser(), "library.manage");
  return (
    <LibraryFrame tab="played">
      <PageBody query={query} title="what you play of the library">
        {(use) => <Own use={use} />}
      </PageBody>
      {manages && <ByAnybody />}
    </LibraryFrame>
  );
}

function Own({ use }: { use: LibraryUse }) {
  const nothing = (use.figures.find((f) => f.key === "played")?.of ?? 0) === 0;
  if (nothing) return <EmptyState icon={Music} title="There is no music here yet" description="Once the library has tracks, this page says how much of it you play." />;
  return (
    <>
      <KeyNumbers
        items={shareFirst(use.figures)}
        note={
          <>
            Your own plays only.{use.known_since && ` Known since ${formatDay(use.known_since)}.`}
            {!use.recording && " Your listening history is off, so new plays aren’t known."}
          </>
        }
        testId="library-use"
      />
      <Suggestions use={use} />
      <Part title="In detail">
        <Facts items={rest(use.figures)} label="What you play of the library" testId="library-use-facts" />
      </Part>
      <Part title="What you asked for" description="Downloads that came because you asked for them, and how soon you played them.">
        <Conversion downloads={use.downloads} />
      </Part>
      <Elsewhere use={use} />
    </>
  );
}

function Suggestions({ use }: { use: LibraryUse }) {
  const lists = use.suggestions.filter((s) => s.tracks > 0);
  return (
    <Part title="Music that waits" testId="library-suggestions" description="Lists to play, or to make a playlist of. What you hid from recommendations isn’t in them.">
      {lists.length === 0 ? (
        <Quiet>Nothing waits: you have heard something of everything.</Quiet>
      ) : (
        <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
          {lists.map((s) => (
            <li key={s.key} className="flex min-w-0 items-start justify-between gap-4 border-b py-3 last:border-b-0">
              <div className="grid min-w-0 gap-0.5">
                <Link href={checkHref(s.key)} className={`${LINK} inline-flex min-h-6 items-center justify-self-start text-sm`}>
                  {s.label}
                </Link>
                <p className="max-w-xl text-xs text-pretty text-muted-foreground">{s.sentence}</p>
              </div>
              <span className="shrink-0 pt-0.5 text-sm text-muted-foreground tabular-nums">{plural(s.tracks, "track")}</span>
            </li>
          ))}
        </ul>
      )}
    </Part>
  );
}

const DAYS: Record<number, string> = { 1: "Within a day", 7: "Within 7 days", 30: "Within 30 days" };

function Conversion({ downloads }: { downloads: LibraryConversion }) {
  if (downloads.total === 0) return <Quiet>Nothing was downloaded because you asked for it.</Quiet>;
  return (
    <KeyNumbers
      testId="library-conversion"
      items={[
        { key: "played", label: "Played at least once", value: downloads.played, unit: "tracks", term: downloads.definition, note: `Of ${plural(downloads.total, "download")}` },
        ...downloads.within.map((w) => ({
          key: `within_${w.days}`,
          label: DAYS[w.days] ?? `Within ${w.days} days`,
          value: w.share,
          unit: "percent",
          missing: "Too early",
          note: w.of > 0 ? `${formatCount(w.played)} of ${formatCount(w.of)} that are old enough` : "No download is old enough",
        })),
      ]}
      note={downloads.median_wait_s === null ? undefined : `Half of those you played were played within ${waitText(downloads.median_wait_s)}.`}
    />
  );
}

/** A wait in the largest unit that fits. */
function waitText(seconds: number): string {
  if (seconds >= 2 * 86_400) return plural(Math.round(seconds / 86_400), "day");
  if (seconds >= 2 * 3600) return plural(Math.round(seconds / 3600), "hour");
  return seconds >= 120 ? plural(Math.round(seconds / 60), "minute") : formatDuration(seconds);
}

/** What Time Machine knows about it, with the pages that have all of it. */
function Elsewhere({ use }: { use: LibraryUse }) {
  const { missing, forgotten } = use;
  if (!missing && !forgotten) return null;
  return (
    <>
      {missing && (
        <Part title="What you play and the library doesn’t have" testId="library-missing">
          {missing.pending ? (
            <Quiet>Still being worked out from your history.</Quiet>
          ) : missing.total === 0 ? (
            <Quiet>Everything you play is in the library.</Quiet>
          ) : (
            <div className="grid min-w-0 gap-2">
              <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
                {missing.items.map((item, i) => (
                  <li key={`${item.title}-${item.artist}-${i}`} className="flex min-w-0 items-start justify-between gap-4 border-b py-2.5 text-sm last:border-b-0">
                    <div className="grid min-w-0 gap-0.5">
                      <bdi className="min-w-0 font-medium break-words">{item.title ?? "Title not known"}</bdi>
                      <span className="text-xs text-muted-foreground">
                        <bdi>{item.artist ?? "Artist not known"}</bdi> · {item.reason_label}
                      </span>
                    </div>
                    <span className="shrink-0 text-muted-foreground tabular-nums">{plural(item.plays, "play")}</span>
                  </li>
                ))}
              </ul>
              <p className="text-sm">
                <TextLink href="/time-machine/missing">{missing.total > missing.items.length ? `All ${formatCount(missing.total)} in Time Machine` : "Open in Time Machine"}</TextLink>
              </p>
            </div>
          )}
        </Part>
      )}
      {forgotten && (
        <Part title="Forgotten favorites" testId="library-forgotten">
          <Quiet>
            {forgotten.pending ? (
              "Still being worked out from your history."
            ) : forgotten.tracks === 0 ? (
              "None: what you once played a lot, you still play."
            ) : (
              <>
                {plural(forgotten.tracks, "track")} you once played a lot and no longer do. <TextLink href="/time-machine/forgotten">Open them in Time Machine</TextLink>
              </>
            )}
          </Quiet>
        </Part>
      )}
    </>
  );
}

function ByAnybody() {
  const query = useLibraryUseByAnybody(true);
  return (
    <Part title="What anybody on this server plays" testId="library-use-by-anybody" description="For people who manage the library: everybody’s plays together, without names and without lists.">
      <PageBody query={query} title="what anybody plays">
        {(use) => (
          <div className="grid min-w-0 gap-3">
            <CountedLine counted={use} />
            <AnybodyNumbers use={use} />
          </div>
        )}
      </PageBody>
    </Part>
  );
}

function AnybodyNumbers({ use }: { use: LibraryUseByAnybody }) {
  if (use.state !== "ready") return <Quiet>{use.message ?? "The numbers are here in a few minutes."}</Quiet>;
  if (!use.enough) return <Quiet>Shown once at least {use.minimum_people} people listen here, so that the numbers name nobody.</Quiet>;
  return (
    <>
      <Facts items={use.figures.map((f) => figureFact(f))} label="What anybody on this server plays" testId="library-anybody-facts" />
      <p className="text-xs text-pretty text-muted-foreground">
        {use.people !== null && `From ${formatCount(use.people)} people. `}
        {use.rounding}
      </p>
    </>
  );
}
