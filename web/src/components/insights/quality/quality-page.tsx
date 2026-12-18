"use client";

/**
 * Sonara Insights (Phase 43), `/insights/quality`: what the files are like, whether they are what somebody wants, and what
 * the analysis says about where their sound came from. What nobody looked at is said apart and never counts as fine. What
 * can be done is done on Quality's own pages.
 */
import Link from "next/link";
import { useRouter } from "next/navigation";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import type { ChartData } from "@/lib/insights/chart";
import { detailsHref } from "@/lib/insights/w3/details";
import { useLibraryQuality } from "@/lib/insights/w3/hooks";
import type { LibraryQuality, QualityCounted, QualityDistribution, QualityRow, TracksRequest } from "@/lib/insights/w3/types";
import { plural, shareOf } from "@/lib/insights/w3/words";
import { visibleSections } from "@/lib/quality/nav";
import { formatCount } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";
import { BarChart } from "../charts";
import { CountedBody, NoMusic } from "../library/library-frame";
import { figureFact, keyNumber, pick } from "../library/figures";
import { ExplainButton } from "../methodology";
import { Facts, KeyNumbers, Pair, Part, Quiet, TextLink, ViewChoice } from "../w3/parts";
import { useAddressChoice } from "../w3/use-details";

const MAIN = ["below_quality", "upgrade_available", "suspected_conversion", "quality_not_analyzed"];
const MORE = ["temporary_quality", "no_quality_profile", "quality_not_assessed"];
const NO_ADDRESS = new URLSearchParams();

/** The tracks a row counts; null: they can't be listed. */
function rowHref(request: TracksRequest | null): string | null {
  if (!request || (request.dataset !== "library" && request.dataset !== "files")) return null;
  return detailsHref(request.dataset, request.filters, NO_ADDRESS, { home: "quality" });
}

export function QualityInsights() {
  const query = useLibraryQuality();
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-quality">
      <PageIntro
        title="Quality"
        description="What your files are like, whether they are as good as you want them, and what an analysis says about their sound."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/quality">Open Quality</Link>
          </Button>
        }
      />
      <CountedBody<LibraryQuality> query={query} title="the quality">
        {(quality) => (quality.recordings?.count === 0 ? <NoMusic description="Once the library has files, this page says what they are like." /> : <Numbers quality={quality} />)}
      </CountedBody>
    </div>
  );
}

function Numbers({ quality }: { quality: LibraryQuality }) {
  const { figures, analysis } = quality;
  return (
    <>
      <KeyNumbers
        items={pick(figures, MAIN).map((f) => keyNumber(f, "quality"))}
        testId="quality-numbers"
        note={
          analysis && (
            <>
              {analysis.analyzed === 0 ? "No file was analyzed yet" : `${formatCount(analysis.analyzed)} of ${plural(analysis.tracks, "track")} were analyzed`}
              {analysis.failed > 0 && `, and for ${formatCount(analysis.failed)} it didn’t work`}. {analysis.scanning ? "An analysis is running." : analysis.not_analyzed > 0 && "What nobody looked at isn’t counted as good."}
            </>
          )
        }
      />
      <Files quality={quality} />
      <Wanted quality={quality} />
      <Origin quality={quality} />
      <Elsewhere />
    </>
  );
}

// --- what the files are like ---------------------------------------------------------------------------------------------

const COUNTINGS = ["recordings", "files"] as const;
const FIRST = ["lossless", "codec"];

function chartOf(rows: readonly (QualityRow & { bytes?: number })[], pointLabel: string, unit: "tracks" | "files"): ChartData {
  return {
    axis: "category",
    unit: unit === "files" ? "count" : "tracks",
    valueLabel: unit === "files" ? "Files" : "Tracks",
    pointLabel,
    series: [
      {
        key: "count",
        label: unit === "files" ? "Files" : "Tracks",
        points: rows.map((r) => ({
          key: r.id ?? "unknown",
          label: r.label,
          value: r.count,
          note: [r.share !== null ? (shareText(r, rows) ?? "") : "", r.bytes !== undefined ? formatBytes(r.bytes) : ""].filter(Boolean).join(" · ") || undefined,
          drill: r.count > 0 ? r.request : null,
        })),
      },
    ],
  };
}

/** Something is known about at least one file. */
const isKnown = (d: QualityDistribution) => d.rows.some((r) => r.id !== null && r.count > 0);

const shareText = (row: QualityRow, rows: readonly QualityRow[]) =>
  shareOf(
    row.count,
    rows.reduce((sum, r) => sum + r.count, 0),
  );

/** One distribution as bars; a bar leads to its tracks. */
function Distribution({ of, unit, title, notes }: { of: Pick<QualityDistribution, "label"> & { rows: (QualityRow & { bytes?: number })[] }; unit: "tracks" | "files"; title?: string; notes?: string[] }) {
  const router = useRouter();
  return (
    <BarChart
      headingLevel={4}
      title={title ?? of.label}
      data={{ ...chartOf(of.rows, of.label, unit), notes }}
      onSelect={({ drill }) => {
        const href = rowHref(drill as TracksRequest | null);
        if (href) router.push(href);
      }}
    />
  );
}

function Files({ quality }: { quality: LibraryQuality }) {
  const [counting, setCounting] = useAddressChoice("of", COUNTINGS);
  const counted: QualityCounted | null = quality[counting];
  const others = (counted?.distributions ?? []).filter((d) => !FIRST.includes(d.key));
  // Start with something that is known of the files.
  const first = others.find((d) => isKnown(d));
  const [shown, setShown] = useAddressChoice("by", [...(first ? [first.key] : []), ...others.map((d) => d.key).filter((k) => k !== first?.key)]);
  const other = others.find((d) => d.key === shown);
  const unit = counting === "files" ? "files" : "tracks";
  return (
    <Part
      title="What the files are like"
      testId="quality-files"
      description={
        counting === "files" ? "All files that are there. A track can have several." : "The file that plays of each track. Other files of the same track aren’t in these numbers."
      }
      actions={<ViewChoice label="What is counted" value={counting} options={[{ value: "recordings", label: "Files that play" }, { value: "files", label: "All files" }]} onChange={setCounting} />}
    >
      {!counted || counted.count === 0 ? (
        <Quiet>There are no files.</Quiet>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {plural(counted.count, "file")}, {formatBytes(counted.bytes)}
          </p>
          <Pair>
            {FIRST.flatMap((key) => counted.distributions.find((d) => d.key === key) ?? []).map((d) => (
              <Distribution key={d.key} of={d} unit={unit} />
            ))}
          </Pair>
          {other && (
            <div className="grid min-w-0 gap-3">
              <SelectField aria-label="More about the files" className="h-9 w-full sm:w-52" value={other.key} onValueChange={setShown} options={others.map((d) => ({ value: d.key, label: d.label }))} />
              {isKnown(other) ? <Distribution of={other} unit={unit} /> : <Quiet>{other.label}: not known for any of these files. An analysis finds out.</Quiet>}
            </div>
          )}
        </>
      )}
    </Part>
  );
}

// --- are they as good as somebody wants them -------------------------------------------------------------------------------

/** Neither good nor bad: nobody said what is wanted, or nobody looked. */
const APART = ["no_profile", "unassessed"];

function Wanted({ quality }: { quality: LibraryQuality }) {
  const judged = quality.compliance.filter((r) => r.id !== null && !APART.includes(r.id));
  const any = judged.some((r) => r.count > 0);
  const tiers = quality.tiers.filter((r) => r.count > 0);
  return (
    <Part title="Against your quality profiles" testId="quality-profiles" description="A profile says which quality you want. Tracks without one, and tracks nobody looked at yet, are listed below the chart.">
      {any ? (
        <div className={cn("grid min-w-0 grid-cols-1 gap-4", tiers.length > 0 && "xl:grid-cols-2")}>
          <Distribution of={{ label: "Result", rows: judged }} title="Tracks by result" unit="tracks" />
          {tiers.length > 0 && <Distribution of={{ label: "Level", rows: tiers }} title="Tracks by level of their profile" unit="tracks" />}
        </div>
      ) : (
        <Quiet>No track was compared with a quality profile yet.</Quiet>
      )}
      <Facts items={pick(quality.figures, MORE).map((f) => figureFact(f, "quality"))} label="Tracks apart from the chart" testId="quality-apart" />
    </Part>
  );
}

// --- where the sound came from ------------------------------------------------------------------------------------------------

function Origin({ quality }: { quality: LibraryQuality }) {
  const kinds = quality.authenticity.filter((k) => k.count > 0);
  return (
    <Part
      title="Where the sound came from"
      testId="quality-origin"
      description={
        <>
          A lossless format alone doesn’t make a file lossless: it can be made from a lossy one. This is a judgment from the sound, not a proof. <ExplainButton term="authenticity" label="Where the sound came from" />
        </>
      }
    >
      <Pair>
        {kinds.map((kind) => {
          const looked = kind.rows.filter((r) => r.id !== "not_analyzed");
          const not = kind.rows.find((r) => r.id === "not_analyzed")?.count ?? 0;
          const found = looked.filter((r) => r.count > 0);
          const href = rowHref(kind.rows.find((r) => r.id === "not_analyzed")?.request ?? null);
          return found.length > 0 ? (
            <Distribution key={kind.kind} of={{ label: "What the analysis says", rows: found }} title={kind.label} unit="tracks" notes={not > 0 ? [`${plural(not, "track")} not analyzed`] : undefined} />
          ) : (
            <Quiet key={kind.kind}>
              <span className="font-medium text-foreground">{kind.label}:</span> none of {plural(kind.count, "track")} {kind.count === 1 ? "was" : "were"} analyzed. {href && <TextLink href={href}>Open them</TextLink>}
            </Quiet>
          );
        })}
      </Pair>
    </Part>
  );
}

// --- Quality's own pages ----------------------------------------------------------------------------------------------------------

const ACT: Readonly<Record<string, string>> = {
  upgrades: "Look at better files and decide",
  "suspected-transcodes": "See what the analysis found in a file",
  "analysis-queue": "Analyze files",
  profiles: "Say which quality you want",
};

function Elsewhere() {
  const user = useCurrentUser();
  const pages = visibleSections(user).filter((s) => ACT[s.key]);
  if (pages.length === 0) return null;
  return (
    <Part title="What you can do" testId="quality-actions" description="On the pages of Quality. Insights changes no file.">
      <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
        {pages.map((p) => (
          <li key={p.key} className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b py-2.5 text-sm last:border-b-0">
            <TextLink href={p.href} className="inline-flex min-h-6 items-center">
              {p.label}
            </TextLink>
            <span className="text-muted-foreground">{ACT[p.key]}</span>
          </li>
        ))}
      </ul>
    </Part>
  );
}
