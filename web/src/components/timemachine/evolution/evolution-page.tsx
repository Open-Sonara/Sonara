"use client";

/**
 * Sonara Time Machine (Phase 41), W3: Taste evolution (`/time-machine/evolution`). Pick two to four periods (any kind,
 * or "now": the last 12 months) and what to compare; the comparison is kept in the address (`?periods=&dimensions=`)
 * so it can be bookmarked. Each period shows how much of it Sonara covers, and periods covered unequally get a warning
 * above everything else. Distributions are grouped bars with a table; rates and averages are tables. Differences say
 * whether they're measured or estimated, and trends that they're inferred. Share sends a frozen copy.
 */
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, GitCompareArrows, Plus, X } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useId, useMemo, useState } from "react";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { PeriodPicker } from "@/components/timemachine/shared/period-picker";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import {
  compareApi,
  compareKeys,
  coveredShare,
  DIMENSIONS,
  dimensionsFromParam,
  differenceText,
  FEATURE_ROWS,
  itemLabel,
  MAX_COMPARED,
  NOW_SPEC,
  periodColor,
  periodsFromParam,
  SCALAR_ROWS,
  unequalCoverage,
  type Comparison,
  type Dimension,
  type DimensionComparison,
} from "@/lib/timemachine/compare";
import { BASIS_LABELS } from "@/lib/timemachine/eras";
import { formatDay } from "@/lib/timemachine/format";
import { TimeMachineOff } from "../time-machine-shell";
import { GroupedBars, PeriodLegend, type GroupedBarItem } from "./grouped-bars";

function defaultPeriods(): string[] {
  return [`year:${new Date().getFullYear() - 1}`, NOW_SPEC];
}

function Slot({ index, value, onChange, onRemove }: { index: number; value: string; onChange: (spec: string) => void; onRemove: (() => void) | null }) {
  const switchId = useId();
  const now = value === NOW_SPEC;
  const [last, setLast] = useState<string | null>(now ? null : value);
  return (
    <div className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-compare-slot">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-sm font-semibold">
          <span className="size-3 rounded-[3px]" style={{ background: periodColor(index) }} aria-hidden />
          Period {index + 1}
        </p>
        {onRemove && (
          <Button variant="ghost" size="sm" onClick={onRemove} aria-label={`Remove period ${index + 1}`}>
            <X aria-hidden /> Remove
          </Button>
        )}
      </div>
      <div className="flex items-center gap-2">
        <Switch id={switchId} checked={now} onCheckedChange={(on) => onChange(on ? NOW_SPEC : (last ?? `year:${new Date().getFullYear() - 1}`))} />
        <Label htmlFor={switchId} className="text-sm font-normal">
          Now (the last 12 months)
        </Label>
      </div>
      {!now && (
        <PeriodPicker
          value={value}
          label={`Period ${index + 1}`}
          onChange={(spec) => {
            setLast(spec);
            onChange(spec);
          }}
          testId={`timemachine-compare-picker-${index}`}
        />
      )}
    </div>
  );
}

function distributionItems(dim: DimensionComparison): GroupedBarItem[] {
  if (dim.kind === "distribution") return dim.items.map((i) => ({ key: i.key, label: itemLabel(i), values: i.values.map((v) => v.share) }));
  if (dim.kind === "recordings") {
    return dim.items.map((i) => {
      const title = i.track?.title ?? i.reference?.title ?? "A recording";
      const artist = i.track?.artists?.map((a) => a.name).join(", ") ?? i.reference?.artist ?? null;
      return { key: i.key, label: artist ? `${title} — ${artist}` : title, values: i.values.map((v) => v.share) };
    });
  }
  return [];
}

function ValueTable({ title, rows, periods }: { title: string; rows: { label: string; values: string[] }[]; periods: readonly string[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border" role="region" aria-label={title} tabIndex={0}>
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{title}</caption>
        <thead className="bg-muted text-xs text-muted-foreground">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">
              Measure
            </th>
            {periods.map((p, i) => (
              <th key={i} scope="col" className="px-3 py-2 text-right font-medium">
                <span className="inline-flex items-center gap-1.5">
                  <span className="size-2.5 rounded-[2px]" style={{ background: periodColor(i) }} aria-hidden />
                  {p}
                </span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.label} className="border-t">
              <th scope="row" className="px-3 py-1.5 font-normal">
                {r.label}
              </th>
              {r.values.map((v, i) => (
                <td key={i} className="px-3 py-1.5 text-right tabular-nums">
                  {v}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DimensionView({ name, dim, periods }: { name: Dimension; dim: DimensionComparison; periods: string[] }) {
  const info = DIMENSIONS.find((d) => d.dimension === name);
  const titleId = useId();
  const names = new Map<string, string>(dim.kind === "distribution" ? dim.items.map((i) => [i.key, itemLabel(i)]) : distributionItems(dim).map((i) => [i.key, i.label]));
  let body;
  if (dim.kind === "distribution" || dim.kind === "recordings") {
    body = <GroupedBars title={info?.label ?? name} items={distributionItems(dim)} periods={periods} testId={`timemachine-compare-${name}`} />;
  } else if (dim.kind === "features") {
    body = <ValueTable title={info?.label ?? name} periods={periods} rows={FEATURE_ROWS.map((r) => ({ label: r.label, values: dim.values.map((v) => r.format(v?.[r.field] ?? null)) }))} />;
  } else {
    const rows = (SCALAR_ROWS as Record<string, { field: string; label: string; format: (v: number | null) => string }[]>)[name] ?? [];
    body = <ValueTable title={info?.label ?? name} periods={periods} rows={rows.map((r) => ({ label: r.label, values: dim.values.map((v) => r.format(typeof v?.[r.field] === "number" ? (v[r.field] as number) : null)) }))} />;
  }
  const differences = dim.differences.map((d) => differenceText(d, periods, names)).filter((t): t is string => Boolean(t));
  const coverageNotes = dim.kind === "distribution" ? dim.values.map((v, i) => (typeof v.coverage === "number" && v.coverage < 0.995 ? `${periods[i]}: known for ${Math.round(v.coverage * 100)}% of plays` : null)).filter(Boolean) : [];
  return (
    <section aria-labelledby={titleId} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid={`timemachine-compare-dimension-${name}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={titleId} className="text-base font-semibold tracking-tight">
          {info?.label ?? name}
        </h3>
        <ToneBadge tone="neutral">{BASIS_LABELS[dim.basis] ?? dim.basis}</ToneBadge>
      </div>
      {info && <p className="text-sm text-muted-foreground">{info.description}</p>}
      {body}
      {coverageNotes.length > 0 && <p className="text-xs text-muted-foreground">{coverageNotes.join(" · ")}.</p>}
      {differences.length > 0 && (
        <ul className="grid gap-1 text-sm" aria-label="Differences">
          {differences.map((t) => (
            <li key={t}>{t}</li>
          ))}
        </ul>
      )}
      {dim.trends.length > 0 && (
        <p className="text-sm text-muted-foreground">
          Inferred across the periods: {dim.trends.slice(0, 5).map((t) => `${names.get(t.key) ?? t.key} ${t.direction}`).join(", ")}.
        </p>
      )}
    </section>
  );
}

function ComparisonView({ comparison }: { comparison: Comparison }) {
  const periods = comparison.periods.map((p) => p.label);
  const warning = unequalCoverage(comparison.periods);
  return (
    <div className="grid min-w-0 gap-4" data-testid="timemachine-comparison">
      {warning && (
        <div className="flex items-start gap-3 rounded-xl border border-warning/50 bg-warning/10 p-4 text-sm" data-testid="timemachine-unequal-coverage">
          <AlertTriangle className="mt-0.5 size-5 shrink-0 text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" aria-hidden />
          <p>
            <strong>Unequal coverage.</strong> {warning}
          </p>
        </div>
      )}
      <section aria-labelledby="timemachine-compare-periods" className="grid gap-3 rounded-2xl border bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="timemachine-compare-periods" className="text-base font-semibold tracking-tight">
            The periods
          </h3>
          <ShareButton subject={{ kind: "comparison", id: comparison.id }} name={periods.join(" and ")} size="sm" />
        </div>
        <PeriodLegend periods={periods} />
        <ul className="grid gap-3 md:grid-cols-2">
          {comparison.periods.map((p, i) => {
            const share = coveredShare(p);
            return (
              <li key={i} className="grid gap-1.5 rounded-xl border p-3 text-sm" data-testid="timemachine-compare-period">
                <p className="flex items-center gap-2 font-medium">
                  <span className="size-3 rounded-[3px]" style={{ background: periodColor(i) }} aria-hidden />
                  {p.label}
                </p>
                <p className="text-muted-foreground">
                  {formatDay(p.start_day)} – {formatDay(p.end_day)} · {p.totals.plays.toLocaleString("en-US")} plays
                  {share !== null ? ` · ${Math.round(share * 100)}% of days covered` : ""}
                </p>
                <CoverageNote coverage={p.coverage} label={p.label} />
              </li>
            );
          })}
        </ul>
        {comparison.warnings.length > 0 && <CoverageNote warnings={comparison.warnings} variant="expanded" />}
      </section>
      {DIMENSIONS.filter((d) => comparison.dimensions[d.dimension]).map((d) => (
        <DimensionView key={d.dimension} name={d.dimension} dim={comparison.dimensions[d.dimension] as DimensionComparison} periods={periods} />
      ))}
    </div>
  );
}

export function EvolutionPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const asked = periodsFromParam(params.get("periods"));
  const askedDimensions = useMemo(() => dimensionsFromParam(params.get("dimensions")), [params]);
  const [slots, setSlots] = useState<{ id: number; spec: string }[]>(() => (asked.length ? asked : defaultPeriods()).map((spec, id) => ({ id, spec })));
  const [nextId, setNextId] = useState(MAX_COMPARED);
  const specs = slots.map((s) => s.spec);
  const [dimensions, setDimensions] = useState<Dimension[]>(askedDimensions);
  const comparison = useQuery({
    queryKey: compareKeys.compare(asked, askedDimensions),
    queryFn: () => compareApi.compare(asked, askedDimensions),
    enabled: asked.length >= 2,
    retry: retryUnlessDisabled,
    staleTime: 5 * 60_000,
  });
  const run = () => {
    const next = new URLSearchParams({ periods: specs.join(","), dimensions: dimensions.join(",") });
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };
  const same = new Set(specs).size !== specs.length;
  if (comparison.isError && disabledReason(comparison.error)) return <TimeMachineOff reason={disabledReason(comparison.error)!} />;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-evolution">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Taste evolution</h2>
        <p className="max-w-prose text-sm text-muted-foreground">Compare what you played in two to four periods. Rates are per day Sonara covers, so periods with gaps aren’t diluted, and each period says how much of it is known.</p>
      </div>
      <form
        className="grid min-w-0 gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (!same && dimensions.length) run();
        }}
      >
        <div className="grid min-w-0 gap-3 lg:grid-cols-2">
          {slots.map((slot, i) => (
            <Slot
              key={slot.id}
              index={i}
              value={slot.spec}
              onChange={(next) => setSlots((s) => s.map((x) => (x.id === slot.id ? { ...x, spec: next } : x)))}
              onRemove={slots.length > 2 ? () => setSlots((s) => s.filter((x) => x.id !== slot.id)) : null}
            />
          ))}
        </div>
        {slots.length < MAX_COMPARED && (
          <Button
            type="button"
            variant="outline"
            className="justify-self-start"
            onClick={() => {
              setSlots((s) => [...s, { id: nextId, spec: `year:${new Date().getFullYear() - s.length}` }]);
              setNextId((n) => n + 1);
            }}
          >
            <Plus aria-hidden /> Add a period
          </Button>
        )}
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Compare</legend>
          <div className="grid gap-2 min-[420px]:grid-cols-2 lg:grid-cols-3">
            {DIMENSIONS.map((d) => {
              const id = `timemachine-dimension-${d.dimension}`;
              return (
                <div key={d.dimension} className="flex items-start gap-2">
                  <Checkbox
                    id={id}
                    checked={dimensions.includes(d.dimension)}
                    onCheckedChange={(on) => setDimensions((list) => (on === true ? DIMENSIONS.map((x) => x.dimension).filter((x) => x === d.dimension || list.includes(x)) : list.filter((x) => x !== d.dimension)))}
                    className="mt-0.5"
                  />
                  <Label htmlFor={id} className="text-sm font-normal">
                    {d.label}
                  </Label>
                </div>
              );
            })}
          </div>
        </fieldset>
        {same && <p className="text-sm text-destructive">Choose different periods.</p>}
        {dimensions.length === 0 && <p className="text-sm text-destructive">Choose at least one thing to compare.</p>}
        <Button type="submit" className="justify-self-start" disabled={same || dimensions.length === 0 || comparison.isFetching} data-testid="timemachine-compare-run">
          <GitCompareArrows aria-hidden /> {comparison.isFetching ? "Comparing…" : "Compare"}
        </Button>
      </form>
      {asked.length >= 2 &&
        (comparison.isPending ? (
          <div role="status" aria-live="polite" className="grid gap-2">
            <span className="text-sm text-muted-foreground">Comparing…</span>
            <ListSkeleton rows={3} />
          </div>
        ) : comparison.isError ? (
          <ErrorState error={comparison.error} title="Couldn’t compare these periods" onRetry={() => void comparison.refetch()} />
        ) : (
          <ComparisonView comparison={comparison.data} />
        ))}
    </div>
  );
}
