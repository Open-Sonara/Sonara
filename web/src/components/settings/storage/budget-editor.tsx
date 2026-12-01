"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { DEFAULT_BUDGET, buildBudget, validateBudget } from "@/lib/storage/metering";
import type { BudgetSettings, Provider, RequestAlert, StorageLocation, TransferAlert } from "@/lib/storage/types";
import { hasErrors } from "@/lib/utils/validation";
import { StorageNotice } from "./storage-parts";

const PERIODS = [
  { value: "day", label: "Day" },
  { value: "week", label: "Week (from Monday)" },
  { value: "month", label: "Calendar month" },
  { value: "billing", label: "Billing period" },
] as const;

const num = (v: number) => (Number.isNaN(v) ? null : v);

function ScopeTarget({ scope, value, onChange, providers, locations, error, allowAllUsers }: { scope: string; value: string | null; onChange: (v: string | null) => void; providers: Provider[]; locations: StorageLocation[]; error?: string; allowAllUsers?: boolean }) {
  if (scope === "installation") return null;
  if (scope === "user")
    return allowAllUsers ? (
      <FormField label="User" hint="Applies to each user separately.">
        {(c) => <Input {...c} value="Every user" readOnly disabled />}
      </FormField>
    ) : null;
  const options = scope === "provider" ? providers.filter((p) => p.kind !== "local").map((p) => ({ value: p.id, label: p.name })) : locations.filter((l) => l.provider.kind !== "local").map((l) => ({ value: l.id, label: l.name }));
  return (
    <FormField label={scope === "provider" ? "Provider" : "Location"} error={error}>
      {(c) => <SelectField {...c} value={value ?? ""} onValueChange={(v) => onChange(v || null)} options={options} placeholder="Choose one" />}
    </FormField>
  );
}

/** The `storage_budget` settings: billing cycle, estimated cost allowances, background limits and usage alerts. */
export function BudgetEditor({ providers, locations }: { providers: Provider[]; locations: StorageLocation[] }) {
  const settings = useQuery({ queryKey: storageKeys.budgetSettings, queryFn: storageApi.budgetSettings });
  if (settings.isPending) return <Skeleton className="h-64" />;
  if (settings.isError) return <ErrorState error={settings.error} title="Couldn’t load the budget settings" onRetry={() => void settings.refetch()} />;
  return <BudgetForm initial={{ ...DEFAULT_BUDGET, ...settings.data }} providers={providers} locations={locations} />;
}

function BudgetForm({ initial, providers, locations }: { initial: BudgetSettings; providers: Provider[]; locations: StorageLocation[] }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<BudgetSettings>(initial);
  const [percents, setPercents] = useState(initial.warning_percents.join(", "));
  const [shown, setShown] = useState(false);
  const errors = validateBudget(draft, percents);
  const err = shown ? errors : {};
  const set = <K extends keyof BudgetSettings>(key: K, value: BudgetSettings[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const remote = providers.filter((p) => p.kind !== "local");
  const save = useMutation({
    mutationFn: async () => {
      const saved = await storageApi.saveBudgetSettings(buildBudget(draft, percents));
      await storageApi.checkBudget();
      return saved;
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(storageKeys.budgetSettings, saved);
      void queryClient.invalidateQueries({ queryKey: ["storage", "usage"] });
      void queryClient.invalidateQueries({ queryKey: storageKeys.budget });
      setDraft(saved);
      setPercents(saved.warning_percents.join(", "));
      toast.success("Saved the budget and alerts.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the budget.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setShown(true);
    if (hasErrors(errors)) {
      toast.error("Check the highlighted fields.");
      return;
    }
    save.mutate();
  };
  const setTransfer = (i: number, change: Partial<TransferAlert>) => set("transfer_alerts", draft.transfer_alerts.map((a, j) => (j === i ? { ...a, ...change } : a)));
  const setRequest = (i: number, change: Partial<RequestAlert>) => set("request_alerts", draft.request_alerts.map((a, j) => (j === i ? { ...a, ...change } : a)));
  return (
    <form noValidate onSubmit={submit} className="grid gap-5" data-testid="budget-editor">
      <StorageNotice tone="info">An estimate, not a spending cap: your provider’s bill can differ and arrive later, and can include usage Sonara doesn’t see.</StorageNotice>

      <div className="grid gap-4 sm:grid-cols-3">
        <FormField label="Billing period starts on day" error={err.billing_cycle_day} hint="29–31 mean the last day in shorter months. A provider’s prices can set its own.">
          {(c) => <NumberInput {...c} value={draft.billing_cycle_day} onValueChange={(v) => set("billing_cycle_day", Number.isNaN(v) ? 1 : v)} />}
        </FormField>
        <FormField label="Currency" optional error={err.currency}>
          {(c) => <Input {...c} value={draft.currency ?? ""} onChange={(e) => set("currency", e.target.value.toUpperCase().slice(0, 3) || null)} maxLength={3} className="uppercase" autoComplete="off" />}
        </FormField>
        <FormField label="Monthly estimated allowance" optional error={err.monthly_allowance} hint="For every location priced in this currency.">
          {(c) => <NumberInput {...c} value={draft.monthly_allowance} onValueChange={(v) => set("monthly_allowance", num(v))} suffix={draft.currency ?? undefined} />}
        </FormField>
      </div>

      {remote.length > 0 && (
        <fieldset className="grid gap-3">
          <legend className="text-sm font-medium">Allowances per provider (optional, in each provider’s currency)</legend>
          <div className="grid gap-4 sm:grid-cols-3">
            {remote.map((p) => (
              <FormField key={p.id} label={p.name} optional error={err[`provider_allowances.${p.id}`]}>
                {(c) => (
                  <NumberInput
                    {...c}
                    value={draft.provider_allowances[p.id] ?? null}
                    onValueChange={(v) => {
                      const next = { ...draft.provider_allowances };
                      if (Number.isNaN(v)) delete next[p.id];
                      else next[p.id] = v;
                      set("provider_allowances", next);
                    }}
                    suffix={p.pricing?.currency ?? undefined}
                  />
                )}
              </FormField>
            ))}
          </div>
        </fieldset>
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Warn at these percentages" error={err.warning_percents} hint="Administrators are notified once per billing period at each, and Sonara Flow can react.">
          {(c) => <Input {...c} value={percents} onChange={(e) => setPercents(e.target.value)} inputMode="numeric" autoComplete="off" />}
        </FormField>
        <FormField label="Suspend cloud playback at" optional error={err.emergency_suspend_percent} hint="Of an allowance. Playback falls back to local copies where it can; background work pauses. Off when empty.">
          {(c) => <NumberInput {...c} value={draft.emergency_suspend_percent} onValueChange={(v) => set("emergency_suspend_percent", num(v))} suffix="%" />}
        </FormField>
        <FormField label="Most storage replication may use" optional error={err.max_replication_storage_gb} hint="New replication waits once stored copies reach it.">
          {(c) => <NumberInput {...c} value={draft.max_replication_storage_gb} onValueChange={(v) => set("max_replication_storage_gb", num(v))} suffix="GB" />}
        </FormField>
        <FormField label="Most requests background work may make" optional error={err.max_background_requests} hint="Per billing period, to every provider. Background work waits for the next period.">
          {(c) => <NumberInput {...c} value={draft.max_background_requests} onValueChange={(v) => set("max_background_requests", num(v))} />}
        </FormField>
        <FormField label="Warn when the cache hit rate drops below" optional error={err.cache_hit_rate_floor} hint={`Over the last ${draft.cache_hit_rate_days} days, once there are at least ${draft.cache_hit_rate_min_lookups} lookups.`}>
          {(c) => <NumberInput {...c} value={draft.cache_hit_rate_floor} onValueChange={(v) => set("cache_hit_rate_floor", num(v))} suffix="%" />}
        </FormField>
      </div>

      <fieldset className="grid gap-3" data-testid="transfer-alerts">
        <legend className="text-sm font-medium">Transfer alerts</legend>
        <p className="-mt-1 text-xs text-muted-foreground">Report-only: Sonara notifies and tells Sonara Flow; nothing is blocked. Exact bytes, unless you count direct streaming’s estimates.</p>
        {draft.transfer_alerts.map((a, i) => (
          <div key={i} className="grid items-end gap-3 rounded-xl border p-3 sm:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
            <FormField label="For">
              {(c) => (
                <SelectField
                  {...c}
                  value={a.scope}
                  onValueChange={(v) => setTransfer(i, { scope: v, scope_id: null })}
                  options={[
                    { value: "installation", label: "The installation" },
                    { value: "provider", label: "A provider" },
                    { value: "location", label: "A location" },
                    { value: "user", label: "Each user" },
                  ]}
                />
              )}
            </FormField>
            <ScopeTarget scope={a.scope} value={a.scope_id} onChange={(v) => setTransfer(i, { scope_id: v })} providers={providers} locations={locations} error={err[`transfer_alerts.${i}.scope_id`]} allowAllUsers />
            <FormField label="Every">
              {(c) => <SelectField {...c} value={a.period} onValueChange={(v) => setTransfer(i, { period: v })} options={[...PERIODS]} />}
            </FormField>
            <FormField label="Allowance" error={err[`transfer_alerts.${i}.limit_gb`]}>
              {(c) => <NumberInput {...c} value={a.limit_gb} onValueChange={(v) => setTransfer(i, { limit_gb: Number.isNaN(v) ? 0 : v })} suffix="GB" />}
            </FormField>
            <Button type="button" variant="ghost" size="icon" aria-label={`Remove transfer alert ${i + 1}`} onClick={() => set("transfer_alerts", draft.transfer_alerts.filter((_, j) => j !== i))}>
              <Trash2 aria-hidden />
            </Button>
            <SwitchRow className="py-0 sm:col-span-5" title="Count direct streaming’s estimates" control={(p) => <Switch {...p} checked={a.count_estimated} onCheckedChange={(v) => setTransfer(i, { count_estimated: v })} />} />
          </div>
        ))}
        <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={draft.transfer_alerts.length >= 50} onClick={() => set("transfer_alerts", [...draft.transfer_alerts, { scope: "installation", scope_id: null, period: "month", limit_gb: 100, count_estimated: false }])} data-testid="transfer-alert-add">
          <Plus aria-hidden /> Add a transfer alert
        </Button>
      </fieldset>

      <fieldset className="grid gap-3" data-testid="request-alerts">
        <legend className="text-sm font-medium">Request alerts</legend>
        <p className="-mt-1 text-xs text-muted-foreground">Storage requests Sonara made (reads, writes, listings). Report-only.</p>
        {draft.request_alerts.map((a, i) => (
          <div key={i} className="grid items-end gap-3 rounded-xl border p-3 sm:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
            <FormField label="For">
              {(c) => (
                <SelectField
                  {...c}
                  value={a.scope}
                  onValueChange={(v) => setRequest(i, { scope: v, scope_id: null })}
                  options={[
                    { value: "installation", label: "The installation" },
                    { value: "provider", label: "A provider" },
                    { value: "location", label: "A location" },
                  ]}
                />
              )}
            </FormField>
            <ScopeTarget scope={a.scope} value={a.scope_id} onChange={(v) => setRequest(i, { scope_id: v })} providers={providers} locations={locations} error={err[`request_alerts.${i}.scope_id`]} />
            <FormField label="Every">
              {(c) => <SelectField {...c} value={a.period} onValueChange={(v) => setRequest(i, { period: v })} options={[...PERIODS]} />}
            </FormField>
            <FormField label="Requests" error={err[`request_alerts.${i}.limit`]}>
              {(c) => <NumberInput {...c} value={a.limit} onValueChange={(v) => setRequest(i, { limit: Number.isNaN(v) ? 0 : v })} />}
            </FormField>
            <Button type="button" variant="ghost" size="icon" aria-label={`Remove request alert ${i + 1}`} onClick={() => set("request_alerts", draft.request_alerts.filter((_, j) => j !== i))}>
              <Trash2 aria-hidden />
            </Button>
          </div>
        ))}
        <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={draft.request_alerts.length >= 50} onClick={() => set("request_alerts", [...draft.request_alerts, { scope: "installation", scope_id: null, period: "billing", limit: 1_000_000, count_estimated: false }])}>
          <Plus aria-hidden /> Add a request alert
        </Button>
      </fieldset>

      <Button type="submit" className="justify-self-start" disabled={save.isPending} data-testid="budget-save">
        {save.isPending ? "Saving…" : "Save budget and alerts"}
      </Button>
    </form>
  );
}
