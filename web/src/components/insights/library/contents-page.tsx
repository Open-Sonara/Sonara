"use client";

/** Sonara Insights (Phase 43), `/insights/library`: what there is, how it grew, and what it is made of. */
import { useInsightsQuery } from "@/lib/insights/use-insights";
import { grainFor } from "@/lib/insights/period";
import { useLibraryContents } from "@/lib/insights/w3/hooks";
import type { LibraryFigure, LibraryStatistics } from "@/lib/insights/w3/types";
import { checkHref } from "@/lib/insights/w3/details";
import { writeValue } from "@/lib/insights/w3/words";
import { formatDay } from "@/lib/stats/stats";
import { AnswerBody } from "../parts";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { Chart, Facts, KeyNumbers, numbersOf, Pair, Part, TextLink, ViewChoice } from "../w3/parts";
import { useAddressChoice, useDetails } from "../w3/use-details";
import { figureFact, keyNumber, pick } from "./figures";
import { CountedBody, LibraryFrame, NoMusic } from "./library-frame";

const MAIN = ["tracks", "albums", "artists", "duration_ms", "size"];
/** Songs and recordings on one side, files on the other: a recording can have several files, and a file several tracks. */
const RECORDINGS = ["different_recordings", "works", "genres", "incomplete_albums", "missing_recordings", "compilation_parts"];
const FILES = ["files", "missing_files", "unreadable_files", "duplicate_files", "possible_duplicates"];

export function LibraryContents() {
  const query = useLibraryContents();
  const known = query.data?.state === "ready" ? query.data.figures : [];
  const empty = known.find((f) => f.key === "tracks")?.value === 0;
  return (
    <LibraryFrame tab="contents">
      <CountedBody<LibraryStatistics> query={query} title="what there is">
        {({ figures }) => empty ? <NoMusic description="Once the library has tracks, this page says what there is and how it grew." /> : (
          <>
            <KeyNumbers items={pick(figures, MAIN).map((f) => keyNumber(f, "library", f.key === "size" ? "Size of all files" : f.label))} testId="library-numbers" />
            <div className="grid min-w-0 grid-cols-1 gap-8 xl:grid-cols-2 xl:gap-4">
              <Part title="Recordings">
                <Facts items={pick(figures, RECORDINGS).map((f) => figureFact(f))} label="Recordings" testId="library-recordings" />
              </Part>
              <Part title="Files">
                <Facts items={pick(figures, FILES).map((f) => figureFact(f))} label="Files" testId="library-files" />
              </Part>
            </div>
          </>
        )}
      </CountedBody>
      {!empty && (
        <>
          <Growth added={pick(known, ["added_7", "added_30", "added_365"])} />
          <MadeOf />
        </>
      )}
    </LibraryFrame>
  );
}

function Growth({ added }: { added: LibraryFigure[] }) {
  const view = useInsightsView("growth");
  const details = useDetails("library");
  const { ask } = view;
  const totals = useInsightsQuery(ask && { ...ask, metrics: ["added", "still_here"] });
  const days = totals.result && !totals.refreshing ? totals.result.period.days : null;
  const step = days === null ? null : grainFor(days);
  const course = useInsightsQuery(ask && step ? { dataset: ask.dataset, period: ask.period, filters: ask.filters, metrics: ["added", "still_here", "tracks", "size"], dimensions: [step], sort: [{ by: step, direction: "asc" }], limit: 500 } : null);
  return (
    <Part
      title="Growth"
      testId="library-growth"
      description="Added tracks count as far as they are still here, so what was removed since isn’t in the past either. How many there really were is known from the first daily count on."
    >
      <InsightsToolbar view={view} labels={totals.result?.labels} />
      <AnswerBody answer={totals} title="the growth" rows={1}>
        {(result) => <KeyNumbers items={numbersOf(result, ["added", "still_here"], { href: (m) => (m === "added" ? details.href("growth", ask?.filters ?? null, { all: true }) : null), notes: { still_here: `On ${formatDay(result.period.to)}` } })} />}
      </AnswerBody>
      {added.some((f) => f.value) && (
        <p className="text-sm text-pretty text-muted-foreground" data-testid="library-added-lately">
          {added.map((f, i) => (
            <span key={f.key}>
              {i > 0 && " · "}
              {f.label}: {f.check && f.value ? <TextLink href={checkHref(f.check)}>{writeValue(f.value, f.unit)}</TextLink> : writeValue(f.value, f.unit)}
            </span>
          ))}
        </p>
      )}
      <AnswerBody answer={course} title="the course" rows={5}>
        {(result) => {
          const counted = (key: "tracks" | "size") => result.rows.some((r) => r.values[key].value !== null);
          return (
            <>
              <Chart type="column" result={result} options={{ metric: "added" }} title={`Added tracks by ${step}`} onSelect={details.open("growth", ask?.filters)} height={240} />
              <Pair>
                <Chart
                  type="line"
                  result={result}
                  options={{ metric: counted("tracks") ? "tracks" : "still_here" }}
                  title={counted("tracks") ? "Tracks in the library" : "Tracks that are still here"}
                  height={240}
                />
                {counted("size") && <Chart type="line" result={result} options={{ metric: "size" }} title="Size of all files" height={240} />}
              </Pair>
            </>
          );
        }}
      </AnswerBody>
    </Part>
  );
}

const PARTS = ["genre", "decade", "artist", "folder"] as const;
const PART_LABELS: Record<(typeof PARTS)[number], string> = { genre: "Genre", decade: "Decade", artist: "Artist", folder: "Folder" };

/** The tracks by what they are. A track counts for each of its genres and artists, so this is a list and no pie. */
function MadeOf() {
  const details = useDetails("library");
  const [by, setBy] = useAddressChoice("by", PARTS);
  const answer = useInsightsQuery({ dataset: "library", metrics: ["tracks", "size", "duration_ms"], dimensions: [by], sort: [{ by: "tracks", direction: "desc" }], limit: 50 });
  const all = details.href("library", null, { all: true, by });
  return (
    <Part
      title="What it is made of"
      testId="library-made-of"
      description={by === "genre" || by === "artist" ? `A track counts for each of its ${by}s.` : undefined}
      actions={<ViewChoice value={by} options={PARTS.map((value) => ({ value, label: PART_LABELS[value] }))} onChange={setBy} />}
    >
      <AnswerBody answer={answer} title="the list" rows={6}>
        {(result) => <Chart type="table" result={result} title={`Tracks by ${PART_LABELS[by].toLowerCase()}`} href={details.link("library")} emptyText="There is nothing in the library yet." />}
      </AnswerBody>
      {all && (
        <p className="text-sm">
          <TextLink href={all}>Look at it in other ways</TextLink>
        </p>
      )}
    </Part>
  );
}
