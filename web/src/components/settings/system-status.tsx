"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Database, HardDrive, Layers, Timer, Cpu } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { HealthBadge } from "@/components/ui/health-badge";
import { PathText } from "@/components/ui/path-text";
import { systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ServiceHealth, ServicesHealth, StorageUsage } from "@/lib/api/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";

const SERVICE_META: Record<string, { label: string; icon: typeof Database; description: string }> = {
  database: { label: "Database", icon: Database, description: "PostgreSQL" },
  redis: { label: "Redis", icon: Layers, description: "Job broker and cache" },
  worker: { label: "Worker", icon: Cpu, description: "Background jobs" },
  scheduler: { label: "Scheduler", icon: Timer, description: "Scheduled tasks" },
};

const REFRESH_MS = 15_000;

export function useSystemStatus({ refresh = false }: { refresh?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.systemStatus,
    queryFn: systemApi.status,
    refetchInterval: refresh ? REFRESH_MS : false,
    refetchIntervalInBackground: false,
  });
}

function serviceDetail(service: ServiceHealth): string | null {
  const parts: string[] = [];
  if (service.latency_ms != null) parts.push(`${service.latency_ms.toFixed(1)} ms`);
  if (service.last_heartbeat_at !== undefined) {
    parts.push(service.last_heartbeat_at ? `heartbeat ${formatRelativeTime(service.last_heartbeat_at)}` : "no heartbeat");
  }
  if (service.detail) parts.push(service.detail);
  return parts.length ? parts.join(" · ") : null;
}

export function ServiceList({ services, compact = false }: { services: ServicesHealth; compact?: boolean }) {
  const entries = Object.entries(services);
  return (
    <ul className={cn("grid gap-2", !compact && "sm:grid-cols-2")}>
      {entries.map(([key, service]) => {
        const meta = SERVICE_META[key] ?? { label: key, icon: Layers, description: "" };
        const Icon = meta.icon;
        const detail = serviceDetail(service);
        return (
          <li key={key} className={cn("flex items-start gap-3 rounded-lg border bg-background/40", compact ? "px-3 py-2" : "p-3")}>
            <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
            <div className="min-w-0 flex-1">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium">{meta.label}</span>
                <HealthBadge status={service.status} />
              </div>
              {!compact && detail && <p className="mt-0.5 truncate text-xs text-muted-foreground" title={detail}>{detail}</p>}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function StorageList({ storage }: { storage: StorageUsage[] }) {
  if (storage.length === 0) return <p className="text-sm text-muted-foreground">No storage locations reported.</p>;
  return (
    <ul className="grid min-w-0 gap-3">
      {storage.map((item) => {
        const pct = item.total_bytes > 0 ? Math.round((item.used_bytes / item.total_bytes) * 100) : 0;
        return (
          <li key={`${item.label}-${item.path}`} className="grid min-w-0 gap-1.5">
            <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm">
              <span className="flex min-w-0 max-w-full items-center gap-2 font-medium">
                <HardDrive className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span className="min-w-0 truncate" title={item.label}>
                  {item.label}
                </span>
                <PathText path={item.path} className="font-normal" />
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">
                {formatBytes(item.free_bytes)} free of {formatBytes(item.total_bytes)}
              </span>
            </div>
            <Progress value={pct} aria-label={`${item.label} storage ${pct}% used`} className={cn(pct >= 90 && "[&>[data-slot=progress-indicator]]:bg-destructive")} />
          </li>
        );
      })}
    </ul>
  );
}

/** Compact admin card for the home page. */
export function SystemHealthCard() {
  const status = useSystemStatus({ refresh: true });
  return (
    <section aria-labelledby="home-health" className="grid gap-4 rounded-2xl border bg-card p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 id="home-health" className="text-sm font-semibold">
          Server health
        </h2>
        <Link
          href="/settings/system"
          className="inline-flex items-center gap-1 rounded text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
        >
          Details <ArrowRight className="size-3.5" aria-hidden />
        </Link>
      </div>
      {status.isPending ? (
        <div className="grid gap-2" aria-hidden>
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-9" />
          ))}
        </div>
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load server health" onRetry={() => void status.refetch()} />
      ) : (
        <>
          <ServiceList services={status.data.services} compact />
          <p className="text-xs text-muted-foreground">
            Version {status.data.version} · running since {formatDateTime(status.data.started_at)}
          </p>
        </>
      )}
    </section>
  );
}
