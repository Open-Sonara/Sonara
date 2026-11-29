/**
 * How each kind of node looks on the canvas and in the palette. Colours come from theme tokens (brand, chart-*,
 * warning), so themes and the light/dark switch restyle them; the icon and a short kind label carry the meaning too.
 */
import type { LucideIcon } from "lucide-react";
import { Bolt, GitBranch, Hourglass, Puzzle, UserCheck, Variable, Workflow, Zap } from "lucide-react";
import type { FlowNodeCategory, FlowNodeType, FlowStepState } from "@/lib/flow/types";

export type CategoryKey = "trigger" | "logic" | "action" | "data" | "wait" | "approval" | "subflow" | "module";

export interface CategoryStyle {
  key: CategoryKey;
  /** Kind label shown on nodes and as palette headings. */
  label: string;
  icon: LucideIcon;
  /** Accent strip and border of a node. */
  accent: string;
  /** The icon chip. */
  chip: string;
  /** MiniMap colour (a CSS colour expression). */
  minimap: string;
}

const STYLES: Record<CategoryKey, CategoryStyle> = {
  trigger: { key: "trigger", label: "Trigger", icon: Zap, accent: "border-brand/70 before:bg-brand", chip: "bg-brand/15 text-brand-text", minimap: "var(--brand)" },
  logic: { key: "logic", label: "Condition", icon: GitBranch, accent: "border-chart-3/60 before:bg-chart-3", chip: "bg-chart-3/15 text-chart-3", minimap: "var(--chart-3)" },
  action: { key: "action", label: "Action", icon: Bolt, accent: "border-chart-2/60 before:bg-chart-2", chip: "bg-chart-2/15 text-chart-2", minimap: "var(--chart-2)" },
  data: { key: "data", label: "Data", icon: Variable, accent: "border-chart-4/60 before:bg-chart-4", chip: "bg-chart-4/15 text-chart-4", minimap: "var(--chart-4)" },
  wait: { key: "wait", label: "Delay", icon: Hourglass, accent: "border-warning/60 before:bg-warning", chip: "bg-warning/15 text-warning", minimap: "var(--warning)" },
  approval: { key: "approval", label: "Approval", icon: UserCheck, accent: "border-warning/60 before:bg-warning", chip: "bg-warning/15 text-warning", minimap: "var(--warning)" },
  subflow: { key: "subflow", label: "Sub-workflow", icon: Workflow, accent: "border-chart-5/60 before:bg-chart-5", chip: "bg-chart-5/15 text-chart-5", minimap: "var(--chart-5)" },
  module: {
    key: "module",
    label: "Module",
    icon: Puzzle,
    accent: "border-dashed border-foreground/40 before:bg-foreground/50",
    chip: "bg-muted text-foreground",
    minimap: "var(--muted-foreground)",
  },
};

const BY_CATEGORY: Record<FlowNodeCategory, CategoryKey> = {
  trigger: "trigger",
  condition: "logic",
  logic: "logic",
  action: "action",
  transform: "data",
  variable: "data",
  delay: "wait",
  approval: "approval",
  subflow: "subflow",
};

export function categoryKey(type: string, nt: FlowNodeType | undefined): CategoryKey {
  if (nt?.module || type.startsWith("module.")) return nt?.category === "trigger" ? "trigger" : "module";
  if (!nt) return type.startsWith("trigger.") ? "trigger" : "action";
  return BY_CATEGORY[nt.category] ?? "action";
}

/** Logic nodes that choose a path by a condition; the other logic nodes (For Each, Merge, Stop…) are "Logic". */
const CONDITION_TYPES = new Set(["logic.if", "logic.switch", "logic.filter"]);

export function categoryStyle(type: string, nt: FlowNodeType | undefined): CategoryStyle {
  const style = STYLES[categoryKey(type, nt)];
  return style.key === "logic" && !CONDITION_TYPES.has(type) && nt?.category !== "condition" ? { ...style, label: "Logic" } : style;
}

/** Palette section order and headings. */
export const PALETTE_SECTIONS: { key: CategoryKey; label: string }[] = [
  { key: "trigger", label: "Triggers" },
  { key: "logic", label: "Conditions and logic" },
  { key: "action", label: "Actions" },
  { key: "data", label: "Data and variables" },
  { key: "wait", label: "Delays" },
  { key: "approval", label: "Approvals" },
  { key: "subflow", label: "Sub-workflows" },
  { key: "module", label: "From modules" },
];

export const STEP_STATE_LABELS: Record<FlowStepState, string> = {
  pending: "Pending",
  running: "Running",
  waiting: "Waiting",
  completed: "Completed",
  failed: "Failed",
  skipped: "Skipped",
  cancelled: "Cancelled",
};

export function stepTone(state: FlowStepState): "good" | "warning" | "bad" | "neutral" {
  if (state === "completed") return "good";
  if (state === "failed") return "bad";
  if (state === "waiting" || state === "running" || state === "pending") return "warning";
  return "neutral";
}
