"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { BarChart3, FileDown } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { InsightsLink } from "@/components/insights/insights-link";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { TIER_LABELS, asSentence, formatCost, formatCount, formatPercent, hitRatio, latestStored } from "@/lib/storage/location-display";
import { DIMENSION_LABELS, MEASUREMENT_LABELS, PERIOD_OPTIONS, validateCustomPeriod } from "@/lib/storage/metering";
import type { LocationUsage, StorageReportFile, TransferDimension, UsagePeriod, UsageReport } from "@/lib/storage/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "../settings-section";
import { BudgetEditor } from "./budget-editor";
import { BreakdownTable, BudgetSummary, EnforcementSections, EnforcementTable, MeasuredFact, ProviderCostsCard } from "./cloud-usage-parts";
import { ColumnChart, type ColumnDatum } from "./column-chart";
import { AdvancedSection } from "./location-fields";
import { locationHref } from "./storage-overview";
import { Fact, Segmented, StorageNotice } from "./storage-parts";

const ALL = "__all";
const REPORT_DIMENSIONS: TransferDimension[] = ["day", "provider", "location", "user", "device", "media_type", "traffic_class", "delivery", "network"];

function dayLabels(day: string): { label: string; longLabel: string } {
  const date = new Date(`${day}T12:00:00`);
  if (Number.isNaN(date.getTime())) return { label: day, longLabel: day };
  return {
    label: new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" }).format(date),
    longLabel: new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric" }).format(date),
  };
}

/** The daily series the chart shows: estimated cost when prices are set, otherwise downloads. */
export function usageSeries(usage: Pick<LocationUsage, "days">): { kind: "cost" | "downloaded"; data: ColumnDatum[] } {
  const priced = usage.days.some((d) => d.estimated_cost != null);
  return {
    kind: priced ? "cost" : "downloaded",
    data: usage.days.map((d) => ({ key: d.day, ...dayLabels(d.day), value: priced ? d.estimated_cost : d.downloaded_bytes })),
  };
}

function LocationUsageCard({ usage, currency, days }: { usage: LocationUsage; currency: string | null; days: number }) {
  const t = usage.totals;
  const series = usageSeries(usage);
  const priced = series.kind === "cost";
  const ratio = hitRatio(t.cache_hits, t.cache_misses);
  const th = usage.thresholds ?? {};
  const money = usage.currency ?? currency;
  const writes = Math.max(0, t.requests_class_a - (t.requests_list ?? 0) - (t.requests_restore ?? 0));
  return (
    <section className="grid min-w-0 gap-4 rounded-2xl border bg-card p-5 md:p-6" aria-labelledby={`usage-${usage.location.id}`} data-testid="location-usage-card">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h3 id={`usage-${usage.location.id}`} className="text-base font-semibold tracking-tight break-words">
          <Link href={locationHref(usage.location.id)} className="underline-offset-4 hover:underline">
            {usage.location.name}
          </Link>
        </h3>
        <ToneBadge tone="neutral">{TIER_LABELS[usage.location.tier]}</ToneBadge>
        {usage.pricing_source === "location" && <ToneBadge tone="neutral">Its own prices</ToneBadge>}
        {usage.background_restricted && <ToneBadge tone="warning">Background work paused</ToneBadge>}
      </header>

      {priced ? (
        <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3" data-testid="usage-estimates">
          <Fact label="Estimated, this billing period">{formatCost(usage.month_to_date_estimate, money)}</Fact>
          <Fact label="Estimated for the whole period">{formatCost(usage.projected_month_estimate, money)}</Fact>
          <Fact label={`Estimated, these ${days} days`}>{formatCost(t.estimated_cost, money)}</Fact>
        </dl>
      ) : (
        <p className="text-sm text-muted-foreground" data-testid="usage-no-prices">
          No prices set, so there’s no cost estimate. Add your prices to the location’s provider, or to{" "}
          <Link href={locationHref(usage.location.id)} className="font-medium text-foreground underline underline-offset-4">
            the location’s settings
          </Link>
          .
        </p>
      )}

      <ColumnChart
        title={priced ? "Estimated cost per day" : "Downloaded per day"}
        description={priced ? "From Sonara’s own counts, direct streaming’s estimates and your prices." : "Data Sonara downloaded from this location, including playback through Sonara."}
        data={series.data}
        format={(v) => (priced ? formatCost(v, money) : formatBytes(v))}
        valueHeading={priced ? "Estimated cost" : "Downloaded"}
        emptyText="Nothing counted in this period yet."
      />

      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact label="Stored">{formatBytes(latestStored(usage.days) ?? t.stored_bytes)}</Fact>
        <Fact label="Uploaded">{formatBytes(t.uploaded_bytes)}</Fact>
        <Fact label="Downloaded by Sonara">{formatBytes(t.downloaded_bytes)}</Fact>
        {(t.direct_estimated_bytes ?? 0) > 0 && <Fact label="Direct links (estimated)">{formatBytes(t.direct_estimated_bytes ?? 0)}</Fact>}
        <Fact label="Cache hit ratio">{formatPercent(ratio)}</Fact>
        <Fact label="Write requests">{formatCount(writes)}</Fact>
        <Fact label="List requests">{formatCount(t.requests_list ?? 0)}</Fact>
        <Fact label="Read requests">{formatCount(t.requests_class_b)}</Fact>
        <Fact label="Replication">{formatBytes(t.replication_bytes)}</Fact>
        <Fact label="Migration">{formatBytes(t.migration_bytes)}</Fact>
      </dl>

      <div className="grid gap-2">
        <h4 className="text-sm font-medium">Warnings and limits</h4>
        <ul className="grid gap-0.5 text-sm text-muted-foreground">
          <li>{th.monthly_cost_warning != null ? `Warn when the billing period’s estimate passes ${formatCost(th.monthly_cost_warning, money)}.` : "No cost warning."}</li>
          <li>
            {th.daily_egress_gb_limit != null
              ? `Daily download limit: ${th.daily_egress_gb_limit} GB (${th.count_estimated ? "direct streaming counted as estimated" : "direct streaming not counted"}).`
              : "No daily download limit."}
          </li>
          <li>{th.restrict_background ? "Background work pauses above the limits." : "Background work isn’t paused above the limits."}</li>
        </ul>
        {usage.background_restricted ? (
          <StorageNotice tone="warning" testId="usage-restricted">
            Background work is paused{usage.restricted_reason ? `: ${asSentence(usage.restricted_reason)}` : "."} Playback still works.
          </StorageNotice>
        ) : (
          <p className="text-xs text-muted-foreground">Background work runs normally.</p>
        )}
      </div>
    </section>
  );
}

function DimensionCheckbox({ dim, checked, onChange }: { dim: TransferDimension; checked: boolean; onChange: (on: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex items-center gap-2">
      <Checkbox id={id} checked={checked} onCheckedChange={(v) => onChange(v === true)} />
      <Label htmlFor={id} className="text-sm font-normal">
        {DIMENSION_LABELS[dim]}
      </Label>
    </div>
  );
}

function download(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** Export: a report for the chosen period, with transfers grouped by the chosen dimensions (JSON and CSV). */
function ReportExport({ period, start, end }: { period: UsagePeriod; start: string; end: string }) {
  const [file, setFile] = useState<StorageReportFile | null>(null);
  const [dims, setDims] = useState<TransferDimension[]>(["provider", "user", "delivery"]);
  const create = useMutation({
    mutationFn: () => storageApi.createReport({ period, start: period === "custom" ? start : undefined, end: period === "custom" ? end : undefined, dimensions: dims }),
    onSuccess: (f) => {
      setFile(f);
      download(f.url); // start the download right away; the links below stay for another try
      toast.success("Storage report created.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t create the report.")),
  });
  return (
    <div className="grid gap-3" data-testid="usage-export">
      <fieldset className="grid gap-2">
        <legend className="text-sm font-medium">Group transfers by</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {REPORT_DIMENSIONS.map((d) => (
            <DimensionCheckbox key={d} dim={d} checked={dims.includes(d)} onChange={(on) => setDims((cur) => (on ? [...cur, d] : cur.filter((x) => x !== d)))} />
          ))}
        </div>
      </fieldset>
      <Button variant="outline" className="justify-self-start" onClick={() => create.mutate()} disabled={create.isPending || dims.length === 0} data-testid="usage-report">
        <FileDown aria-hidden /> {create.isPending ? "Creating…" : "Download a report"}
      </Button>
      {file && (
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs" data-testid="usage-report-link">
          <span className="text-muted-foreground">Report from {formatDateTime(file.created_at)}:</span>
          <a href={file.url} download className="font-medium text-brand-text underline underline-offset-4">
            JSON
          </a>
          {file.csv_url && (
            <a href={file.csv_url} download className="font-medium text-brand-text underline underline-offset-4">
              Usage CSV
            </a>
          )}
          {file.transfers_csv_url && (
            <a href={file.transfers_csv_url} download className="font-medium text-brand-text underline underline-offset-4">
              Transfers CSV
            </a>
          )}
        </p>
      )}
    </div>
  );
}

function Overview({ report }: { report: UsageReport }) {
  const transfer = report.transfer;
  const cache = report.cache;
  const ops = report.operations;
  const priced = report.locations.filter((l) => l.month_to_date_estimate != null);
  return (
    <SettingsSection title="Totals" id="usage-overall" description={report.period ? `${report.period.start} to ${report.period.end}.` : undefined}>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3" data-testid="usage-totals">
        {transfer && (
          <>
            <MeasuredFact label="Transferred to listeners" measurement="exact" testId="usage-total-exact">
              {formatBytes(transfer.totals.exact_bytes)}
            </MeasuredFact>
            <MeasuredFact label="Direct links" measurement="estimated" testId="usage-total-estimated">
              {formatBytes(transfer.totals.estimated_bytes)}
            </MeasuredFact>
            <MeasuredFact label="From cloud providers" measurement="mixed">
              {formatBytes(transfer.cloud.exact_bytes + transfer.cloud.estimated_bytes)}
            </MeasuredFact>
          </>
        )}
        <MeasuredFact label="Cache hit ratio" measurement="exact">
          {formatPercent(cache?.hit_ratio ?? report.cache_hit_ratio)}
        </MeasuredFact>
        {cache && (
          <MeasuredFact label="Saved by the cache" measurement="estimated" testId="usage-saved">
            {formatBytes(cache.estimated_bytes_saved)}
          </MeasuredFact>
        )}
        <MeasuredFact label="Estimated, this billing period" measurement="estimated">
          {priced.length ? formatCost(priced.reduce((sum, l) => sum + (l.month_to_date_estimate ?? 0), 0), report.currency) : "No prices set"}
        </MeasuredFact>
        {ops && (
          <>
            <MeasuredFact label="Read requests" measurement="exact">
              {formatCount(ops.read)}
            </MeasuredFact>
            <MeasuredFact label="Write and list requests" measurement="exact">
              {formatCount(ops.write + ops.list)}
            </MeasuredFact>
            <MeasuredFact label="Signed links handed out" measurement="exact">
              {formatCount(ops.signed_links)}
            </MeasuredFact>
          </>
        )}
        {report.replication && (
          <MeasuredFact label="Replication and migration" measurement="exact">
            {formatBytes(report.replication.replication_bytes + report.replication.migration_bytes)}
          </MeasuredFact>
        )}
      </dl>
      {transfer && (
        <ColumnChart
          title="Transferred per day"
          description="Exact bytes plus direct streaming’s estimates."
          data={transfer.daily.map((d) => ({ key: d.day, ...dayLabels(d.day), value: d.exact_bytes + d.estimated_bytes }))}
          format={(v) => formatBytes(v)}
          valueHeading="Transferred"
          emptyText="Nothing transferred in this period yet."
        />
      )}
    </SettingsSection>
  );
}

export function UsagePage() {
  const [period, setPeriod] = useState<UsagePeriod>("month");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [locationId, setLocationId] = useState(ALL);
  const customProblem = period === "custom" ? validateCustomPeriod(start, end) : null;
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations() });
  const providers = useQuery({ queryKey: storageKeys.providers, queryFn: storageApi.providers });
  const usage = useQuery({
    queryKey: storageKeys.usage(period, locationId, period === "custom" ? start : "", period === "custom" ? end : ""),
    queryFn: () =>
      storageApi.usage({ period, location_id: locationId === ALL ? undefined : locationId, start: period === "custom" ? start : undefined, end: period === "custom" ? end : undefined }),
    enabled: customProblem === null,
  });
  const remote = (locations.data?.items ?? []).filter((l) => l.provider.kind !== "local");
  const report = usage.data;
  const days = report?.days ?? (period === "day" ? 1 : period === "week" ? 7 : 30);
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Cloud Usage" description="What Sonara stored, transferred and requested, by provider, user and device, counted by Sonara itself; estimated costs against your budget; and how each location’s limits can be enforced." actions={<InsightsLink page="costs" />} />
      <StorageNotice tone="info" title="Every cost here is estimated" testId="usage-estimated-note">
        Estimated costs use your prices; Sonara can’t see your bill. Providers round, bundle and discount in ways Sonara doesn’t know about. Each figure says whether it was counted exactly, estimated (direct streaming links, costs, savings) or entered from a bill.
      </StorageNotice>
      <div className="flex flex-wrap items-end gap-4">
        <div className="grid gap-1.5">
          <span className="text-sm font-medium" id="usage-period-label">
            Period
          </span>
          <Segmented label="Period" value={period} onChange={setPeriod} options={PERIOD_OPTIONS} testId="usage-period" />
        </div>
        {period === "custom" && (
          <>
            <FormField label="First day" error={customProblem && !start ? customProblem : undefined}>
              {(c) => <Input {...c} type="date" value={start} onChange={(e) => setStart(e.target.value)} data-testid="usage-start" />}
            </FormField>
            <FormField label="Last day" error={customProblem && start ? customProblem : undefined}>
              {(c) => <Input {...c} type="date" value={end} onChange={(e) => setEnd(e.target.value)} data-testid="usage-end" />}
            </FormField>
          </>
        )}
        <FormField label="Location" className="min-w-0 sm:w-64">
          {(c) => <SelectField {...c} value={locationId} onValueChange={setLocationId} options={[{ value: ALL, label: "All locations" }, ...remote.map((l) => ({ value: l.id, label: l.name }))]} />}
        </FormField>
      </div>
      {customProblem ? (
        <p className="text-sm text-muted-foreground">Choose a first and last day to see that period.</p>
      ) : usage.isPending ? (
        <ListSkeleton rows={3} />
      ) : usage.isError ? (
        <ErrorState error={usage.error} title="Couldn’t load usage" onRetry={() => void usage.refetch()} />
      ) : report && report.locations.length === 0 ? (
        <EmptyState icon={BarChart3} title="Nothing to report yet" description="Usage is counted for storage locations. A server without remote storage transfers nothing to the cloud." />
      ) : (
        report && (
          <div className="grid gap-4">
            <Overview report={report} />
            {report.measurements && (
              <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground" aria-label="What the badges mean" data-testid="usage-measurements">
                {Object.entries(report.measurements).map(([k, text]) => (
                  <li key={k}>
                    <span className="font-medium text-foreground">{MEASUREMENT_LABELS[k as keyof typeof MEASUREMENT_LABELS]}:</span> {text}
                  </li>
                ))}
              </ul>
            )}
            {report.transfer && (
              <SettingsSection title="Transfer" id="usage-transfer" description="Bytes delivered to listeners. Direct links are estimated when Sonara signs them: it never sees those bytes, and a link works for anyone who has it until it expires.">
                <div className="grid gap-6 lg:grid-cols-2">
                  <BreakdownTable title="By provider" groups={report.transfer.by_provider} dim="provider" testId="usage-by-provider" />
                  <BreakdownTable title="By user" groups={report.transfer.by_user} dim="user" testId="usage-by-user" />
                  <BreakdownTable title="By device" groups={report.transfer.by_device} dim="device" testId="usage-by-device" />
                  <BreakdownTable title="Audio and video" groups={report.transfer.by_media_type} dim="media_type" testId="usage-by-media" />
                  <BreakdownTable title="By delivery" groups={report.transfer.by_delivery} dim="delivery" testId="usage-by-delivery" />
                  <BreakdownTable title="Local and remote listeners" groups={report.transfer.by_network} dim="network" testId="usage-by-network" />
                  <BreakdownTable title="By purpose" groups={report.transfer.by_traffic_class} dim="traffic_class" testId="usage-by-purpose" />
                </div>
              </SettingsSection>
            )}
            {report.providers && report.providers.length > 0 && (
              <div className="grid gap-4" data-testid="usage-providers">
                <h3 className="text-base font-semibold tracking-tight">Estimated costs by provider</h3>
                {report.providers.map((p) => (
                  <ProviderCostsCard key={p.id} provider={p} />
                ))}
              </div>
            )}
            {report.budget && (
              <SettingsSection title="Budget and alerts" id="usage-budget">
                <BudgetSummary budget={report.budget} currency={report.currency} />
                <AdvancedSection title="Change the budget and alerts" testId="budget-section">
                  <BudgetEditor providers={providers.data?.items ?? []} locations={locations.data?.items ?? []} />
                </AdvancedSection>
              </SettingsSection>
            )}
            {(report.enforcement || report.allowances) && (
              <SettingsSection title="Quota enforcement" id="usage-enforcement" description="Strict: Sonara or a managed gateway sees every byte, so limits hold. Estimated: direct links, which can only be counted when they’re signed.">
                {report.enforcement && <EnforcementTable entries={report.enforcement} />}
                {report.allowances && report.active_streams && report.abnormal && (
                  <EnforcementSections report={{ allowances: report.allowances, active_streams: report.active_streams, abnormal: report.abnormal }} />
                )}
              </SettingsSection>
            )}
            <h3 className="text-base font-semibold tracking-tight">By location</h3>
            {report.locations.map((l) => (
              <LocationUsageCard key={l.location.id} usage={l} currency={report.currency} days={days} />
            ))}
            <SettingsSection title="Export" id="usage-export-section" description="The chosen period as JSON, a usage CSV per location and day, and a transfers CSV grouped as you choose.">
              <ReportExport period={period} start={start} end={end} />
            </SettingsSection>
          </div>
        )
      )}
    </div>
  );
}
