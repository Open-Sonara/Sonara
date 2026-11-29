"use client";

import { ChevronDown, ChevronUp, FlaskConical, LoaderCircle, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { FlowTestRequest } from "@/lib/flow/api";
import { type CatalogIndex, isTriggerNode, nodeTitle } from "@/lib/flow/editor/graph";
import type { FlowExecution, FlowExecutionState, FlowFieldType, FlowGraph, FlowStep } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { STEP_STATE_LABELS, stepTone } from "./category";
import { EntityPicker, type EntityLists } from "./entity-picker";

const SAMPLE_ENTITIES = ["track", "album", "artist", "playlist", "user", "device"] as const;
type SampleEntity = (typeof SAMPLE_ENTITIES)[number];
const ENTITY_LABELS: Record<SampleEntity, string> = { track: "A track", album: "An album", artist: "An artist", playlist: "A playlist", user: "A person", device: "A device" };

export const FINISHED_STATES: ReadonlySet<FlowExecutionState> = new Set(["completed", "partial", "failed", "cancelled", "timed_out", "skipped"]);

const EXECUTION_LABELS: Record<FlowExecutionState, string> = {
  pending: "Pending",
  running: "Running",
  waiting: "Waiting",
  awaiting_approval: "Awaiting approval",
  completed: "Completed",
  partial: "Partly completed",
  failed: "Failed",
  cancelled: "Cancelled",
  timed_out: "Timed out",
  skipped: "Skipped",
};

export function executionTone(state: FlowExecutionState): "good" | "warning" | "bad" | "neutral" {
  if (state === "completed") return "good";
  if (state === "failed" || state === "timed_out") return "bad";
  if (state === "partial" || state === "running" || state === "pending" || state === "waiting" || state === "awaiting_approval") return "warning";
  return "neutral";
}

/** What kind of sample the workflow's triggers can take. */
export function sampleOptions(graph: FlowGraph, index: CatalogIndex): { entities: SampleEntity[]; payload: boolean; approvals: boolean } {
  const entities = new Set<SampleEntity>();
  let payload = false;
  for (const node of graph.nodes) {
    if (!isTriggerNode(node, index)) continue;
    if (node.type === "trigger.webhook") payload = true;
    if (node.type === "trigger.manual") {
      const entity = node.config.entity;
      if (typeof entity === "string" && (SAMPLE_ENTITIES as readonly string[]).includes(entity)) entities.add(entity as SampleEntity);
      continue;
    }
    for (const p of index.get(node.type)?.produces ?? []) {
      const root = p.path.split(".")[0];
      if ((SAMPLE_ENTITIES as readonly string[]).includes(root)) entities.add(root as SampleEntity);
    }
    if (node.type.startsWith("trigger.module.")) payload = true;
  }
  return { entities: [...entities], payload, approvals: graph.nodes.some((n) => n.type === "logic.approval") };
}

/**
 * Starts a test run of the current draft: actions only describe what they would do, read-only steps really run,
 * waits are skipped and approvals take the chosen answer. The sample stands in for the trigger.
 */
export function TestRunDialog({
  open,
  onOpenChange,
  graph,
  index,
  lists,
  labels,
  onLabel,
  onRun,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  graph: FlowGraph;
  index: CatalogIndex;
  lists: EntityLists;
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  onRun: (request: FlowTestRequest) => Promise<void>;
}) {
  const options = useMemo(() => sampleOptions(graph, index), [graph, index]);
  const [kind, setKind] = useState<"none" | "entity" | "payload">(options.entities.length > 0 ? "entity" : options.payload ? "payload" : "none");
  const [entityType, setEntityType] = useState<SampleEntity>(options.entities[0] ?? "track");
  const [entityId, setEntityId] = useState<string | null>(null);
  const [payload, setPayload] = useState("{\n  \n}");
  const [approvals, setApprovals] = useState<"approved" | "rejected">("approved");
  const [busy, setBusy] = useState(false);
  const triggers = useMemo(() => graph.nodes.filter((n) => isTriggerNode(n, index) && !n.disabled), [graph.nodes, index]);
  const [triggerId, setTriggerId] = useState<string | null>(null);
  const startAt = triggers.find((t) => t.id === triggerId) ?? triggers[0] ?? null;
  const hasTrigger = startAt !== null;

  let payloadError: string | null = null;
  let parsed: Record<string, unknown> | null = null;
  if (kind === "payload") {
    try {
      const value: unknown = JSON.parse(payload);
      if (value && typeof value === "object" && !Array.isArray(value)) parsed = value as Record<string, unknown>;
      else payloadError = "The payload must be a JSON object ({ … }).";
    } catch {
      payloadError = "Not valid JSON.";
    }
  }
  const ready = hasTrigger && !(kind === "entity" && !entityId) && !(kind === "payload" && !parsed);

  const run = async () => {
    const request: FlowTestRequest = { graph };
    if (kind === "entity" && entityId) request.sample = { entity_type: entityType, entity_id: entityId };
    if (kind === "payload" && parsed) request.sample = { payload: parsed };
    if (startAt) request.sample = { ...request.sample, trigger_node_id: startAt.id };
    if (options.approvals) request.approvals = approvals;
    setBusy(true);
    try {
      await onRun(request);
      onOpenChange(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Test run</DialogTitle>
          <DialogDescription>
            Runs the draft as it is now without changing anything: actions only describe what they would do, read-only steps really run, and waits are skipped. Test runs don’t count
            towards limits.
          </DialogDescription>
        </DialogHeader>
        {!hasTrigger ? (
          <p className="text-sm text-destructive">Add a trigger first: a test starts where the workflow would.</p>
        ) : (
          <div className="grid gap-4">
            {triggers.length > 1 && startAt && (
              <FormField label="Start from">
                {(control) => (
                  <SelectField {...control} value={startAt.id} onValueChange={setTriggerId} options={triggers.map((t) => ({ value: t.id, label: nodeTitle(t, index.get(t.type)) }))} />
                )}
              </FormField>
            )}
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">Start it with</legend>
              <RadioGroup value={kind} onValueChange={(v) => setKind(v as typeof kind)} className="grid gap-2">
                <Label className="flex items-center gap-2 font-normal">
                  <RadioGroupItem value="none" /> Nothing in particular
                </Label>
                {options.entities.length > 0 && (
                  <Label className="flex items-center gap-2 font-normal">
                    <RadioGroupItem value="entity" /> An item from the library
                  </Label>
                )}
                <Label className="flex items-center gap-2 font-normal">
                  <RadioGroupItem value="payload" /> A JSON payload{options.payload ? " (like a webhook body)" : ""}
                </Label>
              </RadioGroup>
            </fieldset>
            {kind === "entity" && (
              <div className="grid gap-2 sm:grid-cols-[10rem_1fr]">
                <SelectField
                  aria-label="Kind of item"
                  value={entityType}
                  onValueChange={(v) => {
                    setEntityType(v);
                    setEntityId(null);
                  }}
                  options={options.entities.map((e) => ({ value: e, label: ENTITY_LABELS[e] }))}
                />
                <EntityPicker type={entityType as FlowFieldType} value={entityId} onChange={setEntityId} label={ENTITY_LABELS[entityType]} lists={lists} labels={labels} onLabel={onLabel} />
              </div>
            )}
            {kind === "payload" && (
              <FormField label="Payload" error={payloadError} hint="Becomes the trigger’s data (trigger.body for webhooks).">
                {(control) => <Textarea {...control} value={payload} onChange={(e) => setPayload(e.target.value)} rows={6} className="font-mono text-xs" spellCheck={false} />}
              </FormField>
            )}
            {options.approvals && (
              <FormField label="Approval steps in this test">
                {(control) => (
                  <SelectField
                    {...control}
                    value={approvals}
                    onValueChange={setApprovals}
                    options={[
                      { value: "approved", label: "Approve them" },
                      { value: "rejected", label: "Reject them" },
                    ]}
                  />
                )}
              </FormField>
            )}
          </div>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            Cancel
          </Button>
          <Button type="button" onClick={run} disabled={!ready || busy}>
            {busy ? <LoaderCircle className="animate-spin" aria-hidden /> : <FlaskConical aria-hidden />}
            {busy ? "Starting…" : "Run test"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function wouldText(step: FlowStep): string | null {
  const out = step.output;
  if (out && typeof out === "object" && typeof (out as { would?: unknown }).would === "string") return (out as { would: string }).would;
  return null;
}

/** The test results drawer: every step with its state, what it would have done, and its output. */
export function TestResults({ execution, polling, onClose, onSelectNode }: { execution: FlowExecution; polling: boolean; onClose: () => void; onSelectNode: (nodeId: string) => void }) {
  const [open, setOpen] = useState(true);
  const steps = [...execution.steps].sort((a, b) => (a.started_at ?? "").localeCompare(b.started_at ?? ""));
  return (
    <section className="flex max-h-[45%] min-h-0 flex-col border-t bg-card" aria-label="Test results">
      <div className="flex items-center gap-2 px-3 py-2">
        <FlaskConical className="size-4 text-muted-foreground" aria-hidden />
        <h3 className="text-sm font-semibold">Test run</h3>
        <ToneBadge tone={executionTone(execution.state)}>{EXECUTION_LABELS[execution.state]}</ToneBadge>
        {polling && <LoaderCircle className="size-3.5 animate-spin text-muted-foreground" aria-label="Still running" />}
        <span className="truncate text-xs text-muted-foreground">
          {execution.steps_total} step{execution.steps_total === 1 ? "" : "s"}
          {execution.steps_failed > 0 ? `, ${execution.steps_failed} failed` : ""}
          {execution.duration_ms !== null ? ` · ${(execution.duration_ms / 1000).toFixed(1)} s` : ""}
          {execution.reason ? ` · ${execution.reason}` : ""}
        </span>
        <div className="ml-auto flex items-center">
          <Button type="button" size="icon-sm" variant="ghost" onClick={() => setOpen((o) => !o)} aria-label={open ? "Hide the steps" : "Show the steps"} aria-expanded={open}>
            {open ? <ChevronDown aria-hidden /> : <ChevronUp aria-hidden />}
          </Button>
          <Button type="button" size="icon-sm" variant="ghost" onClick={onClose} aria-label="Close the test results">
            <X aria-hidden />
          </Button>
        </div>
      </div>
      {open && (
        <ol className="scrollbar-thin min-h-0 flex-1 overflow-y-auto border-t px-3 py-2">
          {steps.length === 0 && <li className="py-2 text-sm text-muted-foreground">{polling ? "Waiting for the first step…" : "No steps ran."}</li>}
          {steps.map((step) => {
            const would = wouldText(step);
            return (
              <li key={step.id} className="grid gap-1 border-b py-2 last:border-b-0">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <button type="button" className="min-w-0 truncate font-medium hover:underline" onClick={() => onSelectNode(step.node_id)}>
                    {step.label}
                  </button>
                  <ToneBadge tone={stepTone(step.state)}>{STEP_STATE_LABELS[step.state]}</ToneBadge>
                  {step.simulated && <ToneBadge tone="neutral">Simulated</ToneBadge>}
                  {step.item_index !== null && <span className="text-xs text-muted-foreground">item {step.item_index + 1}</span>}
                  {step.attempt > 1 && <span className="text-xs text-muted-foreground">attempt {step.attempt}</span>}
                  {step.duration_ms !== null && <span className="ml-auto text-xs tabular-nums text-muted-foreground">{step.duration_ms} ms</span>}
                </div>
                {would && (
                  <p className="text-sm">
                    <span className="text-muted-foreground">Would: </span>
                    {would}
                  </p>
                )}
                {step.error && (
                  <p className="text-sm text-destructive">
                    {step.error.message} <span className="font-mono text-xs">({step.error.code})</span>
                  </p>
                )}
                {step.output !== null && step.output !== undefined && (
                  <details className="text-xs">
                    <summary className="cursor-pointer text-muted-foreground">Output</summary>
                    <pre className={cn("mt-1 max-h-48 overflow-auto rounded-md bg-muted/60 p-2 font-mono text-[0.7rem]")}>{JSON.stringify(step.output, null, 2)}</pre>
                  </details>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
