"use client";

/**
 * Sonara Vault (Phase 40), W1: storage usage (`/vault/usage`, vault.manage): what each destination stores and how much
 * deduplication saves there, each policy's use against its budgets (80 % is when Vault warns), and month by month what
 * was sent, read and stored. Costs come from the prices set in Storage and are always estimates.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Progress } from "@/components/ui/progress";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount, formatMoney } from "@/lib/vault/format";
import type { Usage } from "@/lib/vault/types";
import { formatBytes, formatDate } from "@/lib/utils/format";
import { Badge, EstimateLabel, Panel, QueryState, Section, VaultPage } from "./shared";

/** Used against a limit: the share (0–1+) and a tone (warning from 80 %, bad when reached). */
export function budgetUse(used: number | null, limit: number | null | undefined): { share: number; tone: "good" | "warning" | "bad" } | null {
  if (used === null || !limit || limit <= 0) return null;
  const share = used / limit;
  return { share, tone: share >= 1 ? "bad" : share >= 0.8 ? "warning" : "good" };
}

/** A budget's use with a bar; `owner` (the destination or policy) makes each bar's name unique. */
function Budget({ owner, name, used, limit, text }: { owner: string; name: string; used: number | null; limit: number | null | undefined; text: string }) {
  const use = budgetUse(used, limit);
  if (!use) return null;
  const percent = Math.round(use.share * 100);
  return (
    <div className="grid gap-1">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span>
          {name}: {text}
        </span>
        <Badge tone={use.tone}>{percent}%</Badge>
      </div>
      <Progress value={Math.min(100, percent)} aria-label={`${owner}, ${name.toLowerCase()}: ${percent}% of the budget used`} className="h-1.5" />
    </div>
  );
}

function Destinations({ usage }: { usage: Usage }) {
  return (
    <ul className="grid gap-2 sm:grid-cols-2">
      {usage.destinations.map((d) => (
        <li key={d.id} className="grid gap-2 rounded-lg border p-3 text-sm">
          <p className="font-medium">{d.name}</p>
          <p className="text-muted-foreground">
            {formatBytes(d.stored_bytes)} stored
            {d.dedup_saved_bytes > 0 ? `, ${formatBytes(d.dedup_saved_bytes)} saved by storing identical files once` : ""}
            {d.priced ? "" : " · no price set in Storage, so no cost estimate"}
          </p>
          <Budget owner={d.name} name="Quota" used={d.stored_bytes} limit={d.quota_bytes} text={`${formatBytes(d.stored_bytes)} of ${formatBytes(d.quota_bytes)}`} />
        </li>
      ))}
    </ul>
  );
}

function Policies({ usage }: { usage: Usage }) {
  if (usage.policies.length === 0) return <p className="text-sm text-muted-foreground">No policies.</p>;
  return (
    <ul className="grid gap-2">
      {usage.policies.map((p) => {
        const limits = p.limits ?? {};
        const hasLimit = Boolean(limits.max_storage_bytes || limits.max_transfer_bytes_month || limits.max_cost_month != null);
        return (
          <li key={p.id} className="grid gap-2 rounded-lg border p-3 text-sm">
            <p className="font-medium">{p.name}</p>
            <p className="text-muted-foreground">
              {formatBytes(p.stored_bytes)} stored · {formatBytes(p.transferred_bytes_month)} sent and read this month
              {p.estimated_cost_month !== null ? ` · about ${formatMoney(p.estimated_cost_month, p.currency)} this month (estimate)` : " · no cost estimate"}
            </p>
            <Budget owner={p.name} name="Storage" used={p.stored_bytes} limit={limits.max_storage_bytes} text={`${formatBytes(p.stored_bytes)} of ${formatBytes(limits.max_storage_bytes)}`} />
            <Budget owner={p.name} name="Transfer this month" used={p.transferred_bytes_month} limit={limits.max_transfer_bytes_month} text={`${formatBytes(p.transferred_bytes_month)} of ${formatBytes(limits.max_transfer_bytes_month)}`} />
            <Budget
              owner={p.name}
              name="Estimated cost this month"
              used={p.estimated_cost_month}
              limit={limits.max_cost_month}
              text={`${formatMoney(p.estimated_cost_month, p.currency)} of ${formatMoney(limits.max_cost_month ?? null, limits.currency ?? p.currency)}`}
            />
            {!hasLimit && <p className="text-muted-foreground">No budgets set.</p>}
            {limits.max_cost_month != null && p.estimated_cost_month === null && <p className="text-muted-foreground">The cost budget isn’t checked: there are no prices in the budget’s currency.</p>}
          </li>
        );
      })}
    </ul>
  );
}

function Records({ usage }: { usage: Usage }) {
  if (usage.records.length === 0) return <p className="text-sm text-muted-foreground">Nothing recorded since {formatDate(usage.since)}.</p>;
  return (
    <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint] [&>[data-slot=table-container]]:overflow-visible" role="region" aria-label="Usage by month, destination and policy" tabIndex={0}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Month</TableHead>
            <TableHead>Destination</TableHead>
            <TableHead>Policy</TableHead>
            <TableHead className="text-right">Sent</TableHead>
            <TableHead className="text-right">Read</TableHead>
            <TableHead className="text-right">Requests</TableHead>
            <TableHead className="text-right">Stored</TableHead>
            <TableHead className="text-right">Estimated cost</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {usage.records.map((r, i) => (
            <TableRow key={`${r.month}-${r.destination_id}-${r.policy_id ?? "none"}-${i}`}>
              <TableCell>{r.month.slice(0, 7)}</TableCell>
              <TableCell>{r.destination_name ?? "A removed destination"}</TableCell>
              <TableCell>{r.policy_id === null ? "Not from a policy (restores, clean-up)" : r.policy_deleted ? "A deleted policy" : r.policy_name}</TableCell>
              <TableCell className="text-right tabular-nums">{formatBytes(r.bytes_uploaded)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatBytes(r.bytes_downloaded)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(r.requests)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatBytes(r.stored_bytes)}</TableCell>
              <TableCell className="text-right tabular-nums">{r.estimated_cost === null ? "—" : formatMoney(r.estimated_cost, r.currency)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

const MONTHS = [1, 3, 6, 12, 24];

function UsageBody() {
  const [months, setMonths] = useState(3);
  const query = useQuery({ queryKey: opsKeys.usage(months), queryFn: () => vaultApi.usage(months), placeholderData: (previous) => previous });
  return (
    <QueryState query={query} label="Loading storage usage" errorTitle="Couldn’t load storage usage" rows={4}>
      {(usage) => (
        <div className="grid gap-8" data-testid="vault-usage">
          <Panel className="text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <EstimateLabel>Costs are estimates</EstimateLabel>
            </div>
            <p className="text-muted-foreground">{usage.estimate_notice}</p>
          </Panel>
          <Section id="destinations" title="By destination">
            <Destinations usage={usage} />
          </Section>
          <Section id="policies" title="By policy" description="Vault warns at 80 % of a budget; when one is reached, media backups wait.">
            <Policies usage={usage} />
          </Section>
          <Section
            id="months"
            title="Month by month"
            action={
              <FormField label="Months" className="w-40">
                {(c) => <SelectField {...c} value={String(months)} onValueChange={(v) => setMonths(Number(v))} options={MONTHS.map((m) => ({ value: String(m), label: m === 1 ? "This month" : `Last ${m} months` }))} />}
              </FormField>
            }
          >
            <Records usage={usage} />
          </Section>
        </div>
      )}
    </QueryState>
  );
}

export function UsagePage() {
  return (
    <VaultPage permission="vault.manage">
      <UsageBody />
    </VaultPage>
  );
}
