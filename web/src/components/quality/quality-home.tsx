"use client";

/**
 * Sonara Quality (Phase 36), QX: the Quality center's Overview (`/quality`, §52.30). The eleven metrics, each from
 * the part of Quality that owns its data; a metric whose part isn't available on this server says so instead of
 * showing zero. Filters live in the URL. Live: the `quality` channel refreshes the overview (its query key is under
 * `qualityKeys.overview`) and the work in progress.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowRight, Loader2 } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import {
  COMPLIANCE_LABELS,
  experienceApi,
  experienceKeys,
  JOB_KIND_LABELS,
  jobStatusText,
  type Metric,
  METRIC_KEYS,
  type MetricKey,
  METRICS,
  type OverviewFilterKey,
  overviewFiltersFrom,
  percent,
  type QualityOverview,
  unavailableNote,
} from "@/lib/quality/experience";
import { visibleSections } from "@/lib/quality/nav";
import type { QualityJobListParams } from "@/lib/quality/types";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";
import { OverviewFilterBar } from "./experience/overview-filters";

const count = (n: number | null | undefined) => (typeof n === "number" ? n.toLocaleString("en-US") : "0");

/** The small print under a metric's number. */
export function metricDetail(key: MetricKey, m: Metric): string | null {
  if (!m.available) return unavailableNote(m);
  switch (key) {
    case "analyzed":
      return m.total ? `${percent(m.value, m.total)} of ${count(m.total)} recordings` : "No recordings in view";
    case "awaiting_analysis":
      return [m.total ? `of ${count(m.total)} recordings` : null, m.failed ? `${count(m.failed)} failed` : null].filter(Boolean).join(" · ") || null;
    case "preferred_compliance":
    case "acceptable_compliance":
      return m.total ? `${percent(m.value, m.total)} of ${count(m.total)} with a profile${m.not_assessable ? ` · ${count(m.not_assessable)} not assessable` : ""}` : "No recording has a profile";
    case "suspected_transcodes":
      return `${count(m.likely)} likely · ${count(m.possible)} possible`;
    case "active_upgrades":
      return [m.scope === "yours" ? "Yours" : "Everyone’s", m.waiting_for_approval ? `${count(m.waiting_for_approval)} waiting for approval` : null].filter(Boolean).join(" · ");
    case "backup_bytes":
      return `${count(m.count)} ${m.count === 1 ? "backup" : "backups"} · ${formatBytes(m.protected_bytes ?? 0)} protected`;
    case "estimated_savings_bytes":
      return m.unfiltered ? "An estimate, of the whole library" : "An estimate";
    default:
      return null;
  }
}

function MetricTile({ name, metric, href }: { name: MetricKey; metric: Metric; href?: string }) {
  const info = METRICS[name];
  const value = metric.available && typeof metric.value === "number" ? (info.unit === "bytes" ? formatBytes(metric.value) : metric.value.toLocaleString("en-US")) : null;
  const detail = metricDetail(name, metric);
  const body = (
    <>
      <span className="text-sm text-muted-foreground">{info.label}</span>
      <span className={cn("font-semibold", value === null ? "text-base text-muted-foreground" : "text-2xl")} data-testid={`metric-${name}`}>
        {value ?? "Not available"}
      </span>
      {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
    </>
  );
  const box = "grid min-h-24 content-start gap-0.5 rounded-2xl border bg-card p-3";
  return (
    <li className="min-w-0" data-available={metric.available}>
      {href && metric.available ? (
        <Link href={href} title={info.help} className={cn(box, "outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring")}>
          {body}
        </Link>
      ) : (
        <div className={box} title={info.help}>
          {body}
        </div>
      )}
    </li>
  );
}

// Compliance colours: validated for colour-vision deficiency against the card surfaces (light and dark steps).
const COMPLIANCE_PARTS = [
  { key: "preferred", swatch: "bg-[#17804f] dark:bg-[#34b37c]" },
  { key: "acceptable", swatch: "bg-[#3b8fe0] dark:bg-[#4f9be6]" },
  { key: "temporary", swatch: "bg-[#c79a2e] dark:bg-[#c28f2a]" },
  { key: "below_minimum", swatch: "bg-[#c42b31] dark:bg-[#e0507a]" },
] as const;
const COMPLIANCE_REST = ["not_assessable", "unavailable", "no_profile", "unassessed"] as const;
const REST_SWATCH = "bg-muted-foreground/40";

function Compliance({ compliance }: { compliance: NonNullable<QualityOverview["compliance"]> }) {
  const rest = COMPLIANCE_REST.reduce((sum, k) => sum + compliance[k], 0);
  const total = COMPLIANCE_PARTS.reduce((sum, p) => sum + compliance[p.key], 0) + rest;
  const blocks = [...COMPLIANCE_PARTS.map((p) => ({ label: COMPLIANCE_LABELS[p.key], value: compliance[p.key], swatch: p.swatch })), { label: "Other", value: rest, swatch: REST_SWATCH }].filter((b) => b.value > 0);
  const rows = [...COMPLIANCE_PARTS.map((p) => ({ key: p.key, swatch: p.swatch })), ...COMPLIANCE_REST.map((k) => ({ key: k, swatch: REST_SWATCH }))];
  return (
    <section aria-labelledby="quality-compliance-title" className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4" data-testid="quality-compliance">
      <h2 id="quality-compliance-title" className="text-base font-semibold">
        Compliance with quality profiles
      </h2>
      {total === 0 ? (
        <p className="text-sm text-muted-foreground">No recordings in view.</p>
      ) : (
        <>
          <div className="flex h-2 w-full gap-0.5 overflow-hidden rounded-full" aria-hidden>
            {blocks.map((b) => (
              <span key={b.label} className={cn("h-full first:rounded-l-full last:rounded-r-full", b.swatch)} style={{ width: `${(b.value / total) * 100}%` }} title={`${b.label}: ${b.value.toLocaleString("en-US")}`} />
            ))}
          </div>
          <ul className="grid gap-1 text-sm">
            {rows.map((r) => (
              <li key={r.key} className="flex items-center gap-2">
                <span className={cn("size-2.5 shrink-0 rounded-full", r.swatch)} aria-hidden />
                <span className="min-w-0 flex-1">{COMPLIANCE_LABELS[r.key]}</span>
                <span className="tabular-nums">{compliance[r.key].toLocaleString("en-US")}</span>
                <span className="w-12 text-right text-xs tabular-nums text-muted-foreground">{percent(compliance[r.key], total)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Formats({ overview, selected, onSelect }: { overview: QualityOverview; selected: string | undefined; onSelect: (codec: string | undefined) => void }) {
  const total = overview.formats.reduce((sum, f) => sum + f.count, 0);
  const max = Math.max(1, ...overview.formats.map((f) => f.count));
  return (
    <section aria-labelledby="quality-formats-title" className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4" data-testid="quality-formats">
      <div className="grid gap-0.5">
        <h2 id="quality-formats-title" className="text-base font-semibold">
          Formats
        </h2>
        <p className="text-xs text-muted-foreground">Recordings by the format of the file that plays. Choose one to filter by it.</p>
      </div>
      {overview.formats.length === 0 ? (
        <p className="text-sm text-muted-foreground">No recordings in view.</p>
      ) : (
        <ul className="grid gap-1">
          {overview.formats.map((f) => {
            const on = selected === f.codec;
            return (
              <li key={f.codec}>
                <button
                  type="button"
                  aria-pressed={on}
                  onClick={() => onSelect(on ? undefined : f.codec)}
                  className={cn("grid min-h-8 w-full grid-cols-[5.5rem_1fr_auto] items-center gap-2 rounded-lg px-2 py-1 text-left text-sm outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring", on && "bg-accent")}
                >
                  <span className="flex min-w-0 items-center gap-1 font-medium">
                    <span className="truncate">{f.codec.toUpperCase()}</span>
                    {f.lossless && <span className="sr-only">(lossless)</span>}
                  </span>
                  <span className="h-2 min-w-0 rounded-full bg-muted" aria-hidden>
                    <span className="block h-full rounded-full bg-chart" style={{ width: `${Math.max(2, (f.count / max) * 100)}%` }} />
                  </span>
                  <span className="text-xs tabular-nums text-muted-foreground">
                    {f.count.toLocaleString("en-US")} · {percent(f.count, total)}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {overview.formats.some((f) => f.lossless) && (
        <p className="text-xs text-muted-foreground">
          Lossless: {overview.formats.filter((f) => f.lossless).map((f) => f.codec.toUpperCase()).join(", ")}
        </p>
      )}
    </section>
  );
}

const ACTIVE: QualityJobListParams = { active: true, limit: 6 };

function WorkInProgress({ historyHref }: { historyHref: string | null }) {
  const jobs = useQuery({ queryKey: qualityKeys.jobList(ACTIVE), queryFn: () => qualityJobsApi.list(ACTIVE) });
  return (
    <section aria-labelledby="quality-work-title" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="quality-work">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="quality-work-title" className="flex items-center gap-2 text-base font-semibold">
          <Loader2 className="size-4 text-muted-foreground" aria-hidden /> Work in progress
        </h2>
        {historyHref && (
          <Link href={historyHref} className="flex min-h-6 items-center gap-1 text-sm underline underline-offset-4">
            Upgrade history <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        )}
      </div>
      {jobs.isPending ? (
        <ListSkeleton rows={2} />
      ) : jobs.isError ? (
        <ErrorState error={jobs.error} title="Couldn’t load the work in progress" onRetry={() => void jobs.refetch()} />
      ) : jobs.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing is running or waiting.</p>
      ) : (
        <ul className="grid gap-1.5">
          {jobs.data.items.map((j) => (
            <li key={j.id} className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm" data-testid="quality-job">
              <span className="min-w-0">
                {JOB_KIND_LABELS[j.kind] ?? j.kind}
                {j.track_id && (
                  <>
                    {" · "}
                    <Link href={`/tracks/${j.track_id}`} className="underline underline-offset-4">
                      the recording
                    </Link>
                  </>
                )}
              </span>
              <span className="flex items-center gap-2 text-xs text-muted-foreground">
                {j.waiting_for === "approval" && <ToneBadge tone="warning">Needs approval</ToneBadge>}
                {jobStatusText(j)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** `/quality`: the Overview. */
export function QualityHome() {
  const user = useCurrentUser();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const filters = useMemo(() => overviewFiltersFrom(params), [params]);
  const overview = useQuery({ queryKey: experienceKeys.overview(filters), queryFn: () => experienceApi.overview(filters), placeholderData: keepPreviousData });
  const sections = new Map(visibleSections(user).map((s) => [s.key, s.href]));
  const setFilter = (key: OverviewFilterKey, value: string | undefined) => {
    const next = new URLSearchParams(params.toString());
    if (value) next.set(key, value);
    else next.delete(key);
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };
  const data = overview.data;
  const missing = data ? Object.values(data.parts).some((built) => !built) : false;
  return (
    <div className="grid min-w-0 gap-4" data-testid="quality-overview">
      <OverviewFilterBar filters={filters} overview={data} onChange={setFilter} />
      {overview.isError ? (
        <ErrorState error={overview.error} title="Couldn’t load the overview" onRetry={() => void overview.refetch()} />
      ) : !data ? (
        <ListSkeleton rows={4} />
      ) : (
        <>
          <div className="grid gap-1" aria-live="polite">
            <p className="text-sm">
              <span className="font-medium">{data.recordings.toLocaleString("en-US")}</span> {data.recordings === 1 ? "recording" : "recordings"} {Object.keys(filters).length ? "match these filters" : "in your library"}.
            </p>
            {missing && <p className="text-sm text-muted-foreground">Some parts of Sonara Quality aren’t available on this server yet. Their numbers say so instead of showing zero.</p>}
          </div>
          <section aria-labelledby="quality-metrics-title" className="grid min-w-0 gap-2">
            <h2 id="quality-metrics-title" className="sr-only">
              Metrics
            </h2>
            <ul className="grid grid-cols-1 gap-2 min-[360px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-4" data-testid="quality-metrics">
              {METRIC_KEYS.map((key) => {
                const section = METRICS[key].section;
                return <MetricTile key={key} name={key} metric={data.metrics[key]} href={section ? sections.get(section) : undefined} />;
              })}
            </ul>
          </section>
          <div className="grid min-w-0 gap-4 lg:grid-cols-2">
            {data.compliance && <Compliance compliance={data.compliance} />}
            <Formats overview={data} selected={filters.codec} onSelect={(codec) => setFilter("codec", codec)} />
          </div>
          <WorkInProgress historyHref={sections.get("history") ?? null} />
        </>
      )}
    </div>
  );
}
