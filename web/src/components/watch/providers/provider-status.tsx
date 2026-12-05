"use client";

/**
 * Sonara Watch (Phase 37), WE: `/watch/providers` (§53.6, 53.31): each catalog provider's capabilities, what it can't
 * do and why, its health, today's monitoring requests against its daily cap, errors, throttling, a block after rate
 * limiting and the last success; managers also see the requests of the last days. Sonara checks providers on a
 * schedule within these limits: none of them pushes changes.
 */
import { useQuery } from "@tanstack/react-query";
import { KeyRound, PlugZap } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatDate, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { capabilityLabel, engineApi, engineKeys, HEALTH_LABELS, HEALTH_TONES, type ProviderUsageRow, usageLine, usageShare } from "@/lib/watch/engine";
import type { ProviderStatus } from "@/lib/watch/types";

function ProviderCard({ p }: { p: ProviderStatus }) {
  const share = usageShare(p.requests_today, p.cap_today);
  const notAvailable = p.unavailable.some((u) => u.capability === "*");
  const headingId = `provider-${p.provider}`;
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" aria-labelledby={headingId} data-testid="provider-card" data-provider={p.provider}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={headingId} className="min-w-0 flex-1 font-semibold">
          {p.name}
        </h3>
        {notAvailable ? <ToneBadge tone="neutral">Not available</ToneBadge> : <ToneBadge tone={HEALTH_TONES[p.health]}>{HEALTH_LABELS[p.health]}</ToneBadge>}
        {!notAvailable && !p.configured && <ToneBadge tone="neutral">Not set up or turned off</ToneBadge>}
      </div>
      {!notAvailable && (
        <div className="grid gap-1.5 text-sm">
          <p>
            <span className="text-muted-foreground">Monitoring requests: </span>
            {usageLine(p.requests_today, p.cap_today)}
          </p>
          {share !== null && <Progress value={Math.round(share * 100)} aria-label={`${p.name}: ${usageLine(p.requests_today, p.cap_today)}`} className="h-1.5" />}
          {(p.errors_today > 0 || p.throttled_today > 0) && (
            <p className="text-muted-foreground">
              {p.errors_today} error{p.errors_today === 1 ? "" : "s"} today{p.throttled_today > 0 ? `, ${p.throttled_today} of them rate limiting` : ""}.
            </p>
          )}
          {p.blocked_until && <p data-testid="provider-blocked">The service asked Sonara to slow down: no requests until {formatDateTime(p.blocked_until)}. Waiting work stays due; nothing fails because of it.</p>}
          {p.last_success_at && <p className="text-muted-foreground">Last answered {formatRelativeTime(p.last_success_at)}.</p>}
        </div>
      )}
      {p.capabilities.length > 0 && (
        <div className="grid gap-1.5">
          <h4 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">What Sonara uses it for</h4>
          <ul className="flex flex-wrap gap-1.5">
            {p.capabilities.map((c) => (
              <li key={c} className="rounded-full border px-2 py-0.5 text-xs">
                {capabilityLabel(c)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {p.unavailable.length > 0 && (
        <div className="grid gap-1.5">
          <h4 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">{notAvailable ? "Why not" : "What it can’t do"}</h4>
          <ul className="grid gap-1 text-sm">
            {p.unavailable.map((u) => (
              <li key={u.capability}>
                {u.capability !== "*" && <span className="font-medium">{capabilityLabel(u.capability)}: </span>}
                <span className="text-muted-foreground">{u.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </li>
  );
}

function UsageTable({ rows }: { rows: ProviderUsageRow[] }) {
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">No monitoring requests in this period.</p>;
  return (
    <div className="overflow-x-auto rounded-xl border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Day (UTC)</TableHead>
            <TableHead scope="col">Provider</TableHead>
            <TableHead scope="col" className="text-right">
              Requests
            </TableHead>
            <TableHead scope="col" className="text-right">
              Daily cap
            </TableHead>
            <TableHead scope="col" className="text-right">
              Errors
            </TableHead>
            <TableHead scope="col" className="text-right">
              Rate limited
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={`${r.day}-${r.provider}`}>
              <TableCell>{formatDate(r.day)}</TableCell>
              <TableCell>{r.provider}</TableCell>
              <TableCell className="text-right tabular-nums">{r.requests.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{r.cap === null ? "None" : r.cap.toLocaleString("en-US")}</TableCell>
              <TableCell className="text-right tabular-nums">{r.errors}</TableCell>
              <TableCell className="text-right tabular-nums">{r.throttled}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export function ProviderStatusPage() {
  const user = useCurrentUser();
  const allowed = hasPermission(user, "collections.use");
  const manager = hasPermission(user, "acquisition.manage");
  const providers = useQuery({ queryKey: engineKeys.providers, queryFn: engineApi.providers, enabled: allowed, refetchInterval: 60_000 });
  const usage = useQuery({ queryKey: engineKeys.usage(7), queryFn: () => engineApi.usage(7), enabled: allowed && manager });
  if (!allowed) {
    return <EmptyState icon={KeyRound} title="Provider status needs the Collections permission" description="Ask an administrator for “Use collections” (collections.use) to see how Sonara checks catalogs for releases." className="mt-2" />;
  }
  return (
    <div className="grid gap-6" data-testid="watch-providers">
      <section aria-labelledby="providers-title" className="grid gap-3">
        <div className="grid gap-1">
          <h2 id="providers-title" className="text-lg font-semibold tracking-tight">
            Provider status
          </h2>
          <p className="text-sm text-muted-foreground">
            Sonara asks catalog services about the artists and releases people monitor, on a schedule and within each service’s daily cap. When a cap is spent or a service asks it to slow down, the work waits for the next day or the end of the pause; nothing fails because of it and nothing is deleted.
          </p>
        </div>
        {providers.isPending ? (
          <LoadingRegion label="Loading providers">
            <ListSkeleton rows={4} />
          </LoadingRegion>
        ) : providers.isError ? (
          <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />
        ) : providers.data.items.length === 0 ? (
          <EmptyState icon={PlugZap} title="No catalog providers" />
        ) : (
          <ul className="grid gap-3 lg:grid-cols-2">
            {providers.data.items.map((p) => (
              <ProviderCard key={p.provider} p={p} />
            ))}
          </ul>
        )}
      </section>
      {manager && (
        <section aria-labelledby="usage-title" className="grid gap-3" data-testid="provider-usage">
          <div className="grid gap-1">
            <h2 id="usage-title" className="text-lg font-semibold tracking-tight">
              Requests in the last 7 days
            </h2>
            <p className="text-sm text-muted-foreground">Monitoring requests of the whole server per provider and day. Change the daily caps in Watch settings.</p>
          </div>
          {usage.isPending ? (
            <LoadingRegion label="Loading usage">
              <ListSkeleton rows={2} />
            </LoadingRegion>
          ) : usage.isError ? (
            <ErrorState error={usage.error} onRetry={() => void usage.refetch()} />
          ) : (
            <UsageTable rows={usage.data.items} />
          )}
        </section>
      )}
    </div>
  );
}
