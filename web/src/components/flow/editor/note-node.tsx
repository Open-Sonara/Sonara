"use client";

import { NodeResizer, type NodeProps } from "@xyflow/react";
import { memo, useState } from "react";
import type { NoteRFNode } from "@/lib/flow/editor/mapping";
import { cn } from "@/lib/utils";
import { useCanvasContext } from "./editor-context";

/** A sticky note: free text on the canvas, resizable. Double-click to edit (or edit it in the side panel). */
function NoteNodeView({ data: note, selected }: NodeProps<NoteRFNode>) {
  const ctx = useCanvasContext();
  const [editing, setEditing] = useState(false);
  return (
    <div
      className={cn(
        "h-full w-full overflow-hidden rounded-lg border border-warning/50 bg-[color-mix(in_oklab,var(--warning)_14%,var(--card))] text-sm text-card-foreground shadow-sm",
        selected && "ring-2 ring-ring",
      )}
      onDoubleClick={() => !ctx.readOnly && setEditing(true)}
    >
      {!ctx.readOnly && <NodeResizer isVisible={selected} minWidth={120} minHeight={60} color="var(--ring)" />}
      {editing ? (
        <textarea
          className="nodrag nopan nowheel h-full w-full resize-none bg-transparent p-2.5 outline-none"
          defaultValue={note.text}
          aria-label="Note text"
          autoFocus
          onChange={(e) => ctx.actions.editNote(note.id, e.currentTarget.value)}
          onBlur={() => setEditing(false)}
          onKeyDown={(e) => {
            if (e.key === "Escape") e.currentTarget.blur();
          }}
        />
      ) : (
        <p className={cn("h-full w-full overflow-hidden whitespace-pre-wrap p-2.5", !note.text && "text-muted-foreground")}>{note.text || (ctx.readOnly ? "" : "Double-click to write a note")}</p>
      )}
    </div>
  );
}

export const NoteNodeComponent = memo(NoteNodeView);
