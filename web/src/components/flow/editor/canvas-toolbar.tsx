"use client";

import {
  ClipboardPaste,
  Copy,
  CopyPlus,
  Ellipsis,
  Group,
  LayoutGrid,
  Magnet,
  Maximize,
  Network,
  Plus,
  Redo2,
  Scissors,
  SquareDashedMousePointer,
  StickyNote,
  Trash2,
  Undo2,
  Ungroup,
} from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuShortcut, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { formatKeys } from "@/lib/flow/editor/shortcuts";
import { cn } from "@/lib/utils";
import { useIsMac } from "./shortcuts-dialog";

function ToolButton({ label, onClick, disabled, pressed, children, className }: { label: string; onClick: () => void; disabled?: boolean; pressed?: boolean; children: ReactNode; className?: string }) {
  return (
    <Button
      type="button"
      size="icon-sm"
      variant="ghost"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      aria-pressed={pressed}
      title={label}
      className={cn(pressed && "bg-muted text-foreground", className)}
    >
      {children}
    </Button>
  );
}

const Sep = () => <span className="mx-0.5 h-5 w-px shrink-0 bg-border" aria-hidden />;

/** The tools floating over the canvas. On narrow screens the less common ones move into a menu. */
export function CanvasToolbar(props: {
  readOnly: boolean;
  paletteOpen: boolean;
  onTogglePalette: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  hasSelection: boolean;
  hasNodeSelection: boolean;
  hasGroupSelection: boolean;
  onGroup: () => void;
  onUngroup: () => void;
  onNote: () => void;
  onArrange: () => void;
  onCopy: () => void;
  onCut: () => void;
  onPaste: () => void;
  onDuplicate: () => void;
  onDelete: () => void;
  onSelectAll: () => void;
  snap: boolean;
  onToggleSnap: () => void;
  boxSelect: boolean;
  onToggleBoxSelect: () => void;
  onFitView: () => void;
}) {
  const { readOnly } = props;
  const mac = useIsMac();
  const keys = (k: string) => formatKeys(k, mac);
  return (
    <div role="toolbar" aria-label="Canvas tools" className="flex flex-wrap items-center gap-0.5 rounded-xl border bg-card/95 p-1 shadow-sm backdrop-blur">
      {!readOnly && (
        <>
          <Button type="button" size="sm" variant={props.paletteOpen ? "secondary" : "default"} onClick={props.onTogglePalette} aria-pressed={props.paletteOpen} title="The list of steps to add">
            <Plus aria-hidden /> <span className="sr-only sm:not-sr-only">Add step</span>
          </Button>
          <Sep />
          <ToolButton label="Undo" onClick={props.onUndo} disabled={!props.canUndo}>
            <Undo2 aria-hidden />
          </ToolButton>
          <ToolButton label="Redo" onClick={props.onRedo} disabled={!props.canRedo}>
            <Redo2 aria-hidden />
          </ToolButton>
          <Sep />
          <span className="hidden items-center gap-0.5 md:flex">
            <ToolButton label="Group the selected steps" onClick={props.onGroup} disabled={!props.hasNodeSelection}>
              <Group aria-hidden />
            </ToolButton>
            <ToolButton label="Ungroup" onClick={props.onUngroup} disabled={!props.hasGroupSelection}>
              <Ungroup aria-hidden />
            </ToolButton>
            <ToolButton label="Add a note" onClick={props.onNote}>
              <StickyNote aria-hidden />
            </ToolButton>
            <ToolButton label="Arrange automatically" onClick={props.onArrange}>
              <Network aria-hidden />
            </ToolButton>
            <Sep />
          </span>
        </>
      )}
      <ToolButton label="Snap to grid" onClick={props.onToggleSnap} pressed={props.snap} className="hidden md:inline-flex">
        <Magnet aria-hidden />
      </ToolButton>
      <ToolButton label="Drag to select (box selection)" onClick={props.onToggleBoxSelect} pressed={props.boxSelect} className="hidden md:inline-flex">
        <SquareDashedMousePointer aria-hidden />
      </ToolButton>
      <ToolButton label="Fit the workflow in view" onClick={props.onFitView}>
        <Maximize aria-hidden />
      </ToolButton>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" size="icon-sm" variant="ghost" aria-label="More canvas tools" title="More canvas tools">
            <Ellipsis aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-56">
          <DropdownMenuItem onSelect={props.onCopy} disabled={!props.hasSelection}>
            <Copy aria-hidden /> Copy <DropdownMenuShortcut>{keys("Mod+C")}</DropdownMenuShortcut>
          </DropdownMenuItem>
          {!readOnly && (
            <>
              <DropdownMenuItem onSelect={props.onCut} disabled={!props.hasSelection}>
                <Scissors aria-hidden /> Cut <DropdownMenuShortcut>{keys("Mod+X")}</DropdownMenuShortcut>
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={props.onPaste}>
                <ClipboardPaste aria-hidden /> Paste <DropdownMenuShortcut>{keys("Mod+V")}</DropdownMenuShortcut>
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={props.onDuplicate} disabled={!props.hasSelection}>
                <CopyPlus aria-hidden /> Duplicate <DropdownMenuShortcut>{keys("Mod+D")}</DropdownMenuShortcut>
              </DropdownMenuItem>
              <DropdownMenuItem variant="destructive" onSelect={props.onDelete} disabled={!props.hasSelection}>
                <Trash2 aria-hidden /> Delete <DropdownMenuShortcut>Del</DropdownMenuShortcut>
              </DropdownMenuItem>
            </>
          )}
          <DropdownMenuItem onSelect={props.onSelectAll}>
            <LayoutGrid aria-hidden /> Select everything <DropdownMenuShortcut>{keys("Mod+A")}</DropdownMenuShortcut>
          </DropdownMenuItem>
          {!readOnly && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={props.onGroup} disabled={!props.hasNodeSelection} className="md:hidden">
                <Group aria-hidden /> Group
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={props.onUngroup} disabled={!props.hasGroupSelection} className="md:hidden">
                <Ungroup aria-hidden /> Ungroup
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={props.onNote} className="md:hidden">
                <StickyNote aria-hidden /> Add a note
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={props.onArrange} className="md:hidden">
                <Network aria-hidden /> Arrange automatically
              </DropdownMenuItem>
            </>
          )}
          <DropdownMenuItem onSelect={props.onToggleSnap} className="md:hidden">
            <Magnet aria-hidden /> Snap to grid: {props.snap ? "on" : "off"}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
