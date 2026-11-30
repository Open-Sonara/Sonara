"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { BarChart3, FileDown } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { TIER_LABELS, asSentence, formatCost, formatCount, formatPercent, hitRatio, latestStored } from "@/lib/storage/location-display";
import type { LocationUsage, StorageReportFile } from "@/lib/storage/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "../settings-section";
import { ColumnChart, type ColumnDatum } from "./column-chart";
import { locationHref } from "./storage-overview";
import { Fact, Segmented, StorageNotice } from "./storage-parts";

const ALL = "__all";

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
  return (
    <section className="grid min-w-0 gap-4 rounded-2xl border bg-card p-5 md:p-6" aria-labelledby={`usage-${usage.location.id}`} data-testid="location-usage-card">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h3 id={`usage-${usage.location.id}`} className="text-base font-semibold tracking-tight break-words">
          <Link href={locationHref(usage.location.id)} className="underline-offset-4 hover:underline">
            {usage.location.name}
          </Link>
        </h3>
        <ToneBadge tone="neutral">{TIER_LABELS[usage.location.tier]}</ToneBadge>
        {usage.background_restricted && <ToneBadge tone="warning">Background work paused</ToneBadge>}
      </header>

      {priced ? (
        <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3" data-testid="usage-estimates">
          <Fact label="Estimated, month to date">{formatCost(usage.month_to_date_estimate, currency)}</Fact>
          <Fact label="Estimated for the whole month">{formatCost(usage.projected_month_estimate, currency)}</Fact>
          <Fact label={`Estimated, last ${days} days`}>{formatCost(t.estimated_cost, currency)}</Fact>
        </dl>
      ) : (
        <p className="text-sm text-muted-foreground" data-testid="usage-no-prices">
          No prices set, so there’s no cost estimate.{" "}
          <Link href={locationHref(usage.location.id)} className="font-medium text-foreground underline underline-offset-4">
            Add your prices
          </Link>{" "}
          in the location’s settings.
        </p>
      )}

      <ColumnChart
        title={priced ? "Estimated cost per day" : "Downloaded per day"}
        description={priced ? "From Sonara’s own counts and your prices." : "Data Sonara downloaded from this location, including playback through Sonara."}
        data={series.data}
        format={(v) => (priced ? formatCost(v, currency) : formatBytes(v))}
        valueHeading={priced ? "Estimated cost" : "Downloaded"}
        emptyText="Nothing counted in this period yet."
      />

      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact label="Stored">{formatBytes(latestStored(usage.days) ?? t.stored_bytes)}</Fact>
        <Fact label="Uploaded">{formatBytes(t.uploaded_bytes)}</Fact>
        <Fact label="Downloaded">{formatBytes(t.downloaded_bytes)}</Fact>
        <Fact label="Cache hit ratio">{formatPercent(ratio)}</Fact>
        <Fact label="Write and list requests">{formatCount(t.requests_class_a)}</Fact>
        <Fact label="Read requests">{formatCount(t.requests_class_b)}</Fact>
        <Fact label="Replication">{formatBytes(t.replication_bytes)}</Fact>
        <Fact label="Migration">{formatBytes(t.migration_bytes)}</Fact>
      </dl>

      <div className="grid gap-2">
        <h4 className="text-sm font-medium">Warnings and limits</h4>
        <ul className="grid gap-0.5 text-sm text-muted-foreground">
          <li>{th.monthly_cost_warning != null ? `Warn when the month’s estimate passes ${formatCost(th.monthly_cost_warning, currency)}.` : "No monthly cost warning."}</li>
          <li>{th.daily_egress_gb_limit != null ? `Daily download limit: ${th.daily_egress_gb_limit} GB.` : "No daily download limit."}</li>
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

function ReportButton() {
  const [file, setFile] = useState<StorageReportFile | null>(null);
  const create = useMutation({
    mutationFn: storageApi.createReport,
    onSuccess: (f) => {
      setFile(f);
      // Start the download right away; the link below stays for another try.
      const a = document.createElement("a");
      a.href = f.url;
      a.download = "";
      a.rel = "noopener";
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast.success("Storage report created.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t create the report.")),
  });
  return (
    <div className="grid justify-items-start gap-1">
      <Button variant="outline" onClick={() => create.mutate()} disabled={create.isPending} data-testid="usage-report">
        <FileDown aria-hidden /> {create.isPending ? "Creating…" : "Download a storage report"}
      </Button>
      {file && (
        <a href={file.url} download className="text-xs font-medium text-brand-text underline-offset-4 hover:underline" data-testid="usage-report-link">
          Report from {formatDateTime(file.created_at)} (JSON and CSV)
        </a>
      )}
    </div>
  );
}

export function UsagePage() {
  const [days, setDays] = useState(30);
  const [locationId, setLocationId] = useState(ALL);
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations() });
  const usage = useQuery({
    queryKey: storageKeys.usage(days, locationId),
    queryFn: () => storageApi.usage({ days, location_id: locationId === ALL ? undefined : locationId }),
  });
  const remote = (locations.data?.items ?? []).filter((l) => l.provider.kind !== "local");
  const report = usage.data;
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Usage and costs" description="What Sonara stored, transferred and requested at each remote location, counted by Sonara itself." actions={<ReportButton />} />
      <StorageNotice tone="info" title="Every cost here is estimated" testId="usage-estimated-note">
        Estimated costs use your prices; Sonara can’t see your bill. Providers round, bundle and discount in ways Sonara doesn’t know about.
      </StorageNotice>
      <div className="flex flex-wrap items-end gap-4">
        <div className="grid gap-1.5">
          <span className="text-sm font-medium" id="usage-period-label">
            Period
          </span>
          <Segmented
            label="Period"
            value={days}
            onChange={setDays}
            options={[
              { value: 7, label: "7 days" },
              { value: 30, label: "30 days" },
              { value: 90, label: "90 days" },
            ]}
            testId="usage-period"
          />
        </div>
        <FormField label="Location" className="min-w-0 sm:w-64">
          {(c) => <SelectField {...c} value={locationId} onValueChange={setLocationId} options={[{ value: ALL, label: "All locations" }, ...remote.map((l) => ({ value: l.id, label: l.name }))]} />}
        </FormField>
      </div>
      {usage.isPending ? (
        <ListSkeleton rows={3} />
      ) : usage.isError ? (
        <ErrorState error={usage.error} title="Couldn’t load usage" onRetry={() => void usage.refetch()} />
      ) : report && report.locations.length === 0 ? (
        <EmptyState icon={BarChart3} title="Nothing to report yet" description="Usage is counted for remote storage locations. Folders on this server cost nothing extra, so they aren’t listed." />
      ) : (
        report && (
          <div className="grid gap-4">
            <SettingsSection title="All locations" id="usage-overall">
              <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                <Fact label="Cache hit ratio">{formatPercent(report.cache_hit_ratio)}</Fact>
                <Fact label="Locations">{formatCount(report.locations.length)}</Fact>
                <Fact label="Estimated, month to date">
                  {report.locations.some((l) => l.month_to_date_estimate != null)
                    ? formatCost(
                        report.locations.reduce((sum, l) => sum + (l.month_to_date_estimate ?? 0), 0),
                        report.currency,
                      )
                    : "No prices set"}
                </Fact>
              </dl>
            </SettingsSection>
            {report.locations.map((l) => (
              <LocationUsageCard key={l.location.id} usage={l} currency={report.currency} days={days} />
            ))}
          </div>
        )
      )}
    </div>
  );
}
