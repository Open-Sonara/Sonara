"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { formatCost, formatCount } from "@/lib/storage/location-display";
import {
  COST_CATEGORY_LABELS,
  ENFORCEMENT_LABELS,
  MEASUREMENT_LABELS,
  MEASUREMENT_TONES,
  budgetSentence,
  groupBytes,
  groupLabel,
} from "@/lib/storage/metering";
import type { BudgetOverview, CloudUsageSections, EnforcementEntry, Measurement, ProviderCosts, TransferDimension, TransferGroup } from "@/lib/storage/types";
import { formatBytes } from "@/lib/utils/format";
import { providerHref } from "./providers-page";
import { locationHref } from "./storage-overview";
import { Fact, StorageNotice } from "./storage-parts";

/** How a figure was measured: exact, estimated, reported by a gateway, or billed. */
export function MeasurementBadge({ measurement }: { measurement: Measurement }) {
  return (
    <ToneBadge tone={MEASUREMENT_TONES[measurement]}>
      <span className="sr-only">Measurement: </span>
      {MEASUREMENT_LABELS[measurement]}
    </ToneBadge>
  );
}

/** A figure with its measurement badge. */
export function MeasuredFact({ label, measurement, children, testId }: { label: string; measurement: Measurement; children: React.ReactNode; testId?: string }) {
  return (
    <Fact label={label} testId={testId}>
      <span className="flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="tabular-nums">{children}</span>
        <MeasurementBadge measurement={measurement} />
      </span>
    </Fact>
  );
}

/** Transfer by one dimension: a row per value with its bytes, share and measurement. */
export function BreakdownTable({ title, groups, dim, testId, empty = "Nothing transferred in this period." }: { title: string; groups: TransferGroup[]; dim: TransferDimension; testId?: string; empty?: string }) {
  const total = groups.reduce((sum, g) => sum + groupBytes(g), 0);
  return (
    <div className="grid min-w-0 gap-2" data-testid={testId}>
      <h4 className="text-sm font-medium">{title}</h4>
      {groups.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <div className="min-w-0 overflow-x-auto" role="region" aria-label={title} tabIndex={0}>
          <table className="w-full min-w-0 text-sm">
            <caption className="sr-only">{title}</caption>
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                <th scope="col" className="py-1.5 pr-3 font-medium">
                  Name
                </th>
                <th scope="col" className="py-1.5 pr-3 text-right font-medium">
                  Transferred
                </th>
                <th scope="col" className="py-1.5 pr-3 text-right font-medium">
                  Share
                </th>
                <th scope="col" className="py-1.5 font-medium">
                  Measured
                </th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g, i) => {
                const bytes = groupBytes(g);
                return (
                  <tr key={`${g.keys[dim] ?? "none"}-${i}`} className="border-b last:border-0">
                    <th scope="row" className="max-w-[16rem] py-1.5 pr-3 text-left font-normal break-words">
                      {groupLabel(g, dim)}
                    </th>
                    <td className="py-1.5 pr-3 text-right tabular-nums whitespace-nowrap">
                      {formatBytes(bytes)}
                      {g.estimated_bytes > 0 && g.exact_bytes > 0 && <span className="block text-xs text-muted-foreground">{formatBytes(g.estimated_bytes)} estimated</span>}
                    </td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{total ? `${Math.round((bytes / total) * 100)}%` : "—"}</td>
                    <td className="py-1.5">
                      <MeasurementBadge measurement={g.measurement} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Billed charges of a provider: the list, and a form to add one for a billing period. */
function BilledCharges({ provider }: { provider: ProviderCosts }) {
  const queryClient = useQueryClient();
  const periods = useQuery({ queryKey: storageKeys.billingPeriods(provider.id), queryFn: () => storageApi.billingPeriods(provider.id, 12) });
  const [period, setPeriod] = useState("");
  const [amount, setAmount] = useState<number | null>(null);
  const [currency, setCurrency] = useState(provider.currency ?? "");
  const [note, setNote] = useState("");
  const [shown, setShown] = useState(false);
  const chosen = period || periods.data?.items[1]?.start || periods.data?.items[0]?.start || "";
  const errors: Record<string, string> = {};
  if (amount == null || Number.isNaN(amount) || amount < 0) errors.amount = "Enter the amount on the bill.";
  if (!/^[A-Za-z]{3}$/.test(currency)) errors.currency = "Use a three-letter currency code.";
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["storage", "usage"] });
  const add = useMutation({
    mutationFn: () => storageApi.addBilledCharge({ provider_id: provider.id, period_start: chosen, amount: String(amount), currency, note: note.trim() || null }),
    onSuccess: () => {
      toast.success("Billed charge added.");
      setAmount(null);
      setNote("");
      setShown(false);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add the charge.")),
  });
  const remove = useMutation({
    mutationFn: (id: string) => storageApi.deleteBilledCharge(id),
    onSuccess: () => {
      toast.success("Billed charge removed.");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the charge.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setShown(true);
    if (Object.keys(errors).length || !chosen) return;
    add.mutate();
  };
  const err = shown ? errors : {};
  return (
    <div className="grid gap-3" data-testid="billed-charges">
      <h4 className="text-sm font-medium">Billed charges</h4>
      <p className="text-xs text-muted-foreground">Enter what your provider’s bill says, to compare it with Sonara’s estimate. Sonara never reads your bill itself.</p>
      {provider.billed.length > 0 && (
        <ul className="grid gap-1.5">
          {provider.billed.map((c) => (
            <li key={c.id} className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
              <span className="min-w-0 break-words">
                {c.period_start} to {c.period_end}: <span className="tabular-nums">{formatCost(c.amount, c.currency)}</span>
                {c.note && <span className="text-muted-foreground"> · {c.note}</span>}
              </span>
              <span className="flex items-center gap-1.5">
                <MeasurementBadge measurement="billed" />
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove the charge for ${c.period_start}`} onClick={() => remove.mutate(c.id)} disabled={remove.isPending}>
                  <Trash2 aria-hidden />
                </Button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <form noValidate onSubmit={submit} className="grid items-end gap-3 sm:grid-cols-[minmax(0,12rem)_minmax(0,8rem)_minmax(0,6rem)_minmax(0,1fr)_auto]">
        <FormField label="Billing period">
          {(c) => <SelectField {...c} value={chosen} onValueChange={setPeriod} options={(periods.data?.items ?? []).map((p) => ({ value: p.start, label: `${p.start} to ${p.end}` }))} placeholder="Loading…" />}
        </FormField>
        <FormField label="Amount" error={err.amount}>
          {(c) => <NumberInput {...c} value={amount} onValueChange={(v) => setAmount(Number.isNaN(v) ? null : v)} />}
        </FormField>
        <FormField label="Currency" error={err.currency}>
          {(c) => <Input {...c} value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase().slice(0, 3))} maxLength={3} className="uppercase" autoComplete="off" />}
        </FormField>
        <FormField label="Note" optional>
          {(c) => <Input {...c} value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} autoComplete="off" />}
        </FormField>
        <Button type="submit" variant="outline" disabled={add.isPending} data-testid="billed-charge-add">
          {add.isPending ? "Adding…" : "Add"}
        </Button>
      </form>
    </div>
  );
}

/** One provider's estimated costs for its billing period, the breakdown, and estimated against billed. */
export function ProviderCostsCard({ provider }: { provider: ProviderCosts }) {
  const money = (n: number | null) => formatCost(n, provider.currency);
  const categories = Object.entries(provider.breakdown ?? {}).filter(([, v]) => v > 0);
  return (
    <section className="grid min-w-0 gap-4 rounded-2xl border bg-card p-5 md:p-6" aria-labelledby={`costs-${provider.id}`} data-testid="provider-costs">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h3 id={`costs-${provider.id}`} className="text-base font-semibold tracking-tight break-words">
          <Link href={providerHref(provider.id)} className="underline-offset-4 hover:underline">
            {provider.name}
          </Link>
        </h3>
        {provider.pricing_source === "preset" && provider.preset_as_of && <ToneBadge tone="warning">Published prices from {provider.preset_as_of}</ToneBadge>}
      </header>
      {provider.estimated_to_date == null ? (
        <p className="text-sm text-muted-foreground" data-testid="provider-no-prices">
          No prices set, so there’s no cost estimate.{" "}
          <Link href={providerHref(provider.id)} className="font-medium text-foreground underline underline-offset-4">
            Add the provider’s prices
          </Link>
          .
        </p>
      ) : (
        <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <MeasuredFact label={`This billing period (${provider.billing_period.start} to ${provider.billing_period.end})`} measurement="estimated">
            {money(provider.estimated_to_date)}
          </MeasuredFact>
          <MeasuredFact label="Projected for the whole period" measurement="estimated">
            {money(provider.projected)}
          </MeasuredFact>
          <MeasuredFact label="Billed for this period" measurement="billed">
            {provider.billed_current_period != null ? formatCost(provider.billed_current_period, provider.currency) : "Not entered"}
          </MeasuredFact>
        </dl>
      )}
      {categories.length > 0 && (
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">In the chosen period, by kind</h4>
          <ul className="grid gap-0.5 text-sm text-muted-foreground sm:grid-cols-2">
            {categories.map(([k, v]) => (
              <li key={k} className="flex justify-between gap-3">
                <span>{COST_CATEGORY_LABELS[k] ?? k}</span>
                <span className="tabular-nums text-foreground">{money(v)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {provider.comparison.length > 0 && (
        <div className="grid gap-1.5 overflow-x-auto" data-testid="estimated-vs-billed" role="region" aria-label="Estimated and billed" tabIndex={0}>
          <table className="w-full text-sm">
            <caption className="text-left text-sm font-medium">Estimated and billed</caption>
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                <th scope="col" className="py-1.5 pr-3 font-medium">
                  Billing period
                </th>
                <th scope="col" className="py-1.5 pr-3 text-right font-medium">
                  Estimated
                </th>
                <th scope="col" className="py-1.5 text-right font-medium">
                  Billed
                </th>
              </tr>
            </thead>
            <tbody>
              {provider.comparison.map((c) => (
                <tr key={c.period_start} className="border-b last:border-0">
                  <th scope="row" className="py-1.5 pr-3 text-left font-normal">
                    {c.period_start} to {c.period_end}
                  </th>
                  <td className="py-1.5 pr-3 text-right tabular-nums">{money(c.estimated)}</td>
                  <td className="py-1.5 text-right tabular-nums">{formatCost(c.billed, c.currency ?? provider.currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <BilledCharges provider={provider} />
    </section>
  );
}

/** The budget's last evaluation per scope (installation, providers), with its flags. */
export function BudgetSummary({ budget, currency }: { budget: BudgetOverview; currency: string | null }) {
  const states = budget.states.filter((s) => s.allowance != null || s.suspended || s.background_paused || s.replication_paused);
  return (
    <div className="grid gap-3" data-testid="budget-summary">
      {budget.suspended && (
        <StorageNotice tone="bad" title="Cloud playback is suspended by the budget" testId="budget-suspended">
          The estimated cost passed the emergency suspension. It lifts when the billing period ends or the allowance is raised. Files stay in the library; nothing is deleted.
        </StorageNotice>
      )}
      {states.length === 0 ? (
        <p className="text-sm text-muted-foreground">No allowances set.</p>
      ) : (
        <ul className="grid gap-2">
          {states.map((s) => (
            <li key={s.provider_id ?? "installation"} className="grid gap-1 rounded-lg border px-3 py-2 text-sm">
              <span className="flex flex-wrap items-center gap-2 font-medium">
                {s.scope === "installation" ? "Installation" : (s.name ?? "Provider")}
                <MeasurementBadge measurement="estimated" />
                {s.background_paused && <ToneBadge tone="warning">Background work paused</ToneBadge>}
                {s.replication_paused && <ToneBadge tone="warning">Replication paused</ToneBadge>}
              </span>
              <span className="text-muted-foreground">
                {s.period_start} to {s.period_end}: {budgetSentence(s, (n) => formatCost(n, s.currency ?? currency))}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs text-muted-foreground">{budget.notice}</p>
    </div>
  );
}

/** How each location's transfers can be limited: strict (proxied, gateway) or estimated (direct links). */
export function EnforcementTable({ entries }: { entries: EnforcementEntry[] }) {
  const shown = entries.filter((e) => e.kind !== "local");
  if (shown.length === 0) return <p className="text-sm text-muted-foreground">No remote locations.</p>;
  return (
    <div className="grid gap-2 overflow-x-auto" data-testid="enforcement-table" role="region" aria-label="Quota enforcement per location" tabIndex={0}>
      <table className="w-full text-sm">
        <caption className="sr-only">Quota enforcement per location</caption>
        <thead>
          <tr className="border-b text-left text-xs text-muted-foreground">
            <th scope="col" className="py-1.5 pr-3 font-medium">
              Location
            </th>
            <th scope="col" className="py-1.5 pr-3 font-medium">
              Streaming
            </th>
            <th scope="col" className="py-1.5 font-medium">
              Limits are
            </th>
          </tr>
        </thead>
        <tbody>
          {shown.map((e) => (
            <tr key={e.location_id} className="border-b last:border-0">
              <th scope="row" className="py-1.5 pr-3 text-left font-normal break-words">
                <Link href={locationHref(e.location_id)} className="underline underline-offset-4">
                  {e.name}
                </Link>
              </th>
              <td className="py-1.5 pr-3">{e.mode}</td>
              <td className="py-1.5">
                <ToneBadge tone={e.effective === "strict" ? "good" : "warning"}>{ENFORCEMENT_LABELS[e.effective] ?? e.effective}</ToneBadge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-muted-foreground">{shown.find((e) => e.capabilities.direct.available)?.capabilities.direct.note ?? shown[0].capabilities.proxied.note}</p>
    </div>
  );
}

/** Sections from the quota enforcement, shown only on servers that have it. */
export function EnforcementSections({ report }: { report: Pick<CloudUsageSections, "allowances" | "active_streams" | "abnormal"> }) {
  const { allowances, active_streams: streams, abnormal } = report;
  if (!allowances.available && !streams.available && !abnormal.available) return null;
  return (
    <div className="grid gap-4" data-testid="enforcement-sections">
      {streams.available && (
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <MeasuredFact label="Active streams" measurement="exact">
            {formatCount(streams.total)}
          </MeasuredFact>
          <MeasuredFact label="Active remote streams" measurement="exact">
            {formatCount(streams.remote)}
          </MeasuredFact>
        </dl>
      )}
      {allowances.available && allowances.items.length > 0 && (
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">Remaining allowances</h4>
          <ul className="grid gap-1 text-sm">
            {allowances.items.map((a) => (
              <li key={`${a.scope}-${a.id ?? "all"}`} className="flex flex-wrap justify-between gap-2 rounded-lg border px-3 py-2">
                <span>{a.name}</span>
                <span className="tabular-nums text-muted-foreground">
                  {typeof a.remaining_bytes === "number"
                    ? `${formatBytes(a.remaining_bytes)} left${typeof a.limit_bytes === "number" ? ` of ${formatBytes(a.limit_bytes)}` : ""}`
                    : "No transfer limit"}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {abnormal.available && (
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">Abnormal usage alerts</h4>
          {abnormal.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">None.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {abnormal.items.map((a, i) => (
                <li key={String(a.id ?? i)} className="rounded-lg border px-3 py-2 break-words">
                  {String(a.summary ?? a.message ?? JSON.stringify(a))}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
