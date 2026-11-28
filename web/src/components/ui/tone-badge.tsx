import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export type Tone = "good" | "warning" | "bad" | "neutral";

const TONES: Record<Tone, string> = {
  good: "border-success/40 bg-success/10 text-success",
  warning: "border-warning/40 bg-warning/10 text-warning",
  bad: "border-destructive/40 bg-destructive/10 text-destructive",
  neutral: "border-border bg-muted text-muted-foreground",
};

/** A small status chip in one of four tones. */
export function ToneBadge({ tone, children, className }: { tone: Tone; children: ReactNode; className?: string }) {
  return <span className={cn("inline-flex items-center rounded-full border px-2 py-px text-xs font-medium", TONES[tone], className)}>{children}</span>;
}
