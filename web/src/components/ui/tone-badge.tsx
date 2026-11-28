import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export type Tone = "good" | "warning" | "bad" | "neutral";

const TONES: Record<Tone, string> = {
  // Darker text in the light theme so the tinted chips keep 4.5:1 contrast.
  good: "border-success/40 bg-success/10 text-[color-mix(in_oklab,var(--success)_70%,black)] dark:text-success",
  warning: "border-warning/40 bg-warning/10 text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning",
  bad: "border-destructive/40 bg-destructive/10 text-[color-mix(in_oklab,var(--destructive)_80%,black)] dark:text-destructive",
  neutral: "border-border bg-muted text-muted-foreground",
};

/** A small status chip in one of four tones. */
export function ToneBadge({ tone, children, className }: { tone: Tone; children: ReactNode; className?: string }) {
  return <span className={cn("inline-flex items-center rounded-full border px-2 py-px text-xs font-medium", TONES[tone], className)}>{children}</span>;
}
