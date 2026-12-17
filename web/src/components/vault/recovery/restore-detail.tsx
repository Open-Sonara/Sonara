"use client";

/**
 * Sonara Vault (Phase 40), W2: one restore (`/vault/restores/[id]`, `vault.use`). The preview says, for each selected
 * thing, whether it exists now, matches something under another id, isn't in the point or can't be restored and
 * why; what comes with it (artists, albums, a playlist's missing recordings); which files can be fetched and why
 * others can't; totals and an estimate (transfer cost isn't estimated). With "Let me decide for each" every
 * conflict needs a decision. Starting runs a job whose progress shows live; the results say what happened to each
 * thing and its files, and Undo puts back what the restore overwrote from the safety snapshot taken first.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveRestore, ArrowLeft, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { entityHref, plural } from "@/lib/vault/entities";
import { errorReason, protectionText, runProtected } from "@/lib/vault/protected-action";
import {
  DECISION_LABELS,
  MEDIA_OUTCOME_LABELS,
  OUTCOME_LABELS,
  PLAN_STATUS_LABELS,
  POLICY_TEXT,
  RECONCILE_HREF,
  actionText,
  cancellable,
  cleanDecisions,
  decisionsFor,
  durationText,
  hasWorkflows,
  isFinished,
  matchText,
  outcomeReason,
  outcomeTone,
  previewReady,
  restoreKeys,
  restoreStateLabel,
  restoresApi,
  resultCounts,
  selectionText,
  startRefusal,
  startable,
  stateTone,
  stepText,
  typeLabel,
  unavailableText,
  undecided,
  undoRefusal,
  inProgress,
  type Decision,
  type EntityResult,
  type PlanItem,
  type PreviewReady,
  type Restore,
} from "@/lib/vault/restores";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Fact, JobProgress, ProtectingNote, RecoveryPage, RecoverySection, Refusal, When } from "./shared";

const STATUS_TONES: Record<string, "good" | "warning" | "bad" | "neutral"> = {
  missing: "good",
  exists: "warning",
  matches: "warning",
  not_in_point: "neutral",
  forbidden: "bad",
  owner_gone: "neutral",
  unsupported: "neutral",
};

function itemName(item: Pick<PlanItem, "label" | "type">): string {
  return item.label || `A ${typeLabel(item.type).toLowerCase()}`;
}

/** Restores' selection types → the website's entity types for links. */
function liveHref(type: string, id: string | null | undefined): string | null {
  if (type === "recording" || type === "album" || type === "playlist" || type === "collection" || type === "workflow") return entityHref(type, id);
  return null;
}

function rowsText(rows: Record<string, number> | undefined): string | null {
  const total = Object.values(rows ?? {}).reduce((sum, n) => sum + n, 0);
  return total > 0 ? `${plural(total, "database row")}` : null;
}

function DependencyText({ item }: { item: PlanItem }) {
  const deps = item.dependencies ?? [];
  if (deps.length === 0) return null;
  const lines: string[] = [];
  for (const dep of deps) {
    if (dep.type === "recording" && dep.status === "missing") {
      lines.push(`${plural(dep.count ?? dep.ids?.length ?? 0, "recording")} it holds ${dep.count === 1 ? "is" : "are"} gone now. Choose “Also restore the recordings these playlists need” in the Explorer to bring them back too; otherwise those entries stay out.`);
    } else if (dep.status === "matched") {
      lines.push(`${typeLabel(dep.type)} “${dep.label ?? "untitled"}” exists now and is used as it is.`);
    } else if (dep.status === "restored") {
      lines.push(`${typeLabel(dep.type)} “${dep.label ?? "untitled"}” comes back with it.`);
    }
  }
  if (lines.length === 0) return null;
  return (
    <ul className="list-disc ps-5 text-xs text-muted-foreground">
      {lines.slice(0, 8).map((line, i) => (
        <li key={i}>{line}</li>
      ))}
      {lines.length > 8 && <li>And {plural(lines.length - 8, "more")}.</li>}
    </ul>
  );
}

function MediaText({ item, canReconcile }: { item: PlanItem; canReconcile: boolean }) {
  const media = item.media;
  if (!media || !media.files) return null;
  const unavailable = Object.entries(media.unavailable ?? {});
  return (
    <div className="grid gap-0.5 text-xs text-muted-foreground">
      <span>
        {media.available === media.files
          ? `${plural(media.files, "audio file")} to fetch (${formatBytes(media.bytes ?? 0)}).`
          : `${plural(media.files, "audio file")} missing now; ${media.available ?? 0} can be fetched (${formatBytes(media.bytes ?? 0)}).`}
      </span>
      {unavailable.map(([reason, count]) => (
        <span key={reason}>
          {plural(count, "file")} can’t be: {unavailableText(reason)}.
        </span>
      ))}
      {unavailable.length > 0 && media.reconcile && canReconcile && (
        <span>
          Sonara never fetches these from elsewhere on its own; find them in{" "}
          <Link href={RECONCILE_HREF} className="underline underline-offset-3">
            Missing recordings
          </Link>
          .
        </span>
      )}
    </div>
  );
}

function PlanRow({
  item,
  decision,
  onDecide,
  editable,
  canReconcile,
}: {
  item: PlanItem;
  decision: Decision | undefined;
  onDecide: ((value: Decision | undefined) => void) | null;
  editable: boolean;
  canReconcile: boolean;
}) {
  const match = matchText(item);
  const rows = rowsText(item.rows);
  const options = [{ value: "policy", label: "Follow the policy" }, ...decisionsFor(item.type).map((d) => ({ value: d, label: DECISION_LABELS[d] }))];
  return (
    <li className="grid gap-1.5 rounded-xl border p-3 text-sm" data-testid="vault-restore-item">
      <span className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">{itemName(item)}</span>
        <span className="text-muted-foreground">{typeLabel(item.type)}</span>
        <ToneBadge tone={STATUS_TONES[item.status] ?? "neutral"}>{PLAN_STATUS_LABELS[item.status] ?? item.status}</ToneBadge>
      </span>
      {item.action && item.action !== "none" && (
        <span>
          {decision ? `You decided: ${DECISION_LABELS[decision].toLowerCase()}.` : `${actionText(item.action)}.`}
          {rows && <span className="text-muted-foreground"> {rows}.</span>}
        </span>
      )}
      {item.reason && <span className="text-muted-foreground text-pretty">{item.reason}</span>}
      {match && <span className="text-muted-foreground">{match}</span>}
      <DependencyText item={item} />
      <MediaText item={item} canReconcile={canReconcile} />
      {onDecide && editable && (
        <FormField label={`What to do with “${itemName(item)}”`} className="mt-1 w-full sm:w-80">
          {(control) => (
            <SelectField
              {...control}
              value={decision ?? (item.action === "ask" ? "" : "policy")}
              onValueChange={(v) => onDecide(v === "policy" ? undefined : (v as Decision))}
              options={item.action === "ask" ? options.slice(1) : options}
              placeholder="Choose…"
            />
          )}
        </FormField>
      )}
    </li>
  );
}

function Preview({ restore, preview }: { restore: Restore; preview: PreviewReady }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canReconcile = hasPermission(user, "collections.use");
  const [decisions, setDecisions] = useState<Record<string, Decision | undefined>>({});
  const [busy, setBusy] = useState(false);
  const [protecting, setProtecting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const editable = startable(restore);
  const missing = undecided(preview, decisions);
  const conflicts = new Set(preview.conflicts);
  const shown = preview.items.filter((i) => i.status !== "unsupported");
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await runProtected(({ waitForProtection }) => restoresApi.start(restore.id, cleanDecisions(preview, decisions), { waitForProtection }), () => setProtecting(true));
      toast.success("The restore started.");
      void queryClient.invalidateQueries({ queryKey: restoreKeys.one(restore.id) });
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
      setProtecting(false);
    }
  };
  const refusal = error === null ? null : (startRefusal(errorReason(error)) ?? (isApiError(error) && Array.isArray(error.details?.undecided) ? "Decide what to do with each conflict first." : null) ?? protectionText(error) ?? errorMessage(error));
  return (
    <div className="grid gap-5">
      <dl className="grid grid-cols-2 gap-3 rounded-xl border p-3 sm:grid-cols-4" data-testid="vault-restore-totals">
        <Fact term="Selected">{preview.totals.entities.toLocaleString("en-US")}</Fact>
        <Fact term="Will change">{preview.totals.restorable.toLocaleString("en-US")}</Fact>
        <Fact term="Database rows">{preview.totals.rows.toLocaleString("en-US")}</Fact>
        <Fact term="Audio files to fetch">
          {preview.totals.media_files.toLocaleString("en-US")}
          {preview.totals.media_bytes > 0 && <span className="font-normal text-muted-foreground"> ({formatBytes(preview.totals.media_bytes)})</span>}
        </Fact>
      </dl>

      {restore.estimate && (
        <p className="text-sm text-muted-foreground" data-testid="vault-restore-estimate">
          About {formatBytes(restore.estimate.download_bytes)} to download ({formatBytes(restore.estimate.database_bytes)} of database, {formatBytes(restore.estimate.media_bytes)} of media). Transfer cost: not estimated.
          {restore.estimate.note ? ` ${restore.estimate.note}` : ""}
        </p>
      )}

      {preview.staging.needed && preview.staging.available === false && (
        <Refusal title="The backup’s database can’t be opened here" tone="warning">
          <p>{preview.staging.message ?? "Restoring database items needs a staging database, which isn’t available."}</p>
          <p>Database items can’t be restored until that’s fixed; files and settings still can.</p>
        </Refusal>
      )}

      <RecoverySection
        id="vault-restore-items"
        title="What would change"
        description={`Conflicts follow “${POLICY_TEXT[restore.conflict_policy]?.label ?? restore.conflict_policy}”: ${POLICY_TEXT[restore.conflict_policy]?.description ?? ""}`}
      >
        {shown.length === 0 ? (
          <EmptyState title="Nothing here can be restored" description="See below for why." />
        ) : (
          <ul className="grid gap-2" aria-label="Selected things">
            {shown.map((item) => (
              <PlanRow
                key={item.key}
                item={item}
                decision={decisions[item.key]}
                onDecide={conflicts.has(item.key) ? (value) => setDecisions((d) => ({ ...d, [item.key]: value })) : null}
                editable={editable}
                canReconcile={canReconcile}
              />
            ))}
          </ul>
        )}
      </RecoverySection>

      {preview.unsupported.length > 0 && (
        <RecoverySection id="vault-restore-unsupported" title="Can’t be restored">
          <ul className="grid gap-2">
            {preview.unsupported.map((item) => (
              <li key={item.key} className="grid gap-0.5 rounded-xl border p-3 text-sm">
                <span className="flex flex-wrap items-center gap-2">
                  <span className="font-medium break-words">{itemName(item)}</span>
                  <span className="text-muted-foreground">{typeLabel(item.type)}</span>
                </span>
                {item.reason && <span className="text-muted-foreground text-pretty">{item.reason}</span>}
              </li>
            ))}
          </ul>
        </RecoverySection>
      )}

      <ul className="grid list-disc gap-1 ps-5 text-sm text-muted-foreground">
        <li>Before anything is overwritten, Sonara keeps a safety snapshot, so the restore can be undone.</li>
        <li>Things deleted permanently after this recovery point are deleted again afterwards.</li>
        <li>Audio files are never overwritten, read-only or turned-off libraries are never written to, and missing recordings are never fetched from elsewhere.</li>
        {hasWorkflows(preview) && <li className="font-medium text-foreground">Restored workflows come back turned off, waiting for your review in Flow.</li>}
      </ul>

      {editable && (
        <div className="grid gap-2">
          {missing.length > 0 && <p className="text-sm">{plural(missing.length, "conflict")} still {missing.length === 1 ? "needs" : "need"} a decision.</p>}
          <ProtectingNote active={protecting} />
          {refusal && <Refusal title="The restore didn’t start">{refusal}</Refusal>}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => void start()} disabled={busy || missing.length > 0 || preview.totals.restorable === 0} data-testid="vault-restore-run">
              <ArchiveRestore aria-hidden /> {busy ? "Starting…" : "Start restore"}
            </Button>
            {restore.expires_at && (
              <span className="text-sm text-muted-foreground">
                The preview expires <When at={restore.expires_at} />.
              </span>
            )}
          </div>
          {preview.totals.restorable === 0 && <p className="text-sm text-muted-foreground">Nothing selected would change, so there is nothing to start.</p>}
        </div>
      )}
    </div>
  );
}

function ResultRow({ item, result }: { item: PlanItem | undefined; result: EntityResult }) {
  const type = item?.type ?? "";
  const href = liveHref(type, result.live_id ?? item?.live_id ?? item?.id);
  const reason = outcomeReason(result);
  const media = Object.entries(result.media_counts ?? {}).filter(([, n]) => n > 0);
  const unavailable = (result.media ?? []).filter((m) => m.outcome === "unavailable" || m.outcome === "not_written" || m.outcome === "failed");
  return (
    <li className="grid gap-1 rounded-xl border p-3 text-sm" data-testid="vault-restore-result">
      <span className="flex flex-wrap items-center gap-2">
        {href && result.outcome !== "failed" && result.outcome !== "not_restored" ? (
          <Link href={href} className="font-medium break-words underline-offset-3 hover:underline">
            {item ? itemName(item) : "An item"}
          </Link>
        ) : (
          <span className="font-medium break-words">{item ? itemName(item) : "An item"}</span>
        )}
        {type && <span className="text-muted-foreground">{typeLabel(type)}</span>}
        <ToneBadge tone={outcomeTone(result.outcome)}>{OUTCOME_LABELS[result.outcome] ?? result.outcome}</ToneBadge>
      </span>
      {reason && <span className="text-muted-foreground text-pretty">{reason}</span>}
      {media.length > 0 && <span className="text-xs text-muted-foreground">Files: {media.map(([outcome, n]) => `${n} ${(MEDIA_OUTCOME_LABELS[outcome] ?? outcome).toLowerCase()}`).join(", ")}</span>}
      {unavailable.length > 0 && (
        <ul className="list-disc ps-5 text-xs text-muted-foreground">
          {unavailable.slice(0, 5).map((m) => (
            <li key={m.audio_file_id}>
              {MEDIA_OUTCOME_LABELS[m.outcome] ?? m.outcome}
              {m.reason ? `: ${unavailableText(m.reason)}` : ""}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function Results({ restore }: { restore: Restore }) {
  const queryClient = useQueryClient();
  const [undoing, setUndoing] = useState(false);
  const [undoJob, setUndoJob] = useState<string | null>(null);
  const [protecting, setProtecting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const results = restore.results ?? {};
  const counts = resultCounts(results);
  const items = new Map((previewReady(restore)?.items ?? []).map((i) => [i.key, i]));
  const entities = Object.entries(results.entities ?? {});
  const finished = isFinished(restore.state);
  const undo = async () => {
    setError(null);
    try {
      const answer = await runProtected(({ waitForProtection }) => restoresApi.undo(restore.id, { waitForProtection }), () => setProtecting(true));
      setUndoJob(answer.job.id);
      toast.success("Undoing the restore.");
      void queryClient.invalidateQueries({ queryKey: restoreKeys.one(restore.id) });
    } catch (caught) {
      // The dialog closes; the refusal is explained on the page.
      setError(caught);
    } finally {
      setProtecting(false);
    }
  };
  const refusal = error === null ? null : (undoRefusal(errorReason(error)) ?? protectionText(error) ?? errorMessage(error));
  return (
    <div className="grid gap-4">
      {finished && (
        <dl className="grid grid-cols-2 gap-3 rounded-xl border p-3 sm:grid-cols-4" data-testid="vault-restore-counts">
          <Fact term="Restored">{counts.restored.toLocaleString("en-US")}</Fact>
          <Fact term="Left as they were">{counts.skipped.toLocaleString("en-US")}</Fact>
          <Fact term="Failed">{counts.failed.toLocaleString("en-US")}</Fact>
          <Fact term="Took">{durationText(restore.duration_s) ?? "Not recorded"}</Fact>
        </dl>
      )}
      {results.error && <Refusal title="The restore failed">{results.error}</Refusal>}
      {results.staging && results.staging.available === false && (
        <Refusal title="The backup’s database couldn’t be opened" tone="warning">
          {results.staging.message ?? "Database items couldn’t be restored."}
        </Refusal>
      )}
      {results.reapplied && (results.reapplied.records ?? 0) > 0 && (
        <p className="text-sm text-muted-foreground">
          {plural(results.reapplied.records ?? 0, "later permanent deletion")} applied again
          {results.reapplied.rows ? ` (${plural(results.reapplied.rows, "row")} removed)` : ""}, so nothing deleted after the point came back.
        </p>
      )}
      {entities.length > 0 && (
        <ul className="grid gap-2" aria-label="What happened to each">
          {entities.map(([key, result]) => (
            <ResultRow key={key} item={items.get(key)} result={result} />
          ))}
        </ul>
      )}
      {results.undone_at ? (
        <div className="grid gap-1 rounded-xl border p-3 text-sm" data-testid="vault-restore-undone">
          <p className="font-medium">
            Undone <When at={results.undone_at} />
          </p>
          <p className="text-muted-foreground">{plural(results.undo?.length ?? 0, "thing")} put back as they were before the restore. What the restore added is still there.</p>
        </div>
      ) : (
        finished && (
          <div className="grid gap-2">
            {undoJob && <JobProgress jobId={undoJob} label="Undoing the restore" />}
            <ProtectingNote active={protecting} />
            {refusal && <Refusal title="Couldn’t undo the restore">{refusal}</Refusal>}
            <div>
              <Button variant="outline" onClick={() => setUndoing(true)} disabled={undoJob !== null} data-testid="vault-restore-undo">
                <RotateCcw aria-hidden /> Undo this restore
              </Button>
            </div>
          </div>
        )
      )}
      <ConfirmDialog
        open={undoing}
        onOpenChange={setUndoing}
        title="Undo this restore?"
        description={<span>What the restore overwrote is put back from the safety snapshot taken before it. What it added stays; delete it yourself if you don’t want it.</span>}
        confirmLabel="Undo restore"
        onConfirm={undo}
      />
    </div>
  );
}

export function RestoreDetail({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [again, setAgain] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const restore = useQuery({
    queryKey: restoreKeys.one(id),
    queryFn: () => restoresApi.get(id),
    refetchInterval: (query) => (query.state.data && inProgress(query.state.data) ? 4000 : false),
  });
  const previewAgain = async (data: Restore) => {
    if (!data.point_id || !data.selection) return;
    setAgain(true);
    try {
      const next = await restoresApi.preview({ point_id: data.point_id, selection: data.selection, conflict_policy: data.conflict_policy });
      router.push(`/vault/restores/${next.id}`);
    } catch (caught) {
      toast.error(errorMessage(caught));
    } finally {
      setAgain(false);
    }
  };
  const cancel = async () => {
    try {
      await restoresApi.cancel(id);
      toast.success("Cancelled.");
      void queryClient.invalidateQueries({ queryKey: restoreKeys.one(id) });
    } catch (caught) {
      toast.error(errorMessage(caught));
      throw caught;
    }
  };
  const data = restore.data;
  return (
    <RecoveryPage
      title="Restore"
      permission="vault.use"
      testId="vault-restore"
      description={data ? `${selectionText(data.selection)} from the recovery point${previewReady(data) ? ` of ${formatDateTime(previewReady(data)?.point.created_at)}` : ""}.` : undefined}
      actions={
        <Button asChild size="sm" variant="ghost">
          <Link href="/vault/restores">
            <ArrowLeft aria-hidden /> All restores
          </Link>
        </Button>
      }
    >
      {restore.isPending ? (
        <LoadingRegion label="Loading the restore">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : restore.isError ? (
        <ErrorState error={restore.error} title="Couldn’t load this restore" onRetry={() => void restore.refetch()} />
      ) : data ? (
        <div className="grid gap-5">
          <div className="flex flex-wrap items-center gap-2">
            <ToneBadge tone={stateTone(data)}>{restoreStateLabel(data)}</ToneBadge>
            <span className="text-sm text-muted-foreground">
              <When at={data.created_at} prefix="Asked" /> · {POLICY_TEXT[data.conflict_policy]?.label ?? data.conflict_policy}
            </span>
            {cancellable(data) && (
              <Button size="sm" variant="outline" onClick={() => setCancelling(true)} data-testid="vault-restore-cancel">
                <X aria-hidden /> Cancel
              </Button>
            )}
            {(data.state === "expired" || (data.state === "preview" && data.preview?.state === "failed")) && data.point_id && (
              <Button size="sm" onClick={() => void previewAgain(data)} disabled={again}>
                {again ? "Preparing…" : "Preview again"}
              </Button>
            )}
          </div>

          {data.state === "preview" && (data.preview?.state ?? "preparing") === "preparing" && (
            <JobProgress jobId={data.job_id} label="Preparing the preview" message="Sonara is reading the recovery point and working out what would change. The preview appears here when it’s ready." />
          )}
          {(data.state === "ready" || data.state === "running") && (
            <JobProgress jobId={data.job_id} label={data.state === "ready" ? "The restore is about to start" : (stepText(data.job_step) ?? "Restoring")} message="You can leave this page; the restore carries on." />
          )}
          {data.preview?.state === "failed" && (
            <Refusal title="The preview failed">{"error" in data.preview ? data.preview.error : "The preview stopped."}</Refusal>
          )}
          {data.state === "expired" && <Refusal title="This preview has expired" tone="warning">Previews last an hour. Preview the restore again to see what would change now.</Refusal>}

          {previewReady(data) && (data.state === "preview" || data.state === "expired") && <Preview restore={data} preview={previewReady(data) as PreviewReady} />}
          {(data.state === "running" || isFinished(data.state)) && (
            <RecoverySection id="vault-restore-results" title={isFinished(data.state) ? "Results" : "So far"}>
              <Results restore={data} />
            </RecoverySection>
          )}
          {data.started_at && (
            <p className="text-xs text-muted-foreground">
              Started {formatDateTime(data.started_at)}
              {data.finished_at ? ` · finished ${formatDateTime(data.finished_at)}` : ""}
            </p>
          )}
        </div>
      ) : (
        <EmptyState title="Restore not found" />
      )}
      <ConfirmDialog
        open={cancelling}
        onOpenChange={setCancelling}
        title="Cancel this restore?"
        description={
          <span>
            {data?.state === "preview"
              ? "Sonara stops preparing the preview. Nothing has changed."
              : "The restore stops between items: what’s already restored stays, and can be undone afterwards."}
          </span>
        }
        confirmLabel="Cancel restore"
        destructive
        onConfirm={cancel}
      />
    </RecoveryPage>
  );
}
