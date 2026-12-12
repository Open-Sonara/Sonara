"use client";

/**
 * Sonara Vault (Phase 40), W1: reports (`/vault/reports`, vault.manage): make one (kind and period; the last 7 days
 * when no dates are given, at most 366 days), the list newest first, and a report's contents (`?id=`): backups,
 * protection, restore tests or storage usage over its period. Costs in a usage report are estimates.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, FileChartColumn } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount, formatMoney, formatSeconds } from "@/lib/vault/format";
import { ALERT_LABELS, HEALTH_LABELS, humanize, JOB_STATUS_LABELS, label, OPERATION_STATUS_LABELS, ORIGIN_LABELS, POINT_KIND_LABELS, POINT_STATUS_LABELS, REPORT_KIND_LABELS, SEVERITY_LABELS, VERIFICATION_RESULT_LABELS } from "@/lib/vault/labels";
import { REPORT_KINDS, type ReportKind, type VaultReport } from "@/lib/vault/types";
import { formatBytes, formatDate, formatDateTime } from "@/lib/utils/format";
import { Facts, Panel, QueryState, Section, VaultPage } from "./shared";
import { dayBound } from "./points";

type Counts = Record<string, number>;

/** "3 completed, 1 failed" from a count map, with labels; "none" when empty. */
export function countsText(counts: Counts | undefined | null, labels: Record<string, string> = {}): string {
  const entries = Object.entries(counts ?? {}).filter(([, n]) => n > 0);
  if (entries.length === 0) return "None";
  return entries.map(([key, n]) => `${formatCount(n)} ${label(labels, key).toLowerCase()}`).join(", ");
}

function at(value: unknown): string {
  return typeof value === "string" ? formatDateTime(value) : "Never";
}

function BackupSummary({ data }: { data: Record<string, unknown> }) {
  const backups = (data.backups ?? {}) as { by_status?: Counts };
  const points = (data.points ?? {}) as { by_status?: Counts; complete_by_kind?: Counts; bytes_new?: number; objects_new?: number };
  const verifications = (data.verifications ?? {}) as { by_status?: Counts };
  const destinations = (data.destinations ?? []) as { id: string; name: string; health: string; enabled: boolean }[];
  return (
    <Facts
      items={[
        ["Backups", countsText(backups.by_status, JOB_STATUS_LABELS)],
        ["Recovery points", countsText(points.by_status, POINT_STATUS_LABELS)],
        ["Complete points by kind", countsText(points.complete_by_kind, POINT_KIND_LABELS)],
        ["New data stored", `${formatBytes(points.bytes_new ?? 0)} in ${formatCount(points.objects_new ?? 0)} objects`],
        ["Verifications", countsText(verifications.by_status, VERIFICATION_RESULT_LABELS)],
        ["Last successful backup", at(data.last_successful_backup_at)],
        ["Last verified", at(data.last_verified_at)],
        ["Open alerts now", countsText(data.open_alerts as Counts, SEVERITY_LABELS)],
        ["Alerts opened in the period", countsText(data.alerts_opened as Counts, ALERT_LABELS)],
        ["Destinations", destinations.map((d) => `${d.name}: ${d.enabled ? label(HEALTH_LABELS, d.health).toLowerCase() : "turned off"}`).join("; ") || "None"],
      ]}
    />
  );
}

function ProtectionReport({ data }: { data: Record<string, unknown> }) {
  const ops = (data.operations ?? {}) as { by_status?: Counts; by_kind?: { kind: string; label: string; total: number; blocked: number; overridden: number }[]; blocked?: number; overridden?: number };
  const audio = (data.audio ?? {}) as { present?: number; protected?: number; unprotected?: number };
  return (
    <div className="grid gap-4">
      <Facts
        items={[
          ["Protected operations", countsText(ops.by_status, OPERATION_STATUS_LABELS)],
          ["Blocked", formatCount(ops.blocked ?? 0)],
          ["Went ahead without protection", formatCount(ops.overridden ?? 0)],
          ["Audio files with a copy", `${formatCount(audio.protected ?? 0)} of ${formatCount(audio.present ?? 0)}`],
          ["Recoverable deleted items", formatCount(data.recoverable_deleted_items as number)],
          ["Points made before operations", formatCount(data.operation_points as number)],
        ]}
      />
      {(ops.by_kind ?? []).length > 0 && (
        <ul className="grid gap-1 text-sm">
          {(ops.by_kind ?? []).map((k) => (
            <li key={k.kind}>
              {k.label}: {formatCount(k.total)}
              {k.blocked ? `, ${formatCount(k.blocked)} blocked` : ""}
              {k.overridden ? `, ${formatCount(k.overridden)} without protection` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RestoreTestReport({ data }: { data: Record<string, unknown> }) {
  const tests = (data.tests ?? {}) as { by_status?: Counts; by_scope?: Counts; average_duration_s?: number | null; media_sampled?: number; media_ok?: number };
  const restores = (data.restores ?? {}) as { by_state?: Counts };
  return (
    <Facts
      items={[
        ["Restore tests", countsText(tests.by_status, VERIFICATION_RESULT_LABELS)],
        ["By scope", countsText(tests.by_scope)],
        ["Average time", tests.average_duration_s == null ? "Not measured" : formatSeconds(tests.average_duration_s)],
        ["Media files sampled", `${formatCount(tests.media_ok ?? 0)} of ${formatCount(tests.media_sampled ?? 0)} restored correctly`],
        ["Last passed test", at(data.last_passed_at)],
        ["Restores", countsText(restores.by_state)],
      ]}
    />
  );
}

function UsageReport({ data }: { data: Record<string, unknown> }) {
  const destinations = (data.destinations ?? []) as { id: string; name: string; stored_bytes: number; objects: number; bytes_uploaded: number; bytes_downloaded: number; requests: number; estimated_cost: Record<string, number> }[];
  const dedup = (data.deduplication ?? {}) as { bytes_referenced?: number; bytes_written?: number; bytes_saved?: number };
  return (
    <div className="grid gap-4">
      <Facts
        items={[
          ["Stored now", formatBytes(data.stored_bytes as number)],
          ["Saved by deduplication", `${formatBytes(dedup.bytes_saved ?? 0)} (${formatBytes(dedup.bytes_referenced ?? 0)} referenced, ${formatBytes(dedup.bytes_written ?? 0)} written)`],
        ]}
      />
      <ul className="grid gap-2 text-sm">
        {destinations.map((d) => {
          const costs = Object.entries(d.estimated_cost ?? {});
          return (
            <li key={d.id} className="rounded-lg border px-3 py-2">
              <p className="font-medium">{d.name}</p>
              <p className="text-muted-foreground">
                {formatBytes(d.stored_bytes)} in {formatCount(d.objects)} objects · {formatBytes(d.bytes_uploaded)} sent, {formatBytes(d.bytes_downloaded)} read, {formatCount(d.requests)} requests
                {costs.length ? ` · about ${costs.map(([cur, amount]) => formatMoney(amount, cur === "?" ? null : cur)).join(" + ")} (estimate)` : " · no cost estimate"}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function ReportContents({ report }: { report: VaultReport }) {
  switch (report.kind) {
    case "backup_summary":
      return <BackupSummary data={report.data} />;
    case "protection":
      return <ProtectionReport data={report.data} />;
    case "restore_test":
      return <RestoreTestReport data={report.data} />;
    case "usage":
      return <UsageReport data={report.data} />;
    default:
      return <p className="text-sm text-muted-foreground">This kind of report ({humanize(String(report.kind))}) can’t be shown here yet.</p>;
  }
}

function ReportDetail({ id }: { id: string }) {
  const query = useQuery({ queryKey: opsKeys.report(id), queryFn: () => vaultApi.report(id) });
  return (
    <div className="grid gap-4">
      <Link href="/vault/reports" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> Reports
      </Link>
      <QueryState query={query} label="Loading the report" errorTitle="Couldn’t load this report">
        {(report) => (
          <Section id="report" title={`${report.label}: ${formatDate(report.period_start)} to ${formatDate(report.period_end)}`} description={`Made ${formatDateTime(report.created_at)} · ${label(ORIGIN_LABELS, report.origin)}`}>
            <Panel data-testid="vault-report">
              <ReportContents report={report} />
            </Panel>
          </Section>
        )}
      </QueryState>
    </div>
  );
}

function CreateReport() {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [kind, setKind] = useState<ReportKind>("backup_summary");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [error, setError] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () => vaultApi.createReport({ kind, ...(start ? { period_start: dayBound(start, false) } : {}), ...(end ? { period_end: dayBound(end, true) } : {}) }),
    onSuccess: async (report) => {
      setError(null);
      await queryClient.invalidateQueries({ queryKey: ["vault", "reports"] });
      router.push(`/vault/reports?id=${report.id}`);
    },
    onError: (e) => {
      const message = isApiError(e) && Object.keys(e.fields).length ? Object.values(e.fields).flat().join(" ") : errorMessage(e, "The report couldn’t be made.");
      setError(message);
      toast.error(message);
    },
  });
  return (
    <Panel>
      <div className="grid gap-3 sm:grid-cols-3">
        <FormField label="Kind">
          {(c) => <SelectField {...c} value={kind} onValueChange={setKind} options={REPORT_KINDS.map((k) => ({ value: k, label: label(REPORT_KIND_LABELS, k) }))} />}
        </FormField>
        <FormField label="From" optional error={error}>
          {(c) => <Input {...c} type="date" value={start} onChange={(e) => setStart(e.target.value)} />}
        </FormField>
        <FormField label="Until" optional>
          {(c) => <Input {...c} type="date" value={end} onChange={(e) => setEnd(e.target.value)} />}
        </FormField>
      </div>
      <p className="text-sm text-muted-foreground">Without dates, the report covers the last 7 days. A report covers at most 366 days.</p>
      <Button className="justify-self-start" onClick={() => create.mutate()} disabled={create.isPending} data-testid="report-create">
        {create.isPending ? "Making the report…" : "Make report"}
      </Button>
    </Panel>
  );
}

function ReportList() {
  const [kind, setKind] = useState<ReportKind | "any">("any");
  const query = useInfiniteQuery({
    queryKey: opsKeys.reports(kind === "any" ? null : kind),
    queryFn: ({ pageParam }) => vaultApi.reports(kind === "any" ? null : kind, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  return (
    <div className="grid gap-3">
      <FormField label="Kind" className="max-w-xs">
        {(c) => <SelectField {...c} value={kind} onValueChange={setKind} options={[{ value: "any" as const, label: "Any kind" }, ...REPORT_KINDS.map((k) => ({ value: k, label: label(REPORT_KIND_LABELS, k) }))]} />}
      </FormField>
      <QueryState query={query} label="Loading reports" errorTitle="Couldn’t load the reports">
        {(data) => {
          const reports = data.pages.flatMap((p) => p.items);
          if (reports.length === 0) return <EmptyState icon={FileChartColumn} title="No reports yet" description="Make one above. A weekly backup summary is made automatically when the Vault setting for it is on." />;
          return (
            <div className="grid gap-3">
              <ul className="grid gap-2">
                {reports.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
                    <Link href={`/vault/reports?id=${r.id}`} className="font-medium underline-offset-4 hover:underline">
                      {r.label}: {formatDate(r.period_start)} to {formatDate(r.period_end)}
                    </Link>
                    <span className="text-muted-foreground">
                      {label(ORIGIN_LABELS, r.origin)} · {formatDateTime(r.created_at)}
                    </span>
                  </li>
                ))}
              </ul>
              {query.hasNextPage && (
                <Button variant="outline" className="justify-self-start" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                  {query.isFetchingNextPage ? "Loading…" : "Show more"}
                </Button>
              )}
            </div>
          );
        }}
      </QueryState>
    </div>
  );
}

function ReportsBody() {
  const params = useSearchParams();
  const id = params.get("id");
  if (id) return <ReportDetail id={id} />;
  return (
    <div className="grid gap-8">
      <Section id="new-report" title="Make a report">
        <CreateReport />
      </Section>
      <Section id="reports" title="Reports">
        <ReportList />
      </Section>
    </div>
  );
}

export function ReportsPage() {
  return (
    <VaultPage permission="vault.manage">
      <ReportsBody />
    </VaultPage>
  );
}
