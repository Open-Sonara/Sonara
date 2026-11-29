"use client";

import { Handle, NodeResizer, type NodeProps, Position } from "@xyflow/react";
import { ChevronDown, ChevronRight, Group } from "lucide-react";
import { memo, useState } from "react";
import { GROUP_IN, GROUP_OUT, type GroupRFNode } from "@/lib/flow/editor/mapping";
import { cn } from "@/lib/utils";
import { useCanvasContext } from "./editor-context";
import { HANDLE_STYLE } from "./flow-node";

/**
 * A group frame behind its nodes. Collapsed, it's one box with a count; edges from outside to its hidden nodes end at
 * its handles (they can't start new connections: expand the group to wire its nodes).
 */
function GroupNodeView({ data, selected }: NodeProps<GroupRFNode>) {
  const { group, count } = data;
  const ctx = useCanvasContext();
  const [editing, setEditing] = useState(false);
  const toggle = (
    <button
      type="button"
      className="nodrag nopan grid size-6 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
      onClick={() => ctx.actions.toggleGroup(group.id)}
      aria-label={group.collapsed ? `Expand group ${group.label}` : `Collapse group ${group.label}`}
      aria-expanded={!group.collapsed}
    >
      {group.collapsed ? <ChevronRight className="size-4" aria-hidden /> : <ChevronDown className="size-4" aria-hidden />}
    </button>
  );
  const label = editing ? (
    <input
      className="nodrag nopan h-6 min-w-0 flex-1 rounded border bg-background px-1.5 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring"
      defaultValue={group.label}
      aria-label="Group name"
      autoFocus
      onBlur={(e) => {
        setEditing(false);
        const next = e.currentTarget.value.trim();
        if (next && next !== group.label) ctx.actions.renameGroup(group.id, next);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") {
          e.currentTarget.value = group.label;
          e.currentTarget.blur();
        }
      }}
    />
  ) : (
    <span className="min-w-0 flex-1 truncate text-sm font-medium" onDoubleClick={() => !ctx.readOnly && setEditing(true)} title={ctx.readOnly ? group.label : `${group.label} (double-click to rename)`}>
      {group.label}
    </span>
  );

  if (group.collapsed) {
    return (
      <div className={cn("flex h-full w-full items-center gap-2 rounded-xl border-2 border-dashed border-foreground/30 bg-card px-3 shadow-sm", selected && "ring-2 ring-ring")}>
        <Handle type="target" position={Position.Left} id={GROUP_IN} isConnectable={false} style={HANDLE_STYLE} className="border-foreground/50! bg-card!" />
        {toggle}
        <Group className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="grid min-w-0 flex-1">
          {label}
          <span className="text-xs text-muted-foreground">
            {count} step{count === 1 ? "" : "s"} inside
          </span>
        </div>
        <Handle type="source" position={Position.Right} id={GROUP_OUT} isConnectable={false} style={HANDLE_STYLE} className="border-foreground/50! bg-card!" />
      </div>
    );
  }

  return (
    <div className={cn("h-full w-full rounded-2xl border-2 border-dashed border-foreground/25 bg-muted/35", selected && "border-ring")}>
      {!ctx.readOnly && <NodeResizer isVisible={selected} minWidth={180} minHeight={120} color="var(--ring)" />}
      <div className="flex items-center gap-1.5 px-2 py-1.5">
        {toggle}
        {label}
        <span className="shrink-0 pr-1 text-xs text-muted-foreground">{count}</span>
      </div>
    </div>
  );
}

export const GroupNodeComponent = memo(GroupNodeView);
