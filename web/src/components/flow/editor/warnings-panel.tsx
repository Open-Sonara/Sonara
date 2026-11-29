"use client";

import Link from "next/link";
import { AlertTriangle, CircleAlert, CircleCheck, OctagonX, Repeat } from "lucide-react";
import { Button } from "@/components/ui/button";
import { type CatalogIndex, nodeTitle } from "@/lib/flow/editor/graph";
import type { FlowGraph, FlowProblem, FlowValidation, FlowWarning, FlowWorkflow } from "@/lib/flow/types";

const RECURSION_KINDS = new Set(["recursion", "cycle", "cycle_inactive", "loop", "loop_prevented", "depth_exceeded", "chain"]);

export function isRecursionWarning(w: FlowWarning): boolean {
  return RECURSION_KINDS.has(w.kind) || /recurs|loop|cycle|trigger each other/i.test(w.message);
}

/** Workflow-level warnings from the workflow and from `GET …/warnings`, without repeats. */
export function mergeWarnings(a: FlowWarning[], b: FlowWarning[]): FlowWarning[] {
  const seen = new Set<string>();
  const out: FlowWarning[] = [];
  for (const w of [...a, ...b]) {
    const key = `${w.kind}|${w.message}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(w);
  }
  return out;
}

/**
 * The "Problems" tab: what stops publishing (errors), what might not work as expected (warnings), and warnings about
 * the workflow as a whole, such as workflows that could keep triggering each other.
 */
export function WarningsPanel({
  workflow,
  validation,
  warnings,
  graph,
  index,
  onShowNode,
}: {
  workflow: FlowWorkflow;
  validation: FlowValidation | null;
  warnings: FlowWarning[];
  graph: FlowGraph;
  index: CatalogIndex;
  onShowNode: (nodeId: string) => void;
}) {
  const errors = validation?.errors ?? [];
  const nodeWarnings = validation?.warnings ?? [];
  const nothing = !workflow.suspended && errors.length === 0 && nodeWarnings.length === 0 && warnings.length === 0;
  const where = (p: FlowProblem) => {
    if (!p.node_id) return null;
    const n = graph.nodes.find((x) => x.id === p.node_id);
    return n ? nodeTitle(n, index.get(n.type)) : p.node_id;
  };
  const row = (p: FlowProblem, tone: "error" | "warning", key: number) => (
    <li key={key} className="flex items-start gap-2 rounded-lg border p-2 text-sm">
      {tone === "error" ? <CircleAlert className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />}
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p>{p.message}</p>
        {(p.node_id || p.field) && (
          <p className="text-xs text-muted-foreground">
            {where(p)}
            {p.field ? ` · ${p.field}` : ""}
            {typeof p.position === "number" ? ` · character ${p.position + 1}` : ""}
          </p>
        )}
      </div>
      {p.node_id && graph.nodes.some((n) => n.id === p.node_id) && (
        <Button type="button" size="xs" variant="ghost" onClick={() => onShowNode(p.node_id as string)}>
          Show
        </Button>
      )}
    </li>
  );
  return (
    <div className="grid gap-4">
      {workflow.suspended && (
        <div className="flex items-start gap-2 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm" role="alert">
          <OctagonX className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
          <div>
            <p className="font-medium">This workflow is suspended</p>
            <p className="text-muted-foreground">{workflow.suspended_reason ?? "It won’t run until it’s resumed."}</p>
          </div>
        </div>
      )}
      {nothing && (
        <p className="flex items-center gap-2 rounded-xl border p-3 text-sm text-muted-foreground">
          <CircleCheck className="size-4 text-success" aria-hidden /> No problems found in the draft.
        </p>
      )}
      {errors.length > 0 && (
        <section className="grid gap-1.5" aria-label="Problems to fix before publishing">
          <h4 className="text-sm font-medium">To fix before publishing ({errors.length})</h4>
          <ul className="grid gap-1.5">
            {errors.map((p, i) => row(p, "error", i))}
          </ul>
        </section>
      )}
      {nodeWarnings.length > 0 && (
        <section className="grid gap-1.5" aria-label="Warnings">
          <h4 className="text-sm font-medium">Warnings ({nodeWarnings.length})</h4>
          <ul className="grid gap-1.5">
            {nodeWarnings.map((p, i) => row(p, "warning", i))}
          </ul>
        </section>
      )}
      {warnings.length > 0 && (
        <section className="grid gap-1.5" aria-label="Warnings about this workflow">
          <h4 className="text-sm font-medium">About this workflow</h4>
          <ul className="grid gap-1.5">
            {warnings.map((w, i) => {
              const recursion = isRecursionWarning(w);
              return (
                <li key={i} className="grid gap-1 rounded-lg border border-warning/40 bg-warning/5 p-2.5 text-sm">
                  <p className="flex items-start gap-2">
                    {recursion ? <Repeat className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />}
                    <span>{w.message}</span>
                  </p>
                  {recursion && (
                    <p className="text-xs text-muted-foreground">
                      These workflows’ actions cause events that start each other. Events caused by a workflow only start other workflows when “chain events” is on for them; even then
                      Sonara stops a chain when it gets too deep or comes back to a workflow already in it, and records that as a skipped run.
                    </p>
                  )}
                  {w.workflows.length > 0 && (
                    <p className="flex flex-wrap gap-x-2 text-xs">
                      {w.workflows.map((wf, j) =>
                        wf.name ? (
                          <Link key={`${wf.id}:${j}`} href={`/flow/${wf.id}`} className="text-brand-text underline-offset-2 hover:underline">
                            {wf.name}
                          </Link>
                        ) : (
                          <span key={`${wf.id}:${j}`} className="text-muted-foreground">
                            Another person’s workflow
                          </span>
                        ),
                      )}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
