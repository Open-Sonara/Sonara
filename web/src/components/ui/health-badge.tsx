import type { ServiceStatus } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const STATUS_STYLES: Record<string, { dot: string; label: string }> = {
  ok: { dot: "bg-success", label: "Healthy" },
  degraded: { dot: "bg-warning", label: "Degraded" },
  down: { dot: "bg-destructive", label: "Down" },
};

export function StatusDot({ tone, className }: { tone: "ok" | "warn" | "bad" | "muted"; className?: string }) {
  const color = { ok: "bg-success", warn: "bg-warning", bad: "bg-destructive", muted: "bg-muted-foreground/50" }[tone];
  return <span aria-hidden className={cn("inline-block size-2 shrink-0 rounded-full", color, className)} />;
}

export function HealthBadge({ status, className }: { status: ServiceStatus | string; className?: string }) {
  const style = STATUS_STYLES[status] ?? { dot: "bg-muted-foreground/50", label: status };
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-xs font-medium", className)}>
      <span aria-hidden className={cn("size-2 rounded-full", style.dot)} />
      {style.label}
    </span>
  );
}
