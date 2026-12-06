"use client";

/**
 * Sonara Migration (Phase 38), MP: the Sonara bundle upload for the wizard's source step, the rollback preview
 * (`/migration/jobs/{id}/rollback-preview`), the report view (JSON and CSV downloads, diagnostic export), the
 * cutover checklist and the synchronization settings of a plan. The exports page is MP's own (`/migration/exports`,
 * listed through `lib/migration/built/portable.ts`). Owned by MP. The server checks every permission again; these
 * parts only leave out what the person plainly can't do.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Download, FileJson, LifeBuoy, RefreshCw, RotateCcw, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import {
  canRollBackNow,
  CUTOVER_STATE_LABELS,
  cutoverTone,
  EXPORT_CATEGORY_LABELS,
  isRollbackable,
  OUTCOME_LABELS,
  outcomeTone,
  portableApi,
  portableKeys,
  reportCsvUrl,
  rollbackSummary,
  saveJson,
  syncSetting,
  uploadOnly,
  type BundleSummary,
  type ExportCategory,
  type MigrationReport,
  type RollbackPreview,
} from "@/lib/migration/portable";
import { JOB_ACTIVE, type JobView, type UploadView } from "@/lib/migration/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import type { JobPartProps, MigrationPart, PlanPartProps, UploadPartProps } from "./types";

const muted = "text-sm text-muted-foreground text-pretty";

function categoryLabel(category: string): string {
  return EXPORT_CATEGORY_LABELS[category as ExportCategory] ?? category.replaceAll("_", " ");
}

function tableLabel(table: string): string {
  const words = table.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function n(value: number | undefined | null): string {
  return (value ?? 0).toLocaleString();
}

/** The job already in progress that a 409 `job_active` names, if any. */
function runningJobId(error: unknown): string | null {
  const id = isApiError(error) ? error.details?.job_id : null;
  return typeof id === "string" ? id : null;
}

/**
 * Starting a job from a part (synchronize now, final sync, roll back) opens that job's page, where its preview, progress
 * and report: `started` for the job made; `failed` opens the job already in progress when a 409 names it, and otherwise
 * only says what went wrong.
 */
function useOpenJob() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return {
    started(job: Pick<JobView, "id">, message: string) {
      toast.success(message);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.all });
      router.push(`/migration/jobs/${job.id}`);
    },
    failed(error: unknown, running: string, fallback: string) {
      const id = runningJobId(error);
      if (id) {
        toast.error(running);
        router.push(`/migration/jobs/${id}`);
        return;
      }
      toast.error(errorMessage(error, fallback));
    },
  };
}

// --- Sonara bundle upload ------------------------------------------------------------------------------------------

interface CheckedBundle {
  upload: UploadView;
  summary: BundleSummary;
}

function BundleUploadPart({ onUploaded, disabled }: UploadPartProps) {
  const inputId = useId();
  const [file, setFile] = useState<File | null>(null);
  const [checked, setChecked] = useState<CheckedBundle | null>(null);
  const [used, setUsed] = useState(false);
  const upload = useMutation({
    mutationFn: async (chosen: File): Promise<CheckedBundle> => {
      const uploaded = await migrationApi.uploadFile(chosen, chosen.name);
      try {
        return { upload: uploaded, summary: await portableApi.bundleSummary(uploaded.id) };
      } catch (error) {
        // not a bundle Sonara can read: the uploaded copy is of no use, so it goes
        if (isApiError(error) && error.status === 422) await migrationApi.deleteUpload(uploaded.id).catch(() => undefined);
        throw error;
      }
    },
    onSuccess: (result) => setChecked(result),
  });
  const unreadable = isApiError(upload.error) && upload.error.status === 422;

  return (
    <div className="grid gap-3" data-testid="migration-bundle-upload">
      <p className={muted}>
        A file exported from another Sonara server (its name ends in .sonara-migration.zip). Every checksum is checked before anything in it is read, and
        nothing is imported until you approve the preview.
      </p>
      {checked ? (
        <div className="grid gap-3">
          <BundleSummaryView summary={checked.summary} />
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={disabled || used}
              onClick={() => {
                setUsed(true);
                onUploaded(checked.upload);
              }}
            >
              {used ? <CheckCircle2 aria-hidden /> : null}
              {used ? "Bundle chosen" : "Use this bundle"}
            </Button>
            <Button
              variant="outline"
              disabled={disabled}
              onClick={() => {
                setChecked(null);
                setFile(null);
                setUsed(false);
                upload.reset();
              }}
            >
              Choose another file
            </Button>
          </div>
        </div>
      ) : (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (file) upload.mutate(file);
          }}
        >
          <div className="grid min-w-0 flex-1 basis-64 gap-1.5">
            <Label htmlFor={inputId}>Bundle file</Label>
            <Input
              id={inputId}
              type="file"
              accept=".zip,application/zip"
              disabled={disabled || upload.isPending}
              onChange={(event) => {
                setFile(event.target.files?.[0] ?? null);
                upload.reset();
              }}
            />
          </div>
          <Button type="submit" disabled={!file || disabled || upload.isPending}>
            <Upload aria-hidden />
            {upload.isPending ? "Uploading and checking…" : "Upload and check"}
          </Button>
        </form>
      )}
      {upload.isError && (
        <ErrorState
          error={upload.error}
          title={unreadable ? "Sonara can’t read this file as a migration bundle" : "Couldn’t upload and check the bundle"}
        />
      )}
    </div>
  );
}

function BundleSummaryView({ summary }: { summary: BundleSummary }) {
  const counted = summary.categories.filter((c) => c !== "media");
  return (
    <div className="grid gap-3 rounded-xl border p-4" role="status" aria-live="polite">
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-muted-foreground">Holds</dt>
          <dd className="font-medium">{summary.scope === "server" ? "A whole server’s data" : "One person’s own data"}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Exported</dt>
          <dd className="font-medium">
            {formatDateTime(summary.exported_at)} · Sonara {summary.sonara_version}
          </dd>
        </div>
        {summary.scope === "server" && (
          <div>
            <dt className="text-muted-foreground">Accounts</dt>
            <dd className="font-medium tabular-nums">{n(summary.accounts)}</dd>
          </div>
        )}
        {summary.media_files > 0 && (
          <div>
            <dt className="text-muted-foreground">Audio files</dt>
            <dd className="font-medium tabular-nums">{n(summary.media_files)}</dd>
          </div>
        )}
      </dl>
      {counted.length > 0 && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">What’s in it</p>
          <ul className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            {counted.map((category) => (
              <li key={category} className="flex justify-between gap-3">
                <span>{categoryLabel(category)}</span>
                <span className="tabular-nums text-muted-foreground">{n(summary.counts[category])}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {summary.from_this_server && (
        <p className={muted}>This bundle was exported from this server. Anything from it that is still here is skipped, so nothing is duplicated.</p>
      )}
    </div>
  );
}

// --- rollback --------------------------------------------------------------------------------------------------------

function RollbackPart({ job, canManage }: JobPartProps) {
  const user = useCurrentUser();
  const open = useOpenJob();
  const [confirming, setConfirming] = useState(false);
  const preview = useMutation({ mutationFn: () => portableApi.rollbackPreview(job.id) });
  const rollback = useMutation({
    mutationFn: () => portableApi.rollback(job.id),
    onSuccess: (started) => {
      preview.reset();
      open.started(started, "Rollback started.");
    },
    onError: (error) => open.failed(error, "A rollback of this migration is already in progress.", "Couldn’t start the rollback."),
  });

  if (!isRollbackable(job)) {
    return (
      <p className={muted}>
        {job.kind === "rollback" ? "This job is a rollback; it can’t be rolled back itself." : "Exports don’t change anything here, so there’s nothing to roll back."}
      </p>
    );
  }
  if (!canManage && job.owner_id !== user.id) {
    return <p className={muted}>Only the person who ran this migration, or an administrator, can roll it back.</p>;
  }
  if (!canRollBackNow(job)) {
    return <p className={muted}>You can roll this migration back once it has finished or been cancelled.</p>;
  }

  const result = preview.data;
  return (
    <div className="grid gap-3" data-testid="migration-rollback">
      <p className={muted}>
        Rolling back removes what this migration added and puts back what it changed. Anything you changed or used since is kept and listed. Source files and the
        source itself are never touched.
      </p>
      {result ? (
        <RollbackPreviewView preview={result} />
      ) : (
        preview.isPending && (
          <LoadingRegion label="Checking what a rollback would do">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        )
      )}
      {preview.isError && <ErrorState error={preview.error} title="Couldn’t check what a rollback would do" />}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => preview.mutate()} disabled={preview.isPending || rollback.isPending}>
          <RefreshCw aria-hidden />
          {result ? "Check again" : "Preview rollback"}
        </Button>
        {result && (
          <Button variant="destructive" onClick={() => setConfirming(true)} disabled={!result.rollbackable || rollback.isPending}>
            <RotateCcw aria-hidden />
            Roll back
          </Button>
        )}
      </div>
      {result && (
        <ConfirmDialog
          open={confirming}
          onOpenChange={setConfirming}
          title="Roll this migration back?"
          description={`${rollbackSummary(result)} Anything changed since the import is kept. Source files are never touched.`}
          confirmLabel="Roll back"
          destructive
          onConfirm={() => rollback.mutateAsync()}
        />
      )}
    </div>
  );
}

const OUTCOME_COLUMNS = [
  ["removed", "Removed"],
  ["restored", "Restored"],
  ["unlinked", "Unlinked"],
  ["kept_modified", "Kept: changed since"],
  ["kept_referenced", "Kept: in use"],
  ["review", "For review"],
] as const;

function RollbackPreviewView({ preview }: { preview: RollbackPreview }) {
  const tables = Object.entries(preview.by_table);
  const columns = OUTCOME_COLUMNS.filter(([key]) => tables.some(([, counts]) => (counts[key] ?? 0) > 0));
  const rest = Object.entries(preview.unclassified_by_table);
  return (
    <div className="grid gap-3" role="status" aria-live="polite">
      {preview.blocked && <p className="text-sm font-medium">{preview.blocked_reason}</p>}
      {preview.blocked !== "nothing_left" && <p className="text-sm">{rollbackSummary(preview)}</p>}
      {tables.length > 0 && columns.length > 0 && (
        <div className="overflow-x-auto rounded-xl border" role="region" aria-label="What a rollback would do" tabIndex={0}>
          <table className="w-full min-w-[28rem] text-sm">
            <caption className="sr-only">What a rollback would do, by kind of data</caption>
            <thead className="bg-muted/50 text-left text-muted-foreground">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">
                  Data
                </th>
                {columns.map(([key, label]) => (
                  <th key={key} scope="col" className="px-3 py-2 text-right font-medium">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {tables.map(([table, counts]) => (
                <tr key={table} className="border-t">
                  <th scope="row" className="px-3 py-2 text-left font-normal">
                    {tableLabel(table)}
                  </th>
                  {columns.map(([key]) => (
                    <td key={key} className="px-3 py-2 text-right tabular-nums">
                      {n(counts[key])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rest.length > 0 && (
        <p className={muted}>
          Not yet checked one by one: {rest.map(([table, ops]) => `${tableLabel(table)} (${n(Object.values(ops).reduce((a, b) => a + b, 0))})`).join(", ")}.
        </p>
      )}
      {preview.aggregates > 0 && <p className={muted}>{n(preview.aggregates)} imported play counts are removed.</p>}
      {preview.storage_jobs > 0 && <p className={muted}>Copies made in Sonara Storage are rolled back through their storage jobs.</p>}
      {preview.notes.length > 0 && (
        <ul className="grid list-disc gap-1 pl-5 text-sm text-muted-foreground">
          {preview.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- report ----------------------------------------------------------------------------------------------------------

const CATEGORY_STATE: Record<string, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  pending: { label: "Waiting", tone: "neutral" },
  running: { label: "Running", tone: "neutral" },
  completed: { label: "Done", tone: "good" },
  completed_with_errors: { label: "Done with problems", tone: "warning" },
  failed: { label: "Failed", tone: "bad" },
  skipped: { label: "Skipped", tone: "warning" },
};

const TOTALS: readonly [string, string][] = [
  ["discovered", "Found"],
  ["imported", "Imported"],
  ["matched", "Matched"],
  ["merged", "Merged"],
  ["skipped", "Skipped"],
  ["duplicates_prevented", "Duplicates prevented"],
  ["review", "For review"],
  ["failed", "Failed"],
];

const FAILURES_SHOWN = 10;

function ReportPart({ job }: JobPartProps) {
  const report = useQuery({ queryKey: [...portableKeys.report(job.id), job.state], queryFn: () => portableApi.report(job.id) });
  const diagnostics = useMutation({
    mutationFn: () => portableApi.diagnostics(job.id),
    onSuccess: (document) => saveJson(document, `migration-${job.id}-diagnostics.json`),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make the diagnostic export.")),
  });
  if (report.isPending) {
    return (
      <LoadingRegion label="Loading the report">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (report.isError) return <ErrorState error={report.error} title="Couldn’t load the report" onRetry={() => void report.refetch()} />;
  const doc = report.data.report;
  return (
    <div className="grid gap-4" data-testid="migration-report">
      <div className="flex flex-wrap items-center gap-2">
        <ToneBadge tone={outcomeTone(doc.outcome)}>{OUTCOME_LABELS[doc.outcome] ?? doc.outcome}</ToneBadge>
        {doc.source?.name && <span className="text-sm text-muted-foreground">from {doc.source.name}</span>}
      </div>
      {doc.summary && doc.summary.length > 0 && (
        <ul className="grid gap-1 text-sm">
          {doc.summary.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {doc.kind === "export_bundle" ? <ExportReport doc={doc} /> : doc.kind === "rollback" ? <RollbackReport doc={doc} /> : <ImportReport doc={doc} />}
      <div className="flex flex-wrap gap-2 border-t pt-3">
        {doc.kind !== "export_bundle" && doc.kind !== "rollback" && (
          <Button asChild variant="outline" size="sm">
            <a href={reportCsvUrl(job.id)} download>
              <Download aria-hidden />
              Download CSV
            </a>
          </Button>
        )}
        <Button variant="outline" size="sm" onClick={() => saveJson(report.data, `migration-${job.id}-report.json`)}>
          <FileJson aria-hidden />
          Download JSON
        </Button>
        <Button variant="outline" size="sm" onClick={() => diagnostics.mutate()} disabled={diagnostics.isPending}>
          <LifeBuoy aria-hidden />
          {diagnostics.isPending ? "Preparing…" : "Diagnostic export"}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">The diagnostic export is for support: it leaves out credentials, tokens, addresses with passwords and file paths.</p>
    </div>
  );
}

function Totals({ items }: { items: [string, number][] }) {
  if (items.length === 0) return null;
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="font-medium tabular-nums">{n(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function ImportReport({ doc }: { doc: MigrationReport }) {
  const totals = doc.totals ?? {};
  const shownTotals = TOTALS.filter(([key]) => (totals[key] ?? 0) > 0).map(([key, label]) => [label, totals[key]] as [string, number]);
  const categories = doc.categories ?? [];
  const failures = doc.failures ?? [];
  const failureTotal = categories.reduce((sum, c) => sum + (c.failures ?? 0), 0);
  const removed = Object.entries(doc.removed_at_source ?? {}).filter(([, count]) => count > 0);
  return (
    <div className="grid gap-4">
      <Totals items={shownTotals} />
      {categories.length > 0 && (
        <div className="overflow-x-auto rounded-xl border" role="region" aria-label="Results by kind of data" tabIndex={0}>
          <table className="w-full min-w-[32rem] text-sm">
            <caption className="sr-only">Results by kind of data</caption>
            <thead className="bg-muted/50 text-left text-muted-foreground">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">
                  Data
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  Result
                </th>
                <th scope="col" className="px-3 py-2 text-right font-medium">
                  Imported
                </th>
                <th scope="col" className="px-3 py-2 text-right font-medium">
                  Matched
                </th>
                <th scope="col" className="px-3 py-2 text-right font-medium">
                  Skipped
                </th>
                <th scope="col" className="px-3 py-2 text-right font-medium">
                  Failed
                </th>
              </tr>
            </thead>
            <tbody>
              {categories.map((c) => {
                const state = CATEGORY_STATE[c.state] ?? { label: c.state, tone: "neutral" as const };
                return (
                  <tr key={c.category} className="border-t align-top">
                    <th scope="row" className="px-3 py-2 text-left font-normal">
                      {c.label || categoryLabel(c.category)}
                      {c.errors.length > 0 && <span className="block text-xs text-muted-foreground">{c.errors.join(" ")}</span>}
                    </th>
                    <td className="px-3 py-2">
                      <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">{n(c.counters.imported)}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{n(c.counters.matched)}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{n(c.counters.skipped)}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{n(c.counters.failed)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {(doc.reviews?.open ?? 0) > 0 && <p className="text-sm">{n(doc.reviews?.open)} items are waiting in the review queue.</p>}
      {removed.length > 0 && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">Removed at the source since the import</p>
          <p className={muted}>Kept here and marked; nothing in Sonara was deleted.</p>
          <ul className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            {removed.map(([category, count]) => (
              <li key={category} className="flex justify-between gap-3">
                <span>{categoryLabel(category)}</span>
                <span className="tabular-nums text-muted-foreground">{n(count)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {(doc.warnings?.length ?? 0) > 0 && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">Warnings</p>
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {doc.warnings?.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      {(doc.errors?.length ?? 0) > 0 && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">Errors</p>
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {doc.errors?.map((error) => (
              <li key={error}>{error}</li>
            ))}
          </ul>
        </div>
      )}
      {failures.length > 0 && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">What couldn’t be imported</p>
          <ul className="grid gap-1 text-sm">
            {failures.slice(0, FAILURES_SHOWN).map((f, index) => (
              <li key={`${f.category}-${f.key}-${index}`}>
                <span className="text-muted-foreground">{categoryLabel(f.category)}:</span> {f.key || "an item"} ({f.reason})
              </li>
            ))}
          </ul>
          {Math.max(failureTotal, failures.length) > FAILURES_SHOWN && (
            <p className={muted}>{n(Math.max(failureTotal, failures.length) - FAILURES_SHOWN)} more are listed in the CSV.</p>
          )}
        </div>
      )}
      {doc.rollback && !doc.rollback.available && doc.rollback.reason && <p className={muted}>Rollback: {doc.rollback.reason}</p>}
    </div>
  );
}

function RollbackReport({ doc }: { doc: MigrationReport }) {
  const counters = doc.counters ?? {};
  return (
    <div className="grid gap-3">
      <Totals
        items={OUTCOME_COLUMNS.filter(([key]) => (counters[key] ?? 0) > 0).map(([key, label]) => [label, counters[key] ?? 0] as [string, number])}
      />
      {doc.final !== false && doc.complete === false && doc.outcome !== "in_progress" && (
        <p className={muted}>The rollback didn’t finish everything; running it again continues where it stopped.</p>
      )}
      {(doc.notes?.length ?? 0) > 0 && (
        <ul className="grid list-disc gap-1 pl-5 text-sm text-muted-foreground">
          {doc.notes?.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ExportReport({ doc }: { doc: MigrationReport }) {
  const exported = doc.export;
  if (!exported) return null;
  const counts = Object.entries(exported.counts ?? {}).filter(([, count]) => count > 0);
  return (
    <div className="grid gap-3">
      {counts.length > 0 && <Totals items={counts.map(([category, count]) => [categoryLabel(category), count] as [string, number])} />}
      <p className="text-sm">
        {exported.size_bytes ? `${formatBytes(exported.size_bytes)}. ` : ""}
        <Link href="/migration/exports" className="font-medium underline underline-offset-4">
          Open Exports
        </Link>{" "}
        to download it.
      </p>
    </div>
  );
}

// --- cutover ---------------------------------------------------------------------------------------------------------

function CutoverPart({ plan, source, canManage, disabled, onSaved }: PlanPartProps) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const checklist = useQuery({ queryKey: portableKeys.cutover(plan.id), queryFn: () => portableApi.cutover(plan.id) });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: migrationKeys.all });
  const open = useOpenJob();
  const finalSync = useMutation({
    mutationFn: () => portableApi.syncNow(plan.id),
    onSuccess: (job) => open.started(job, "Final sync started. Approve its preview to apply it."),
    onError: (error) => open.failed(error, "A synchronization from this source is already in progress.", "Couldn’t start the final sync."),
  });
  const mark = useMutation({
    mutationFn: () => portableApi.markCutOver(plan.id),
    onSuccess: (next) => {
      toast.success("Marked as cut over.");
      onSaved?.(next);
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t mark this as cut over.")),
  });
  const mayChange = (canManage || plan.owner_id === user.id) && !disabled;
  const connected = !!source && source.state !== "disconnected";

  return (
    <div className="grid gap-3" data-testid="migration-cutover">
      <p className={muted}>What to check before you stop using the old app. Marking a migration as cut over only records the date: the source isn’t changed.</p>
      {checklist.isPending ? (
        <LoadingRegion label="Loading the cutover checklist">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : checklist.isError ? (
        <ErrorState error={checklist.error} title="Couldn’t load the checklist" onRetry={() => void checklist.refetch()} />
      ) : (
        <ul className="grid gap-2">
          {checklist.data.items.map((item) => (
            <li key={item.key} className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-xl border p-3">
              <div className="grid min-w-0 flex-1 gap-0.5">
                <span className="text-sm font-medium">{item.label}</span>
                <span className="text-sm text-muted-foreground">{item.detail}</span>
              </div>
              <ToneBadge tone={cutoverTone(item.state)}>{CUTOVER_STATE_LABELS[item.state]}</ToneBadge>
            </li>
          ))}
        </ul>
      )}
      {plan.cutover_at && <p className="text-sm">Cut over on {formatDateTime(plan.cutover_at)}.</p>}
      {mayChange && (
        <div className="flex flex-wrap gap-2">
          {connected && (
            <Button variant="outline" onClick={() => finalSync.mutate()} disabled={finalSync.isPending}>
              <RefreshCw aria-hidden />
              {finalSync.isPending ? "Starting…" : "Final sync"}
            </Button>
          )}
          {!plan.cutover_at && (
            <Button onClick={() => setConfirming(true)} disabled={mark.isPending}>
              <CheckCircle2 aria-hidden />
              Mark as cut over
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Mark this migration as cut over?"
        description="This records that you’ve stopped using the old app. Nothing at the source changes, and a scheduled sync keeps running until you set it back to by hand."
        confirmLabel="Mark as cut over"
        onConfirm={() => mark.mutateAsync()}
      />
    </div>
  );
}

// --- synchronization -------------------------------------------------------------------------------------------------

function SyncPart({ plan, source, canManage, disabled, onSaved }: PlanPartProps) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const id = useId();
  const current = syncSetting(plan);
  const currentKey = `${current.mode}:${current.interval_hours}`;
  const [seen, setSeen] = useState(currentKey);
  const [mode, setMode] = useState(current.mode);
  const [hours, setHours] = useState<number>(current.interval_hours);
  if (seen !== currentKey) {
    // the plan changed elsewhere: show what it holds now
    setSeen(currentKey);
    setMode(current.mode);
    setHours(current.interval_hours);
  }
  const refresh = () => void queryClient.invalidateQueries({ queryKey: migrationKeys.all });
  const save = useMutation({
    mutationFn: () => portableApi.setSync(plan.id, mode === "scheduled" ? { mode, interval_hours: hours } : { mode }),
    onSuccess: (next) => {
      toast.success(mode === "scheduled" ? `Synchronizes every ${hours === 1 ? "hour" : `${hours} hours`}.` : "Synchronizes only when you choose.");
      onSaved?.(next);
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the synchronization.")),
  });
  const open = useOpenJob();
  const now = useMutation({
    mutationFn: () => portableApi.syncNow(plan.id),
    onSuccess: (job) => open.started(job, "Sync started. Only changes since the last run are previewed; approve the preview to apply them."),
    onError: (error) => open.failed(error, "A synchronization from this source is already in progress.", "Couldn’t start the sync."),
  });

  const mayChange = (canManage || plan.owner_id === user.id) && !disabled;
  const onlyUploads = uploadOnly(source);
  const connected = !!source && source.state !== "disconnected";
  const hoursError = mode === "scheduled" && !(Number.isInteger(hours) && hours >= 1 && hours <= 720) ? "Between 1 and 720 hours." : null;
  const dirty = mode !== current.mode || (mode === "scheduled" && hours !== current.interval_hours);

  return (
    <div className="grid gap-3" data-testid="migration-sync">
      <p className={muted}>
        Synchronizing brings over only what changed at the source since the last run, one way: Sonara never writes to the source. Something removed at the
        source is marked here, never deleted.
      </p>
      {!source ? (
        <p className={muted}>This plan’s source was removed, so there’s nothing to synchronize from.</p>
      ) : (
        <>
          <fieldset className="grid gap-2" disabled={!mayChange || save.isPending}>
            <legend className="mb-1 text-sm font-medium">When to synchronize</legend>
            <RadioGroup value={mode} onValueChange={(value) => setMode(value === "scheduled" ? "scheduled" : "manual")} className="grid gap-2">
              <div className="flex items-start gap-2 rounded-lg border p-3">
                <RadioGroupItem id={`${id}-manual`} value="manual" className="mt-0.5" aria-describedby={`${id}-manual-hint`} />
                <div className="grid gap-0.5">
                  <Label htmlFor={`${id}-manual`}>By hand</Label>
                  <p id={`${id}-manual-hint`} className="text-xs text-muted-foreground">
                    Only when you choose Synchronize now.
                  </p>
                </div>
              </div>
              <div className="flex items-start gap-2 rounded-lg border p-3">
                <RadioGroupItem
                  id={`${id}-scheduled`}
                  value="scheduled"
                  className="mt-0.5"
                  disabled={onlyUploads || !connected}
                  aria-describedby={`${id}-scheduled-hint`}
                />
                <div className="grid gap-0.5">
                  <Label htmlFor={`${id}-scheduled`}>On a schedule</Label>
                  <p id={`${id}-scheduled-hint`} className="text-xs text-muted-foreground">
                    {onlyUploads
                      ? "Not for a source made of uploaded files: it has nothing new until you upload a newer export, so synchronize it by hand."
                      : !connected
                        ? "Connect the source again to synchronize it on a schedule."
                        : "Runs by itself. A sync that would replace or remove anything waits for your approval."}
                  </p>
                </div>
              </div>
            </RadioGroup>
          </fieldset>
          {mode === "scheduled" && (
            <FormField label="Every" error={hoursError} hint="From 1 to 720 hours (30 days)." className="max-w-48">
              {(control) => <NumberInput {...control} value={hours} onValueChange={setHours} suffix="hours" disabled={!mayChange || save.isPending} />}
            </FormField>
          )}
          {mayChange && (
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => save.mutate()} disabled={!dirty || !!hoursError || save.isPending}>
                {save.isPending ? "Saving…" : "Save"}
              </Button>
              {connected && (
                <Button variant="outline" onClick={() => now.mutate()} disabled={now.isPending}>
                  <RefreshCw aria-hidden />
                  {now.isPending ? "Starting…" : "Synchronize now"}
                </Button>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** Wizard step `source`: upload a Sonara migration bundle. */
export const BundleUpload: MigrationPart<UploadPartProps> = { available: true, owner: "MP", heading: "Sonara bundle", Component: BundleUploadPart };

/** Job page and Rollback page: what rolling back would revert or keep (on the job page: imports and syncs once approved). */
export const Rollback: MigrationPart<JobPartProps> = {
  available: true,
  owner: "MP",
  heading: "Roll back",
  appliesTo: ({ job }) => isRollbackable(job) && job.approved_at !== null,
  Component: RollbackPart,
};

/** Job page and Reports page: the durable report with downloads (on the job page: not while a preview waits). */
export const Report: MigrationPart<JobPartProps> = {
  available: true,
  owner: "MP",
  heading: "Report",
  appliesTo: ({ job }) => job.approved_at !== null || !JOB_ACTIVE.includes(job.state),
  Component: ReportPart,
};

/** Plan page and Synchronization page: the cutover checklist. */
export const Cutover: MigrationPart<PlanPartProps> = { available: true, owner: "MP", heading: "Cutover", Component: CutoverPart };

/** Plan page and Synchronization page: manual or scheduled incremental sync. */
export const Sync: MigrationPart<PlanPartProps> = { available: true, owner: "MP", heading: "Synchronization", Component: SyncPart };
