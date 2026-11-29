"use client";

import { Handle, type NodeProps, Position, useUpdateNodeInternals } from "@xyflow/react";
import { AlertTriangle, CircleAlert, Ellipsis, FlaskConical, Puzzle } from "lucide-react";
import { memo, useEffect, useState } from "react";
import { ToneBadge } from "@/components/ui/tone-badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { connectableTargets, inputPorts, nodeTitle, outputPorts } from "@/lib/flow/editor/graph";
import type { FlowRFNode } from "@/lib/flow/editor/mapping";
import { summarizeConfig } from "@/lib/flow/editor/summary";
import type { FlowEdge, FlowGraph, FlowNode } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { STEP_STATE_LABELS, categoryStyle, stepTone } from "./category";
import { useCanvasContext } from "./editor-context";

export const HANDLE_STYLE = { width: 12, height: 12, borderWidth: 2 } as const;

/** A workflow node on the canvas: kind, title, config summary, validation, last result and test-run state. */
function FlowNodeView({ id, data: node, selected }: NodeProps<FlowRFNode>) {
  const ctx = useCanvasContext();
  const nt = ctx.index.get(node.type);
  const style = categoryStyle(node.type, nt);
  const Icon = style.icon;
  const edgesOnly = { edges: ctx.edges } as FlowGraph;
  const inputs = inputPorts(node, nt, edgesOnly);
  const outputs = outputPorts(node, nt, edgesOnly);
  const portsKey = `${inputs.join(",")}|${outputs.map((p) => p.id).join(",")}`;
  const updateInternals = useUpdateNodeInternals();
  useEffect(() => {
    updateInternals(id);
  }, [id, portsKey, updateInternals]);

  const problems = ctx.problems.get(node.id);
  const errors = problems?.errors.length ?? 0;
  const warnings = problems?.warnings.length ?? 0;
  const result = ctx.results[node.id];
  const test = ctx.test?.get(node.id);
  const summary = summarizeConfig(nt, node.config, ctx.fields, ctx.lookup);
  const title = nodeTitle(node, nt);
  const unknown = !nt;

  return (
    <div
      className={cn(
        "relative w-[248px] rounded-xl border bg-card text-card-foreground shadow-sm transition-shadow",
        "before:pointer-events-none before:absolute before:inset-y-2 before:left-0 before:w-1 before:rounded-r",
        style.accent,
        selected && "ring-2 ring-ring ring-offset-1 ring-offset-background",
        node.disabled && "border-dashed opacity-60",
        (errors > 0 || unknown) && "border-destructive ring-destructive/50",
        test && test.step.state === "failed" && "ring-2 ring-destructive",
        test && test.step.state === "completed" && !selected && "ring-2 ring-success/70",
      )}
      data-testid="flow-node"
    >
      {inputs.map((port, i) => (
        <Handle
          key={port}
          type="target"
          position={Position.Left}
          id={port}
          isConnectable={!ctx.readOnly}
          style={{ ...HANDLE_STYLE, top: 26 + i * 20 }}
          // Handles are plain (role-less) elements, so a tooltip rather than an ARIA name; the step's menu and the
          // settings panel connect steps from the keyboard.
          title={`Input${inputs.length > 1 ? ` ${port}` : ""} of ${title}`}
          className="border-foreground/50! bg-card!"
        />
      ))}

      <div className="flex items-start gap-2 px-3 pb-1.5 pt-2.5">
        <span className={cn("mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg", style.chip)} aria-hidden>
          <Icon className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold leading-tight" title={title}>
            {title}
          </p>
          <p className="truncate text-[0.7rem] text-muted-foreground">
            {style.label}
            {node.label?.trim() && nt ? ` · ${nt.label}` : ""}
            {unknown ? ` · ${node.type}` : ""}
          </p>
        </div>
        <NodeMenu node={node} title={title} outputs={outputs.map((p) => ({ id: p.id, label: p.label }))} />
      </div>

      {(summary.length > 0 || unknown || nt?.module) && (
        <div className="grid gap-0.5 px-3 pb-1.5 text-xs text-muted-foreground">
          {unknown && <p className="text-destructive">Unknown step type: its module may be missing or turned off.</p>}
          {nt?.module && (
            <p className="flex items-center gap-1">
              <Puzzle className="size-3" aria-hidden /> {nt.module.name}
            </p>
          )}
          {summary.map((line, i) => (
            <p key={i} className="truncate" title={line}>
              {line}
            </p>
          ))}
        </div>
      )}

      {(errors > 0 || warnings > 0 || result || test || node.disabled) && (
        <div className="flex flex-wrap items-center gap-1 border-t px-3 py-1.5">
          {node.disabled && <ToneBadge tone="neutral">Off</ToneBadge>}
          {errors > 0 && (
            <ToneBadge tone="bad" className="gap-1">
              <CircleAlert className="size-3" aria-hidden />
              <span title={problems?.errors.map((p) => p.message).join("\n")}>
                {errors} problem{errors === 1 ? "" : "s"}
              </span>
            </ToneBadge>
          )}
          {warnings > 0 && (
            <ToneBadge tone="warning" className="gap-1">
              <AlertTriangle className="size-3" aria-hidden />
              <span title={problems?.warnings.map((p) => p.message).join("\n")}>
                {warnings} warning{warnings === 1 ? "" : "s"}
              </span>
            </ToneBadge>
          )}
          {test ? (
            <ToneBadge tone={stepTone(test.step.state)} className="gap-1">
              <FlaskConical className="size-3" aria-hidden />
              <span title={test.step.error?.message ?? undefined}>
                Test: {STEP_STATE_LABELS[test.step.state].toLowerCase()}
                {test.count > 1 ? ` ×${test.count}` : ""}
              </span>
            </ToneBadge>
          ) : (
            result && (
              <span className="flex min-w-0 items-center gap-1" title={`${STEP_STATE_LABELS[result.state]} ${formatDateTime(result.at)}${result.summary ? `: ${result.summary}` : ""}`}>
                <ToneBadge tone={stepTone(result.state)}>{STEP_STATE_LABELS[result.state]}</ToneBadge>
                <span className="truncate text-[0.7rem] text-muted-foreground">{result.summary ?? formatRelativeTime(result.at)}</span>
              </span>
            )
          )}
        </div>
      )}

      {outputs.length > 0 && (
        <div className="grid border-t py-1">
          {outputs.map((port) => (
            <div key={port.id} className="relative flex h-5 items-center justify-end pr-4 text-[0.7rem] text-muted-foreground">
              <span className={cn("truncate", port.id === "error" && "text-destructive")}>{port.label}</span>
              <Handle
                type="source"
                position={Position.Right}
                id={port.id}
                isConnectable={!ctx.readOnly}
                style={HANDLE_STYLE}
                title={`Output “${port.label}” of ${title}`}
                className={cn("bg-card!", port.id === "error" ? "border-destructive!" : "border-foreground/50!")}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export const FlowNodeComponent = memo(FlowNodeView);

/**
 * The keyboard way to wire nodes: each node's menu lists its outputs, each with "Connect to…" (the nodes it may
 * connect to without breaking the rules) and its current connections to remove.
 */
function NodeMenu({ node, title, outputs }: { node: FlowNode; title: string; outputs: { id: string; label: string }[] }) {
  const ctx = useCanvasContext();
  const [open, setOpen] = useState(false);
  const [graph, setGraph] = useState<FlowGraph | null>(null);
  const titleOf = (n: FlowNode) => nodeTitle(n, ctx.index.get(n.type));
  const outgoing = (port: string): FlowEdge[] => (graph ? graph.edges.filter((e) => e.source === node.id && e.source_port === port) : []);
  return (
    <DropdownMenu
      open={open}
      onOpenChange={(next) => {
        if (next) setGraph(ctx.actions.getGraph());
        setOpen(next);
      }}
    >
      <DropdownMenuTrigger
        className="nodrag nopan -mr-1 grid size-7 shrink-0 place-items-center rounded-md text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={`Step menu: ${title}`}
      >
        <Ellipsis className="size-4" aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        <DropdownMenuItem onSelect={() => ctx.actions.configure(node.id)}>Configure</DropdownMenuItem>
        {!ctx.readOnly && graph && outputs.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Connections</DropdownMenuLabel>
            {outputs.map((port) => {
              const targets = connectableTargets(graph, ctx.index, node.id, port.id);
              const current = outgoing(port.id);
              return (
                <DropdownMenuSub key={port.id}>
                  <DropdownMenuSubTrigger>
                    {outputs.length > 1 ? `“${port.label}”` : "Output"}
                    {current.length > 0 && <span className="ml-auto pl-2 text-xs text-muted-foreground">{current.length}</span>}
                  </DropdownMenuSubTrigger>
                  <DropdownMenuSubContent className="max-h-80 w-64 overflow-y-auto">
                    <DropdownMenuLabel>Connect to…</DropdownMenuLabel>
                    {targets.length === 0 ? (
                      <DropdownMenuItem disabled>No step can be connected here</DropdownMenuItem>
                    ) : (
                      targets.map((t) => (
                        <DropdownMenuItem key={`${t.node.id}:${t.port}`} onSelect={() => ctx.actions.connect(node.id, port.id, t.node.id, t.port)}>
                          <span className="truncate">{titleOf(t.node)}</span>
                        </DropdownMenuItem>
                      ))
                    )}
                    {current.length > 0 && (
                      <>
                        <DropdownMenuSeparator />
                        <DropdownMenuLabel>Disconnect</DropdownMenuLabel>
                        {current.map((e) => {
                          const target = graph.nodes.find((n) => n.id === e.target);
                          return (
                            <DropdownMenuItem key={e.id} onSelect={() => ctx.actions.disconnect(e.id)}>
                              <span className="truncate">From {target ? titleOf(target) : e.target}</span>
                            </DropdownMenuItem>
                          );
                        })}
                      </>
                    )}
                  </DropdownMenuSubContent>
                </DropdownMenuSub>
              );
            })}
          </>
        )}
        {!ctx.readOnly && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={() => ctx.actions.deleteNode(node.id)}>
              Delete step
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
