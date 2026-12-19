"use client";

import { CalendarClock, Copy, Group, KeyRound, Trash2, Ungroup, X } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { RETRY_KEY, fieldValue, isFieldVisible, readRetry } from "@/lib/flow/editor/fields";
import { type CatalogIndex, type Selection, connectableTargets, nodeTitle, outputPorts, selectionSize } from "@/lib/flow/editor/graph";
import type { VariableSuggestion } from "@/lib/flow/editor/variables";
import type { FlowCatalog, FlowGraph, FlowGroup, FlowNode, FlowNodeResult, FlowNote, FlowWorkflow } from "@/lib/flow/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { STEP_STATE_LABELS, categoryStyle, stepTone } from "./category";
import type { NodeProblems, TestOverlay } from "./editor-context";
import type { EntityLists } from "./entity-picker";
import { FieldInput } from "./field-input";

export interface ConfigActions {
  updateNode: (id: string, patch: Partial<Omit<FlowNode, "id">>, key?: string) => void;
  setConfig: (id: string, key: string, value: unknown) => void;
  connect: (source: string, sourcePort: string, target: string, targetPort: string) => void;
  disconnect: (edgeId: string) => void;
  deleteSelection: () => void;
  duplicateSelection: () => void;
  groupSelection: () => void;
  ungroup: (groupId: string) => void;
  updateGroup: (id: string, patch: Partial<Omit<FlowGroup, "id">>, key?: string) => void;
  updateNote: (id: string, patch: Partial<Omit<FlowNote, "id">>, key?: string) => void;
  clearSelection: () => void;
  saveDescription: (text: string) => void;
  /** A new secret address for a published webhook trigger (null when you may not: owner and Flow administrators only). */
  regenerateWebhook: ((nodeId: string) => Promise<void>) | null;
}

export interface ConfigPanelProps {
  graph: FlowGraph;
  index: CatalogIndex;
  catalog: FlowCatalog;
  workflow: FlowWorkflow;
  selection: Selection;
  readOnly: boolean;
  problems: ReadonlyMap<string, NodeProblems>;
  results: Readonly<Record<string, FlowNodeResult>>;
  test: ReadonlyMap<string, TestOverlay> | null;
  variablesFor: (nodeId: string) => VariableSuggestion[];
  lists: EntityLists;
  labels: Readonly<Record<string, string>>;
  onLabel: (id: string, name: string) => void;
  actions: ConfigActions;
}

/** The side panel's first tab: whatever is selected (a step, a group, a note, several things) or the workflow itself. */
export function ConfigPanel(props: ConfigPanelProps) {
  const { selection, graph } = props;
  const count = selectionSize({ ...selection, edges: [] });
  if (count === 1 && selection.nodes.length === 1) {
    const node = graph.nodes.find((n) => n.id === selection.nodes[0]);
    if (node) return <NodeConfig key={node.id} {...props} node={node} />;
  }
  if (count === 1 && selection.groups.length === 1) {
    const group = graph.groups.find((g) => g.id === selection.groups[0]);
    if (group) return <GroupConfig key={group.id} {...props} group={group} />;
  }
  if (count === 1 && selection.notes.length === 1) {
    const note = graph.notes.find((a) => a.id === selection.notes[0]);
    if (note) return <NoteConfig key={note.id} {...props} note={note} />;
  }
  if (count > 1) return <MultiConfig {...props} count={count} />;
  return <WorkflowInfo {...props} />;
}

function PanelHeader({ title, kind, onClose }: { title: string; kind: string; onClose: () => void }) {
  return (
    <div className="flex items-start gap-2">
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p className="text-[0.7rem] font-medium uppercase tracking-wide text-muted-foreground">{kind}</p>
        <h3 className="truncate text-base font-semibold">{title}</h3>
      </div>
      <Button type="button" size="icon-sm" variant="ghost" onClick={onClose} aria-label="Close and clear the selection">
        <X aria-hidden />
      </Button>
    </div>
  );
}

/** A webhook trigger's secret address: made when the version with this trigger is published, shown once, replaceable. */
function WebhookAddress({ node, workflow, actions }: { node: FlowNode; workflow: FlowWorkflow; actions: ConfigActions }) {
  const [confirming, setConfirming] = useState(false);
  const hook = workflow.webhooks?.find((w) => w.node_id === node.id && w.configured);
  const regenerate = actions.regenerateWebhook;
  return (
    <section className="grid gap-2 rounded-xl border p-3 text-sm" aria-label="Webhook address" data-testid="flow-webhook-address">
      <p className="flex items-center gap-1.5 font-medium">
        <KeyRound className="size-3.5 text-muted-foreground" aria-hidden /> Address
      </p>
      {hook ? (
        <>
          <p className="text-muted-foreground">
            This trigger has a secret address{hook.created_at ? ` (made ${formatRelativeTime(hook.created_at)})` : ""}. It was shown once, when it was made
            {hook.signed ? "; requests must be signed with the signing secret" : ""}.
          </p>
          {regenerate && (
            <Button type="button" size="sm" variant="outline" className="justify-self-start" onClick={() => setConfirming(true)}>
              Make a new address
            </Button>
          )}
          {regenerate && (
            <ConfirmDialog
              open={confirming}
              onOpenChange={setConfirming}
              title="Make a new webhook address?"
              description="The current address stops working at once. The new one is shown once, so copy it before closing."
              confirmLabel="Make a new address"
              onConfirm={() => regenerate(node.id)}
            />
          )}
        </>
      ) : (
        <p className="text-muted-foreground">Publish the workflow to get its secret address. It’s shown once, right after publishing.</p>
      )}
    </section>
  );
}

/** A schedule trigger's next and last run, from the published version's schedule. */
function ScheduleTimes({ node, workflow }: { node: FlowNode; workflow: FlowWorkflow }) {
  const schedule = workflow.schedules?.find((s) => s.node_id === node.id);
  return (
    <section className="grid gap-1 rounded-xl border p-3 text-sm" aria-label="Schedule" data-testid="flow-schedule-times">
      <p className="flex items-center gap-1.5 font-medium">
        <CalendarClock className="size-3.5 text-muted-foreground" aria-hidden /> Schedule
      </p>
      {!schedule ? (
        <p className="text-muted-foreground">Publish the workflow to schedule it. It runs on schedule once it’s turned on.</p>
      ) : (
        <>
          <p data-testid="flow-schedule-next">
            {schedule.next_run_at ? (
              <>
                Next run {formatRelativeTime(schedule.next_run_at)} <span className="text-muted-foreground">({formatDateTime(schedule.next_run_at)})</span>
              </>
            ) : (
              <span className="text-muted-foreground">No next run: the schedule has ended.</span>
            )}
          </p>
          {schedule.last_run_at && <p className="text-muted-foreground">Last run {formatDateTime(schedule.last_run_at)}</p>}
          {!workflow.enabled && <p className="text-xs text-muted-foreground">The workflow is off, so it won’t run until it’s turned on.</p>}
        </>
      )}
    </section>
  );
}

function NodeConfig({ node, index, catalog, graph, workflow, readOnly, problems, results, test, variablesFor, lists, labels, onLabel, actions }: ConfigPanelProps & { node: FlowNode }) {
  const nt = index.get(node.type);
  const style = categoryStyle(node.type, nt);
  const title = nodeTitle(node, nt);
  const nodeProblems = problems.get(node.id);
  const variables = variablesFor(node.id);
  const env = { catalog, variables, graphVariables: graph.variables, lists, labels, onLabel, config: node.config, readOnly, step: { type: node.type, graph } };
  const result = results[node.id];
  const testStep = test?.get(node.id);
  const isAction = nt?.category === "action" || node.type.startsWith("module.");
  const retry = readRetry(node.config);
  const general = (nodeProblems?.errors ?? []).filter((p) => !p.field);
  const generalWarnings = (nodeProblems?.warnings ?? []).filter((p) => !p.field);

  return (
    <div className="grid gap-4">
      <PanelHeader title={title} kind={nt ? `${style.label} · ${nt.label}` : "Unknown step"} onClose={actions.clearSelection} />
      {nt?.description && <p className="-mt-2 text-sm text-muted-foreground">{nt.description}</p>}
      {!nt && <p className="rounded-lg border border-destructive/40 bg-destructive/5 p-2.5 text-sm">“{node.type}” isn’t a step type this server knows. Its module may be missing or turned off; publishing fails until it’s back or the step is removed.</p>}
      {nt?.destructive && <p className="rounded-lg border border-warning/40 bg-warning/10 p-2.5 text-xs">This step changes or removes things. It only acts as configured below; test runs only describe what it would do.</p>}

      {(general.length > 0 || generalWarnings.length > 0) && (
        <ul className="grid gap-1 text-sm" aria-label="Problems with this step">
          {general.map((p, i) => (
            <li key={`e${i}`} className="text-destructive">
              {p.message}
            </li>
          ))}
          {generalWarnings.map((p, i) => (
            <li key={`w${i}`} className="text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">
              {p.message}
            </li>
          ))}
        </ul>
      )}

      <fieldset disabled={readOnly} className="grid min-w-0 gap-4">
        <FormField label="Name on the canvas" optional hint={nt ? `Empty shows “${nt.label}”.` : undefined}>
          {(control) => <Input {...control} value={node.label ?? ""} placeholder={nt?.label} onChange={(e) => actions.updateNode(node.id, { label: e.target.value || null }, `label:${node.id}`)} />}
        </FormField>
        <SwitchRow
          className="py-0"
          title="Turned on"
          description="A step that’s off is skipped, and so is everything only it leads to."
          control={(c) => <Switch {...c} checked={!node.disabled} onCheckedChange={(on) => actions.updateNode(node.id, { disabled: !on })} />}
        />

        {nt?.fields
          .filter((f) => isFieldVisible(f, node.config, nt.fields))
          .map((field) => {
            // The server reports empty required fields (after the autosave); the asterisk marks them meanwhile.
            const fieldError = nodeProblems?.errors.find((p) => p.field === field.key)?.message ?? null;
            const fieldWarning = nodeProblems?.warnings.find((p) => p.field === field.key)?.message;
            return (
              <FormField
                key={field.key}
                label={
                  <>
                    {field.label}
                    {field.required && <span aria-hidden className="text-destructive"> *</span>}
                    {field.required && <span className="sr-only"> (required)</span>}
                  </>
                }
                error={fieldError}
                hint={
                  <>
                    {field.help}
                    {fieldWarning && <span className="block text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">{fieldWarning}</span>}
                    {field.min !== null && field.max !== null && field.type === "number" && <span className="block">From {field.min} to {field.max}.</span>}
                  </>
                }
              >
                {(control) => (
                  <FieldInput field={field} value={fieldValue(field, node.config)} onChange={(v) => actions.setConfig(node.id, field.key, v)} env={env} control={control} />
                )}
              </FormField>
            );
          })}

        {isAction && (
          <div className="grid gap-2 rounded-xl border p-3">
            <SwitchRow
              className="py-0"
              title="Retry when it fails"
              description={retry ? "Waits longer before each attempt (doubling, at most an hour)." : "Uses the workflow’s retry setting."}
              control={(c) => <Switch {...c} checked={retry !== null} onCheckedChange={(on) => actions.setConfig(node.id, RETRY_KEY, on ? { attempts: 2, backoff_s: 30 } : undefined)} />}
            />
            {retry && (
              <div className="grid grid-cols-2 gap-2">
                <FormField label="Attempts" hint="0 to 5">
                  {(control) => (
                    <Input
                      {...control}
                      type="number"
                      min={0}
                      max={5}
                      value={retry.attempts}
                      onChange={(e) => actions.setConfig(node.id, RETRY_KEY, { ...retry, attempts: Math.min(5, Math.max(0, Number(e.target.value) || 0)) })}
                    />
                  )}
                </FormField>
                <FormField label="First wait (seconds)">
                  {(control) => (
                    <Input
                      {...control}
                      type="number"
                      min={1}
                      value={retry.backoff_s}
                      onChange={(e) => actions.setConfig(node.id, RETRY_KEY, { ...retry, backoff_s: Math.max(1, Number(e.target.value) || 1) })}
                    />
                  )}
                </FormField>
              </div>
            )}
          </div>
        )}
      </fieldset>

      {node.type === "trigger.webhook" && <WebhookAddress node={node} workflow={workflow} actions={actions} />}
      {node.type === "trigger.schedule" && <ScheduleTimes node={node} workflow={workflow} />}

      {!readOnly && <Connections node={node} graph={graph} index={index} actions={actions} />}

      {(result || testStep) && (
        <div className="grid gap-1.5 rounded-xl border p-3 text-sm">
          {testStep && (
            <p className="flex flex-wrap items-center gap-1.5">
              <span className="text-muted-foreground">Test run:</span>
              <ToneBadge tone={stepTone(testStep.step.state)}>{STEP_STATE_LABELS[testStep.step.state]}</ToneBadge>
              {testStep.step.error && <span className="text-destructive">{testStep.step.error.message}</span>}
            </p>
          )}
          {result && (
            <p className="flex flex-wrap items-center gap-1.5">
              <span className="text-muted-foreground">Last run:</span>
              <ToneBadge tone={stepTone(result.state)}>{STEP_STATE_LABELS[result.state]}</ToneBadge>
              <span className="text-muted-foreground">{formatDateTime(result.at)}</span>
              {result.summary && <span className="basis-full">{result.summary}</span>}
            </p>
          )}
        </div>
      )}

      <div className="text-xs text-muted-foreground">
        <p>
          Step id: <code className="font-mono">{node.id}</code> (use <code className="font-mono">{`{{ nodes.${node.id} }}`}</code> in later steps)
        </p>
        {nt?.permission && <p>Needs the permission “{nt.permission}”.</p>}
        {nt?.module && (
          <p>
            From the module {nt.module.name} {nt.module.version}.
          </p>
        )}
      </div>

      {!readOnly && (
        <div className="flex flex-wrap gap-2 border-t pt-3">
          <Button type="button" size="sm" variant="outline" onClick={actions.duplicateSelection}>
            <Copy aria-hidden /> Duplicate
          </Button>
          <Button type="button" size="sm" variant="destructive" onClick={actions.deleteSelection}>
            <Trash2 aria-hidden /> Delete
          </Button>
        </div>
      )}
    </div>
  );
}

/** The panel's keyboard (and touch) way to wire steps: each output, its connections, and "Connect to…". */
function Connections({ node, graph, index, actions }: { node: FlowNode; graph: FlowGraph; index: CatalogIndex; actions: ConfigActions }) {
  const outputs = outputPorts(node, index.get(node.type), graph);
  const headingId = useId();
  if (outputs.length === 0) return null;
  const titleOf = (id: string) => {
    const n = graph.nodes.find((x) => x.id === id);
    return n ? nodeTitle(n, index.get(n.type)) : id;
  };
  return (
    <section aria-labelledby={headingId} className="grid gap-2">
      <h4 id={headingId} className="text-sm font-medium">
        Next steps
      </h4>
      {outputs.map((port) => {
        const edges = graph.edges.filter((e) => e.source === node.id && e.source_port === port.id);
        const targets = connectableTargets(graph, index, node.id, port.id);
        return (
          <div key={port.id} className="grid gap-1.5 rounded-lg border p-2">
            {outputs.length > 1 && <p className="text-xs font-medium text-muted-foreground">{port.label}</p>}
            {edges.length > 0 && (
              <ul className="grid gap-1">
                {edges.map((e) => (
                  <li key={e.id} className="flex items-center gap-2 text-sm">
                    <span className="min-w-0 flex-1 truncate">→ {titleOf(e.target)}</span>
                    <Button type="button" size="icon-xs" variant="ghost" onClick={() => actions.disconnect(e.id)} aria-label={`Disconnect ${titleOf(e.target)} from ${port.label}`}>
                      <X aria-hidden />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            {targets.length > 0 ? (
              <SelectField
                aria-label={`Connect “${port.label}” to…`}
                value=""
                placeholder="Connect to…"
                onValueChange={(v) => {
                  const t = targets.find((x) => `${x.node.id}:${x.port}` === v);
                  if (t) actions.connect(node.id, port.id, t.node.id, t.port);
                }}
                options={targets.map((t) => ({ value: `${t.node.id}:${t.port}`, label: nodeTitle(t.node, index.get(t.node.type)) }))}
              />
            ) : (
              edges.length === 0 && <p className="text-xs text-muted-foreground">No step can be connected here yet.</p>
            )}
          </div>
        );
      })}
    </section>
  );
}

function GroupConfig({ group, graph, readOnly, actions }: ConfigPanelProps & { group: FlowGroup }) {
  const members = graph.nodes.filter((n) => n.group === group.id).length;
  return (
    <div className="grid gap-4">
      <PanelHeader title={group.label} kind="Group" onClose={actions.clearSelection} />
      <fieldset disabled={readOnly} className="grid gap-4">
        <FormField label="Name">{(control) => <Input {...control} value={group.label} onChange={(e) => actions.updateGroup(group.id, { label: e.target.value }, `group:${group.id}`)} />}</FormField>
        <SwitchRow
          className="py-0"
          title="Collapsed"
          description={`Shows the group as one box. It holds ${members} step${members === 1 ? "" : "s"}.`}
          control={(c) => <Switch {...c} checked={group.collapsed} onCheckedChange={(collapsed) => actions.updateGroup(group.id, { collapsed })} />}
        />
      </fieldset>
      {!readOnly && (
        <div className="flex flex-wrap gap-2 border-t pt-3">
          <Button type="button" size="sm" variant="outline" onClick={() => actions.ungroup(group.id)}>
            <Ungroup aria-hidden /> Ungroup
          </Button>
          <Button type="button" size="sm" variant="outline" onClick={actions.duplicateSelection}>
            <Copy aria-hidden /> Duplicate
          </Button>
          <Button type="button" size="sm" variant="destructive" onClick={actions.deleteSelection}>
            <Trash2 aria-hidden /> Delete with its steps
          </Button>
        </div>
      )}
    </div>
  );
}

function NoteConfig({ note, readOnly, actions }: ConfigPanelProps & { note: FlowNote }) {
  return (
    <div className="grid gap-4">
      <PanelHeader title="Note" kind="Annotation" onClose={actions.clearSelection} />
      <FormField label="Text" hint="Notes are only for people reading the workflow; they don’t run.">
        {(control) => <Textarea {...control} rows={6} value={note.text} disabled={readOnly} onChange={(e) => actions.updateNote(note.id, { text: e.target.value }, `note:${note.id}`)} />}
      </FormField>
      {!readOnly && (
        <div className="flex flex-wrap gap-2 border-t pt-3">
          <Button type="button" size="sm" variant="destructive" onClick={actions.deleteSelection}>
            <Trash2 aria-hidden /> Delete note
          </Button>
        </div>
      )}
    </div>
  );
}

function MultiConfig({ count, selection, readOnly, actions }: ConfigPanelProps & { count: number }) {
  return (
    <div className="grid gap-4">
      <PanelHeader title={`${count} items selected`} kind="Selection" onClose={actions.clearSelection} />
      {!readOnly && (
        <div className="flex flex-wrap gap-2">
          {selection.nodes.length > 0 && (
            <Button type="button" size="sm" variant="outline" onClick={actions.groupSelection}>
              <Group aria-hidden /> Group
            </Button>
          )}
          <Button type="button" size="sm" variant="outline" onClick={actions.duplicateSelection}>
            <Copy aria-hidden /> Duplicate
          </Button>
          <Button type="button" size="sm" variant="destructive" onClick={actions.deleteSelection}>
            <Trash2 aria-hidden /> Delete
          </Button>
        </div>
      )}
      <p className="text-sm text-muted-foreground">Select one step to configure it.</p>
    </div>
  );
}

function WorkflowInfo({ workflow, graph, readOnly, actions }: ConfigPanelProps) {
  const [description, setDescription] = useState(workflow.description ?? "");
  const [last, setLast] = useState(workflow.description ?? "");
  if ((workflow.description ?? "") !== last) {
    setLast(workflow.description ?? "");
    setDescription(workflow.description ?? "");
  }
  return (
    <div className="grid gap-4">
      <div className="grid gap-0.5">
        <p className="text-[0.7rem] font-medium uppercase tracking-wide text-muted-foreground">Workflow</p>
        <h3 className="text-base font-semibold">{workflow.name}</h3>
      </div>
      <p className="text-sm text-muted-foreground">
        {graph.nodes.length === 0 ? "Add a trigger from the steps list to start." : "Select a step on the canvas to configure it."}
      </p>
      <FormField label="Description" optional>
        {(control) => (
          <Textarea
            {...control}
            rows={3}
            value={description}
            disabled={readOnly}
            onChange={(e) => setDescription(e.target.value)}
            onBlur={() => {
              if (description !== (workflow.description ?? "")) actions.saveDescription(description);
            }}
          />
        )}
      </FormField>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Owner</dt>
        <dd>{workflow.owner?.name ?? "The system"}</dd>
        <dt className="text-muted-foreground">Published</dt>
        <dd>{workflow.version === null ? "Not yet" : `Version ${workflow.version}`}</dd>
        <dt className="text-muted-foreground">Steps</dt>
        <dd>{graph.nodes.length}</dd>
      </dl>
    </div>
  );
}
