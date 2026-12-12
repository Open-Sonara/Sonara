"use client";

/**
 * Sonara Vault (Phase 40), W2: a workflow's versions in the Flow editor. Each published graph is a version; compare
 * one with the draft or with another version, and restore one into the draft. A restore never publishes: the draft
 * waits for review, confirmations of permanent actions come back off, and a graph with steps that delete, send data
 * out or download music turns the workflow off. Secrets come back with the version (so webhooks keep working) and
 * are never shown here, only that they changed.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowLeft, ArrowLeftRight, RotateCcw } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { flowApi, flowKeys } from "@/lib/flow/api";
import type { FlowWorkflow } from "@/lib/flow/types";
import { plural } from "@/lib/vault/entities";
import {
  isDraftUnpublished,
  revisionKeys,
  revisionsApi,
  showChange,
  showConfigChange,
  type FlowEdgeRef,
  type FlowVersionCompare,
  type FlowVersionRestoreResult,
} from "@/lib/vault/revisions";
import { RevisionsLink } from "./revisions-link";
import { Refusal, VaultAccessNeeded, When, useVaultAccess } from "./shared";

type View = { kind: "list" } | { kind: "compare"; a: number; b: number | null } | { kind: "restore"; number: number } | { kind: "result"; result: FlowVersionRestoreResult };

function nodeLabels(data: FlowVersionCompare): Map<string, string> {
  const map = new Map<string, string>();
  for (const node of [...data.nodes.added, ...data.nodes.removed, ...data.nodes.changed]) map.set(node.node_id, node.label || node.type);
  return map;
}

function edgeText(edge: FlowEdgeRef, labels: Map<string, string>): string {
  const end = (id: string, port: string | null) => `${labels.get(id) ?? "a step"}${port ? ` (${port})` : ""}`;
  return `${end(edge.source, edge.source_port)} → ${end(edge.target, edge.target_port)}`;
}

function Names({ title, names, testId }: { title: string; names: string[]; testId: string }) {
  if (names.length === 0) return null;
  return (
    <p className="text-sm" data-testid={testId}>
      <span className="font-medium">{title}: </span>
      {names.join(", ")}
    </p>
  );
}

/** Steps, connections and variables that differ between two versions (or a version and the draft). */
export function FlowCompareView({ data, beforeLabel, afterLabel }: { data: FlowVersionCompare; beforeLabel: string; afterLabel: string }) {
  const labels = nodeLabels(data);
  const { nodes, edges, variables } = data;
  const empty =
    nodes.added.length + nodes.removed.length + nodes.changed.length + edges.added.length + edges.removed.length + variables.added.length + variables.removed.length + variables.changed.length ===
    0;
  if (empty) {
    return (
      <p className="rounded-xl border bg-muted/40 p-3 text-sm" data-testid="flow-compare-same">
        No differences: {beforeLabel.toLowerCase()} and {afterLabel.toLowerCase()} have the same steps.
      </p>
    );
  }
  return (
    <div className="grid gap-3" data-testid="flow-compare">
      <Names title="Steps added" names={nodes.added.map((n) => n.label || n.type)} testId="flow-compare-added" />
      <Names title="Steps removed" names={nodes.removed.map((n) => n.label || n.type)} testId="flow-compare-removed" />
      {nodes.changed.length > 0 && (
        <section aria-label="Changed steps" className="grid gap-2">
          <h4 className="text-sm font-semibold">Steps changed</h4>
          <ul className="grid gap-2">
            {nodes.changed.map((node) => (
              <li key={node.node_id} className="grid min-w-0 gap-1 rounded-lg border bg-background/40 px-3 py-2 text-sm" data-testid="flow-compare-changed">
                <span className="font-medium break-words">{node.label || node.type}</span>
                <ul className="grid gap-0.5">
                  {[...node.fields.map((f) => showChange(f)), ...node.config.map(showConfigChange)].map((shown) => (
                    <li key={shown.field} className="min-w-0 break-words">
                      <span className="text-muted-foreground">{shown.label}: </span>
                      {shown.hidden ? (
                        "changed (the value isn’t shown)"
                      ) : (
                        <>
                          {shown.before}
                          <span aria-hidden> → </span>
                          <span className="sr-only"> changed to </span>
                          {shown.after}
                        </>
                      )}
                    </li>
                  ))}
                  {node.moved && <li className="text-muted-foreground">Moved on the canvas</li>}
                </ul>
              </li>
            ))}
          </ul>
        </section>
      )}
      <Names title="Connections added" names={edges.added.map((e) => edgeText(e, labels))} testId="flow-compare-edges-added" />
      <Names title="Connections removed" names={edges.removed.map((e) => edgeText(e, labels))} testId="flow-compare-edges-removed" />
      <Names title="Variables added" names={variables.added} testId="flow-compare-variables-added" />
      <Names title="Variables removed" names={variables.removed} testId="flow-compare-variables-removed" />
      <Names title="Variables changed" names={variables.changed} testId="flow-compare-variables-changed" />
    </div>
  );
}

function ReviewList({ title, description, items, testId }: { title: string; description?: string; items: { key: string; text: string }[]; testId: string }) {
  if (items.length === 0) return null;
  return (
    <section className="grid gap-1" data-testid={testId}>
      <h4 className="text-sm font-semibold">{title}</h4>
      {description && <p className="text-xs text-muted-foreground text-pretty">{description}</p>}
      <ul className="grid list-disc gap-0.5 ps-5 text-sm">
        {items.map((item) => (
          <li key={item.key} className="break-words">
            {item.text}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** What to look at after a version came back into the draft. */
export function FlowRestoreReview({ result }: { result: FlowVersionRestoreResult }) {
  const review = result.review;
  const labels = new Map<string, string>();
  for (const item of [...review.destructive, ...review.external, ...review.acquisition]) labels.set(item.node_id, item.label);
  const label = (id: string | null) => (id ? (labels.get(id) ?? "A step") : "The workflow");
  const confirmations = Object.entries(result.confirmations_turned_off ?? {});
  const confirmed = new Set(confirmations.map(([id]) => id));
  const problems = review.validation?.errors ?? [];
  return (
    <div className="grid gap-4" role="status" data-testid="flow-restore-review">
      <p className="text-sm text-pretty">
        Version {result.version} is in the draft. Nothing is published: review the steps, then publish to use it. Its secrets came back with it, so webhooks and credentials
        keep working.
      </p>
      {result.turned_off && (
        <Refusal title="The workflow was turned off" tone="warning">
          <p>It has steps that delete things, send data out of Sonara or download music. Turn it on again once you’ve reviewed and published it.</p>
        </Refusal>
      )}
      {!result.turned_off && result.risky && (
        <p className="text-sm text-muted-foreground">It has steps that delete things, send data out of Sonara or download music. It stays off until you turn it on.</p>
      )}
      <ReviewList
        title="Confirmations turned off"
        description="Their “permanently”-style options came back off. Turn each on again in the step’s settings only if you mean it."
        items={confirmations.map(([id, keys]) => ({ key: id, text: `${label(id)}: ${keys.map((k) => k.replace(/_/g, " ")).join(", ")}` }))}
        testId="flow-review-confirmations"
      />
      <ReviewList
        title="Changes it can’t undo"
        items={review.destructive.filter((d) => !confirmed.has(d.node_id)).map((d) => ({ key: d.node_id, text: `${d.label}: ${d.message}` }))}
        testId="flow-review-destructive"
      />
      <ReviewList title="Reaches outside Sonara" items={review.external.map((d) => ({ key: d.node_id, text: `${d.label}: ${d.message}` }))} testId="flow-review-external" />
      <ReviewList title="Downloads music" items={review.acquisition.map((d) => ({ key: d.node_id, text: `${d.label}: ${d.message}` }))} testId="flow-review-acquisition" />
      <ReviewList
        title="Fields to fill in"
        items={review.needs_setup.map((s, i) => ({ key: `${s.node_id}-${s.field}-${i}`, text: `${label(s.node_id)}: ${s.field.replace(/^variables\./, "variable ").replace(/_/g, " ")}` }))}
        testId="flow-review-setup"
      />
      <ReviewList
        title="Permissions you don’t have"
        description="Steps that need them fail when they run."
        items={review.permissions_missing.map((p) => ({ key: p, text: p }))}
        testId="flow-review-permissions"
      />
      <ReviewList
        title="Modules that aren’t installed"
        items={review.modules_missing.map((m) => ({ key: m.id, text: m.version ? `${m.id} (${m.version})` : m.id }))}
        testId="flow-review-modules"
      />
      <ReviewList
        title={`${plural(problems.length, "problem")} to fix before publishing`}
        items={problems.slice(0, 10).map((p, i) => ({ key: `${p.node_id}-${p.field}-${i}`, text: p.node_id ? `${label(p.node_id)}: ${p.message}` : p.message }))}
        testId="flow-review-problems"
      />
    </div>
  );
}

function CompareSection({ workflow, a, b, numbers, onChange }: { workflow: FlowWorkflow; a: number; b: number | null; numbers: number[]; onChange: (b: number | null) => void }) {
  // Older first, so "before" and "after" read in time order; the draft is always the newest.
  const [from, to] = b !== null && b < a ? [b, a] : [a, b];
  const compare = useQuery({ queryKey: revisionKeys.flowCompare(workflow.id, from, to), queryFn: () => revisionsApi.flowCompare(workflow.id, from, to), retry: false });
  const options = [{ value: "draft", label: "The draft" }, ...numbers.filter((n) => n !== a).map((n) => ({ value: String(n), label: `Version ${n}` }))];
  return (
    <div className="grid gap-3">
      <FormField label={`Compare version ${a} with`} className="sm:max-w-xs">
        {(control) => <SelectField {...control} value={b === null ? "draft" : String(b)} onValueChange={(v) => onChange(v === "draft" ? null : Number(v))} options={options} />}
      </FormField>
      {compare.isPending ? (
        <LoadingRegion label="Comparing">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : compare.isError ? (
        <ErrorState error={compare.error} title="Couldn’t compare them" onRetry={() => void compare.refetch()} />
      ) : (
        <FlowCompareView data={compare.data} beforeLabel={`Version ${from}`} afterLabel={to === null ? "The draft" : `Version ${to}`} />
      )}
    </div>
  );
}

export function FlowVersionsDialog({
  workflow,
  open,
  onOpenChange,
  readOnly,
  beforeRestore,
  onRestored,
}: {
  workflow: FlowWorkflow;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  readOnly: boolean;
  /** Saves the editor's changes first; false when they couldn't be saved (the restore doesn't go ahead). */
  beforeRestore: () => Promise<boolean>;
  /** Loads the restored draft into the editor. */
  onRestored: (result: FlowVersionRestoreResult) => Promise<void> | void;
}) {
  const access = useVaultAccess();
  const [view, setView] = useState<View>({ kind: "list" });
  const [unsaved, setUnsaved] = useState(false);
  const versions = useQuery({ queryKey: flowKeys.versions(workflow.id), queryFn: () => flowApi.versions(workflow.id), enabled: open && access.use });
  const items = [...(versions.data?.items ?? [])].sort((x, y) => y.number - x.number);
  const numbers = items.map((v) => v.number);

  const restore = useMutation({
    mutationFn: async ({ number, discard }: { number: number; discard: boolean }) => {
      setUnsaved(false);
      if (!(await beforeRestore())) {
        setUnsaved(true);
        return null;
      }
      return revisionsApi.flowRestore(workflow.id, number, { discard_draft: discard });
    },
    onSuccess: async (result) => {
      if (!result) return;
      await onRestored(result);
      setView({ kind: "result", result });
      toast.success(`Version ${result.version} is in the draft`);
    },
  });

  const close = (next: boolean) => {
    onOpenChange(next);
    if (!next) {
      setView({ kind: "list" });
      restore.reset();
      setUnsaved(false);
    }
  };
  const back = (
    <Button variant="ghost" size="sm" className="justify-self-start" onClick={() => setView({ kind: "list" })}>
      <ArrowLeft aria-hidden /> All versions
    </Button>
  );

  let body: ReactNode;
  if (!access.use) {
    body = <VaultAccessNeeded permission="vault.use" what="Versions" demo={access.demo} />;
  } else if (view.kind === "compare") {
    body = (
      <div className="grid gap-3">
        {back}
        <CompareSection workflow={workflow} a={view.a} b={view.b} numbers={numbers} onChange={(b) => setView({ kind: "compare", a: view.a, b })} />
      </div>
    );
  } else if (view.kind === "restore") {
    const number = view.number;
    body = (
      <div className="grid gap-3" data-testid="flow-version-restore">
        {back}
        <p className="text-sm text-pretty">
          Version {number}’s steps replace the draft, secrets included. Nothing is published: you review the draft, then publish it to use it. Confirmations of permanent
          actions come back off, and a workflow with steps that delete things, send data out or download music is turned off.
        </p>
        {unsaved && (
          <Refusal title="Your latest changes aren’t saved">
            <p>Save them first (see the save status in the toolbar), or load the newer version, then restore.</p>
          </Refusal>
        )}
        {restore.isError &&
          (isDraftUnpublished(restore.error) ? (
            <Refusal
              title="The draft has changes that aren’t published"
              tone="warning"
              action={
                <Button size="sm" variant="destructive" onClick={() => restore.mutate({ number, discard: true })} disabled={restore.isPending}>
                  Discard the draft and restore
                </Button>
              }
            >
              <p>Restoring replaces the draft, so those changes would be lost. Publish them first to keep them as a version, or discard them.</p>
            </Refusal>
          ) : (
            <Refusal title="Couldn’t restore it">
              <p>{errorMessage(restore.error, "Nothing was changed.")}</p>
            </Refusal>
          ))}
      </div>
    );
  } else if (view.kind === "result") {
    body = <FlowRestoreReview result={view.result} />;
  } else if (versions.isPending) {
    body = (
      <LoadingRegion label="Loading versions">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  } else if (versions.isError) {
    body = <ErrorState error={versions.error} title="Couldn’t load the versions" onRetry={() => void versions.refetch()} />;
  } else if (items.length === 0) {
    body = <EmptyState title="No versions yet" description="Each time you publish, the published steps are kept as a version." />;
  } else {
    body = (
      <ul className="grid gap-2" aria-label="Versions">
        {items.map((version) => (
          <li key={version.number} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 p-3" data-testid="flow-version">
            <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
              <p className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-medium">Version {version.number}</span>
                {workflow.version === version.number && <ToneBadge tone="good">Published</ToneBadge>}
              </p>
              <p className="text-xs text-muted-foreground">
                <When at={version.created_at} />
                {version.created_by ? ` · by ${version.created_by.name}` : ""}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" onClick={() => setView({ kind: "compare", a: version.number, b: null })}>
                <ArrowLeftRight aria-hidden /> Compare <span className="sr-only">version {version.number}</span>
              </Button>
              {!readOnly && (
                <Button size="sm" variant="outline" onClick={() => setView({ kind: "restore", number: version.number })}>
                  <RotateCcw aria-hidden /> Restore… <span className="sr-only">version {version.number}</span>
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="flow-versions">
        <DialogHeader>
          <DialogTitle>{view.kind === "restore" ? `Restore version ${view.number}` : view.kind === "result" ? "Restored into the draft" : "Versions"}</DialogTitle>
          <DialogDescription>
            {readOnly ? "Each published version of this workflow. You can compare them; restoring needs edit access." : "Each published version of this workflow. Compare one with the draft, or bring it back into the draft."}
          </DialogDescription>
        </DialogHeader>
        {body}
        <DialogFooter className="flex-wrap sm:justify-between">
          {view.kind === "list" && access.use ? <RevisionsLink entityType="flow_workflow" entityId={workflow.id} label="Name and options history" /> : <span />}
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => close(false)}>
              {view.kind === "result" ? "Review the draft" : "Close"}
            </Button>
            {view.kind === "restore" && (
              <Button onClick={() => restore.mutate({ number: view.number, discard: false })} disabled={restore.isPending} data-testid="flow-version-restore-confirm">
                <RotateCcw aria-hidden /> {restore.isPending ? "Restoring…" : `Restore version ${view.number}`}
              </Button>
            )}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
