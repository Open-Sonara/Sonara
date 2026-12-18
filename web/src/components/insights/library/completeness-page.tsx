"use client";

/**
 * Sonara Insights (Phase 43), `/insights/library/completeness`: how complete the metadata is, what the score is made of, and
 * what Sonara's checks found. Insights changes nothing here: a check leads to its tracks and to the tools that mend them.
 */
import { useRouter } from "next/navigation";
import Link from "next/link";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import type { ChartData } from "@/lib/insights/chart";
import { checkHref } from "@/lib/insights/w3/details";
import { useLibraryHealth } from "@/lib/insights/w3/hooks";
import type { LibraryCheckFound, LibraryHealth } from "@/lib/insights/w3/types";
import { plural } from "@/lib/insights/w3/words";
import { formatCount } from "@/lib/stats/stats";
import { LineChart, Progress } from "../charts";
import { KeyNumbers, LINK, Part, Quiet, TextLink, ViewChoice } from "../w3/parts";
import { useAddressChoice } from "../w3/use-details";
import { CountedBody, LibraryFrame, NoMusic } from "./library-frame";

const SPANS = ["90", "365"] as const;

export function LibraryCompleteness() {
  const [days, setDays] = useAddressChoice("days", SPANS);
  const query = useLibraryHealth(Number(days));
  return (
    <LibraryFrame tab="completeness">
      <CountedBody<LibraryHealth> query={query} title="the completeness">
        {(health) =>
          health.tracks === 0 ? <NoMusic description="Once the library has tracks, this page says what is missing in their metadata." /> : (
          <>
            <Score health={health} />
            <Parts health={health} />
            <Part title="The score over time" testId="library-score-history" actions={<ViewChoice label="Period" value={days} options={[{ value: "90", label: "90 days" }, { value: "365", label: "A year" }]} onChange={setDays} />}>
              {health.history.length > 1 ? (
                <LineChart headingLevel={4} title="Completeness by day" data={historyData(health)} height={240} />
              ) : (
                <Quiet>{health.live ? "The past is only kept for the whole library, and your account sees a part of it." : "There is one point for every day the library was counted. A course needs at least two."}</Quiet>
              )}
            </Part>
            <Checks health={health} />
          </>
        )}
      </CountedBody>
    </LibraryFrame>
  );
}

function Score({ health }: { health: LibraryHealth }) {
  const { score, tracks, complete } = health;
  return (
    <KeyNumbers
      testId="library-score"
      items={[
        { key: "score", label: "Completeness", value: score, unit: "score", term: "completeness", missing: "Nothing to judge yet" },
        { key: "complete", label: "Tracks with everything", value: complete, unit: "count", term: "complete_tracks", note: tracks ? `Of ${plural(tracks, "track")}` : undefined },
      ]}
      note="The score is what is there of everything that could be, weighted as listed below. What this server can’t fill because the service is off costs nothing."
    />
  );
}

/** One bar for each part of the score: how many tracks have it, and how much it weighs. */
function Parts({ health }: { health: LibraryHealth }) {
  const router = useRouter();
  const weights = health.parts.filter((p) => p.counted).reduce((sum, p) => sum + p.weight, 0);
  const data: ChartData = {
    axis: "category",
    unit: "tracks",
    valueLabel: "Tracks that have it",
    pointLabel: "Part",
    series: [
      {
        key: "settled",
        label: "Tracks that have it",
        points: health.parts.map((p) => ({
          key: p.key,
          label: p.label,
          value: p.counted ? p.settled : null,
          max: p.of,
          missing: "Not counted",
          note: p.counted ? `Weight ${p.weight} of ${weights}${p.missing > 0 ? ` · ${formatCount(p.missing)} without` : ""}` : (p.reason ?? "Not counted"),
          drill: p.counted && p.missing > 0 ? p.key : null,
        })),
      },
    ],
  };
  return (
    <Part title="What the score is made of" testId="library-score-parts" description="A field you locked counts as decided, and an instrumental track needs no lyrics.">
      <Progress
        headingLevel={4}
        title="Tracks that have it"
        data={data}
        onSelect={({ point }) => {
          if (point.drill) router.push(checkHref(point.key));
        }}
      />
    </Part>
  );
}

/** Days that were calculated with other parts than today's aren't on the line. */
function historyData(health: LibraryHealth): ChartData {
  return {
    axis: "time",
    bucket: "day",
    unit: "score",
    valueLabel: "Completeness",
    pointLabel: "Day",
    missingLabel: "Not counted, or counted another way",
    series: [
      {
        key: "score",
        label: "Completeness",
        points: health.history.map((d) => ({
          key: d.day,
          label: "",
          value: d.comparable ? d.score : null,
          missing: d.comparable ? "Not counted" : "Counted with other parts than today",
          note: `${formatCount(d.complete)} of ${plural(d.tracks, "track")} with everything`,
        })),
      },
    ],
  };
}

function CheckRow({ check }: { check: LibraryCheckFound }) {
  return (
    <li className="flex min-w-0 items-start justify-between gap-4 border-b py-2.5 last:border-b-0" data-testid={`check-${check.key}`}>
      <div className="grid min-w-0 gap-0.5">
        <p className="text-sm font-medium">{check.label}</p>
        <p className="max-w-xl text-xs text-pretty text-muted-foreground">{check.sentence}</p>
      </div>
      <Link href={checkHref(check.key)} className={`${LINK} inline-flex min-h-6 shrink-0 items-center text-sm tabular-nums`} aria-label={`${plural(check.found, "track")}: ${check.label}`}>
        {plural(check.found, "track")}
      </Link>
    </li>
  );
}

function Checks({ health }: { health: LibraryHealth }) {
  const canMerge = hasPermission(useCurrentUser(), "metadata.edit");
  const twins = [
    { kind: "artists", n: health.same_artists ?? 0, one: "group of artists", many: "groups of artists" },
    { kind: "albums", n: health.same_albums ?? 0, one: "group of albums", many: "groups of albums" },
  ].filter((t) => t.n > 0);
  return (
    <Part title="What the checks found" testId="library-checks" description="Open a number for its tracks and for what can be done. Nothing is changed by looking.">
      <div className="grid min-w-0 grid-cols-1 gap-4">
        {health.groups.map((group) => {
          const found = group.checks.filter((c) => c.found > 0);
          const clean = group.checks.filter((c) => c.found === 0);
          return (
            <section key={group.key} aria-label={group.label} className="min-w-0 rounded-2xl border bg-card px-4 pt-3.5 pb-2 md:px-5">
              <h4 className="text-sm font-semibold">{group.label}</h4>
              {found.length > 0 && (
                <ul className="grid">
                  {found.map((c) => (
                    <CheckRow key={c.key} check={c} />
                  ))}
                </ul>
              )}
              {clean.length > 0 && (
                <p className="py-2 text-xs text-pretty text-muted-foreground">
                  {found.length === 0 ? "Nothing found: " : "Also checked, nothing found: "}
                  {clean.map((c) => c.label).join(" · ")}
                </p>
              )}
              {group.key === "relationships" && canMerge && twins.length > 0 && (
                <p className="border-t py-2.5 text-sm">
                  {twins.map((t, i) => (
                    <span key={t.kind}>
                      {i > 0 && " · "}
                      <TextLink href={`/insights/library/duplicates?kind=${t.kind}`}>Compare {plural(t.n, t.one, t.many)}</TextLink>
                    </span>
                  ))}
                </p>
              )}
            </section>
          );
        })}
      </div>
    </Part>
  );
}
