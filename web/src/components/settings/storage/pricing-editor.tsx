"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { formatDay } from "@/lib/stats/stats";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { formatCost } from "@/lib/storage/location-display";
import {
  PRICE_FIELDS,
  buildPricing,
  draftFromPreset,
  earlierPrices,
  hasPrices,
  markEdited,
  pricingDraftFrom,
  pricingFieldErrors,
  validatePricingDraft,
  type PriceKey,
  type PricingDraft,
} from "@/lib/storage/metering";
import type { Provider } from "@/lib/storage/types";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";
import { SettingsSection } from "../settings-section";
import { StorageNotice } from "./storage-parts";

const GROUPS: { key: string; title: string; hint?: string }[] = [
  { key: "storage", title: "Storage" },
  { key: "transfer", title: "Transfer" },
  { key: "requests", title: "Requests", hint: "Write requests are uploads and copies; list requests read folder listings." },
  { key: "free", title: "Free each billing period", hint: "Allowances the provider gives the whole account every billing period." },
  { key: "bill", title: "On the whole bill", hint: "For the provider’s account and each billing period: a fee on top of what is used, and the least that is charged however little is used." },
  { key: "gateway", title: "Managed gateway (optional)", hint: "Sonara can’t see the gateway’s CPU time, so compute is an average cost per request." },
];

const NONE = "__none";
const UNITS = [
  { value: "gib", label: "GiB (1,073,741,824 bytes)" },
  { value: "gb", label: "GB (1,000,000,000 bytes)" },
];
const FROM = [
  { value: "today", label: "From today" },
  { value: "day", label: "From another day" },
  { value: "always", label: "For all days, also past ones" },
];
const today = () => new Date().toISOString().slice(0, 10);

/** A provider's pricing profile: what Sonara's cost estimates use for every location of the provider. */
export function PricingEditor({ provider }: { provider: Provider }) {
  const queryClient = useQueryClient();
  const presets = useQuery({ queryKey: storageKeys.pricingPresets, queryFn: storageApi.pricingPresets, staleTime: 3_600_000 });
  const [draft, setDraft] = useState<PricingDraft>(() => pricingDraftFrom(provider.pricing));
  const [presetKey, setPresetKey] = useState<string>(NONE);
  const [shown, setShown] = useState(false);
  const [refused, setRefused] = useState<FieldErrors>({});
  const errors = validatePricingDraft(draft);
  const err = shown ? { ...refused, ...errors } : {};
  const edit = (change: (d: PricingDraft) => PricingDraft) => {
    setRefused({});
    setDraft((d) => markEdited(change(d)));
  };
  const setValue = (key: PriceKey, value: number | null) => edit((d) => ({ ...d, values: { ...d.values, [key]: value } }));
  const items = presets.data?.items ?? [];
  const ordered = [...items.filter((p) => p.flavors.includes(provider.flavor)), ...items.filter((p) => !p.flavors.includes(provider.flavor))];
  const gb = draft.unit === "gb" ? "GB" : "GiB";
  const earlier = earlierPrices(provider.pricing, (amount, currency) => formatCost(amount, currency));
  const formulaHelp = presets.data?.formula;
  const applied = draft.source === "preset" ? items.find((p) => p.key === draft.preset) : undefined;
  const save = useMutation({
    mutationFn: () => storageApi.updateProvider(provider.id, { pricing: buildPricing(draft) }),
    onSuccess: (p) => {
      queryClient.setQueryData(storageKeys.provider(p.id), p);
      void queryClient.invalidateQueries({ queryKey: storageKeys.providers, exact: true });
      void queryClient.invalidateQueries({ queryKey: ["storage", "usage"] });
      setDraft(pricingDraftFrom(p.pricing));
      toast.success("Saved the prices. Estimates use them from now on.");
    },
    onError: (e) => {
      const fields = isApiError(e) ? pricingFieldErrors(e.fieldErrors) : {};
      setRefused(fields);
      toast.error(hasErrors(fields) ? "Check the highlighted fields." : errorMessage(e, "Couldn’t save the prices."));
    },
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
  return (
    <form noValidate onSubmit={submit} data-testid="pricing-editor">
      <SettingsSection
        id="provider-pricing"
        title="Prices"
        description="Sonara’s cost estimates use these prices for every location of this provider; a location’s own prices override them. Sonara never sees your bill, and no prices are assumed: without them there’s no estimate."
        footer={
          <Button type="submit" disabled={save.isPending} data-testid="pricing-save">
            {save.isPending ? "Saving…" : "Save prices"}
          </Button>
        }
      >
        <div className="grid gap-5">
          <div className="grid gap-2">
            <div className="flex flex-wrap items-end gap-2">
              <FormField label="Start from a provider’s published prices" optional className="min-w-0 flex-1 sm:max-w-md">
                {(c) => (
                  <SelectField
                    {...c}
                    value={presetKey}
                    onValueChange={setPresetKey}
                    options={[{ value: NONE, label: presets.isPending ? "Loading…" : "Choose a price list" }, ...ordered.map((p) => ({ value: p.key, label: `${p.label} (${p.as_of})` }))]}
                  />
                )}
              </FormField>
              <Button
                type="button"
                variant="outline"
                disabled={presetKey === NONE}
                onClick={() => {
                  const preset = items.find((p) => p.key === presetKey);
                  if (preset) setDraft((d) => draftFromPreset(preset, d));
                }}
                data-testid="pricing-apply-preset"
              >
                Use these prices
              </Button>
            </div>
            {applied ? (
              <StorageNotice tone="warning" title={`Prices from ${applied.label}, as published on ${applied.as_of}`} testId="pricing-preset-notice">
                <p>
                  {applied.notice}{" "}
                  <a href={applied.url} target="_blank" rel="noreferrer noopener" className="font-medium text-foreground underline underline-offset-4">
                    The provider’s price list
                  </a>
                </p>
                {applied.notes.length > 0 && (
                  <ul className="mt-1 grid list-disc gap-0.5 pl-4">
                    {applied.notes.map((n) => (
                      <li key={n}>{n}</li>
                    ))}
                  </ul>
                )}
              </StorageNotice>
            ) : (
              draft.source === "preset" &&
              draft.preset && (
                <p className="text-xs text-muted-foreground">
                  From a published price list ({draft.preset}, {draft.presetAsOf}). Check your provider’s current prices.
                </p>
              )
            )}
          </div>

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <FormField label="Currency" error={err.currency} hint="Three letters, such as USD or EUR.">
              {(c) => (
                <Input {...c} value={draft.currency} onChange={(e) => edit((d) => ({ ...d, currency: e.target.value.toUpperCase().slice(0, 3) }))} maxLength={3} className="uppercase" autoComplete="off" spellCheck={false} />
              )}
            </FormField>
            <FormField label="Billing period starts on day" optional error={err.billingCycleDay} hint="Leave empty to use the installation’s day (Cloud Usage, budget). 29–31 mean the last day in shorter months.">
              {(c) => <NumberInput {...c} value={draft.billingCycleDay} onValueChange={(v) => setDraft((d) => ({ ...d, billingCycleDay: Number.isNaN(v) ? null : v }))} />}
            </FormField>
            <FormField label="A gigabyte on the bill is" error={err.unit} hint="For every price, free amount and tier here, and for these locations’ own prices. The difference is 7%.">
              {(c) => <SelectField {...c} value={draft.unit} onValueChange={(v) => edit((d) => ({ ...d, unit: v === "gb" ? "gb" : "gib" }))} options={UNITS} />}
            </FormField>
          </div>

          {GROUPS.map((g) => (
            <fieldset key={g.key} className="grid gap-3" data-testid={`pricing-group-${g.key}`}>
              <legend className="text-sm font-medium">{g.title}</legend>
              {g.hint && <p className="-mt-1 text-xs text-muted-foreground">{g.hint}</p>}
              <div className="grid gap-4 sm:grid-cols-3">
                {PRICE_FIELDS.filter((f) => f.group === g.key).map((f) => (
                  <FormField key={f.key} label={f.label.replace("GB", gb)} optional error={err[f.key]}>
                    {(c) => (
                      <NumberInput
                        {...c}
                        value={draft.values[f.key]}
                        onValueChange={(v) => setValue(f.key, Number.isNaN(v) ? null : v)}
                        suffix={"suffix" in f ? f.suffix.replace("GB", gb) : f.group === "free" ? undefined : draft.currency || undefined}
                      />
                    )}
                  </FormField>
                ))}
              </div>
            </fieldset>
          ))}

          <fieldset className="grid gap-3" data-testid="pricing-tiers">
            <legend className="text-sm font-medium">Download price tiers (optional)</legend>
            <p className="-mt-1 text-xs text-muted-foreground">For providers whose price per gigabyte drops with volume. Each tier applies up to its total for the billing period, after the free downloads.</p>
            {draft.egressTiers.map((t, i) => (
              <div key={i} className="grid items-end gap-3 sm:grid-cols-[1fr_1fr_auto]">
                <FormField label={`Tier ${i + 1}: up to`} optional error={err[`egressTiers.${i}.upTo`]} hint={i === draft.egressTiers.length - 1 ? "Empty: no limit." : undefined}>
                  {(c) => <NumberInput {...c} value={t.upTo} onValueChange={(v) => edit((d) => ({ ...d, egressTiers: d.egressTiers.map((x, j) => (j === i ? { ...x, upTo: Number.isNaN(v) ? null : v } : x)) }))} suffix={gb} />}
                </FormField>
                <FormField label={`Tier ${i + 1}: per ${gb}`} error={err[`egressTiers.${i}.price`]}>
                  {(c) => <NumberInput {...c} value={t.price} onValueChange={(v) => edit((d) => ({ ...d, egressTiers: d.egressTiers.map((x, j) => (j === i ? { ...x, price: Number.isNaN(v) ? null : v } : x)) }))} suffix={draft.currency || undefined} />}
                </FormField>
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove tier ${i + 1}`} onClick={() => edit((d) => ({ ...d, egressTiers: d.egressTiers.filter((_, j) => j !== i) }))}>
                  <Trash2 aria-hidden />
                </Button>
              </div>
            ))}
            <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={draft.egressTiers.length >= 10} onClick={() => edit((d) => ({ ...d, egressTiers: [...d.egressTiers, { upTo: null, price: null }] }))}>
              <Plus aria-hidden /> Add a tier
            </Button>
          </fieldset>

          <fieldset className="grid gap-3" data-testid="pricing-retrieval">
            <legend className="text-sm font-medium">Retrieval fees (optional)</legend>
            <p className="-mt-1 text-xs text-muted-foreground">A price per gigabyte read from storage classes that charge for it, such as infrequent access. The location’s storage class decides.</p>
            {draft.retrieval.map((r, i) => (
              <div key={i} className="grid items-end gap-3 sm:grid-cols-[1fr_1fr_auto]">
                <FormField label="Storage class" error={err[`retrieval.${i}.storageClass`]}>
                  {(c) => <Input {...c} value={r.storageClass} onChange={(e) => edit((d) => ({ ...d, retrieval: d.retrieval.map((x, j) => (j === i ? { ...x, storageClass: e.target.value } : x)) }))} className="font-mono" autoComplete="off" spellCheck={false} />}
                </FormField>
                <FormField label={`Per ${gb} read`} error={err[`retrieval.${i}.price`]}>
                  {(c) => <NumberInput {...c} value={r.price} onValueChange={(v) => edit((d) => ({ ...d, retrieval: d.retrieval.map((x, j) => (j === i ? { ...x, price: Number.isNaN(v) ? null : v } : x)) }))} suffix={draft.currency || undefined} />}
                </FormField>
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove the retrieval fee for ${r.storageClass || "this class"}`} onClick={() => edit((d) => ({ ...d, retrieval: d.retrieval.filter((_, j) => j !== i) }))}>
                  <Trash2 aria-hidden />
                </Button>
              </div>
            ))}
            <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={draft.retrieval.length >= 20} onClick={() => edit((d) => ({ ...d, retrieval: [...d.retrieval, { storageClass: "", price: null }] }))}>
              <Plus aria-hidden /> Add a retrieval fee
            </Button>
          </fieldset>

          <fieldset className="grid gap-3" data-testid="pricing-formula">
            <legend className="text-sm font-medium">Your own formula (optional)</legend>
            <p className="-mt-1 text-xs text-muted-foreground">
              For prices the fields can’t say: what one billing period is charged, in place of the single prices above. The fixed fee and the minimum charge come on top.
            </p>
            <FormField label="Formula" error={err.formula} hint={<>Numbers, + − * / and parentheses, such as <code className="font-mono">max(6.99, prices) * 1.19</code>.</>}>
              {(c) => <Textarea {...c} value={draft.formula} onChange={(e) => edit((d) => ({ ...d, formula: e.target.value }))} rows={2} className="font-mono" autoComplete="off" spellCheck={false} data-testid="pricing-formula-text" />}
            </FormField>
            {formulaHelp && (
              <details className="text-xs text-muted-foreground">
                <summary className="min-h-6 w-fit cursor-pointer rounded-sm font-medium text-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50">What a formula can use</summary>
                <dl className="mt-2 grid gap-x-4 gap-y-1 sm:grid-cols-[auto_1fr]">
                  {[...formulaHelp.variables, ...formulaHelp.functions.map((f) => ({ ...f, key: `${f.key}(…, …)` }))].map((v) => (
                    <div key={v.key} className="contents">
                      <dt className="font-mono text-foreground">{v.key}</dt>
                      <dd>{v.label.replaceAll("GB", gb)}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            )}
          </fieldset>

          {hasPrices(provider.pricing) && (
            <fieldset className="grid gap-3" data-testid="pricing-from">
              <legend className="text-sm font-medium">When changed prices apply</legend>
              <p className="-mt-1 text-xs text-muted-foreground">
                {provider.pricing?.valid_from ? `The saved prices apply from ${formatDay(provider.pricing.valid_from)} on. ` : ""}Days before a change keep the prices they had, so their estimates stay as they are.
              </p>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField label="These prices apply">
                  {(c) => <SelectField {...c} value={draft.from} onValueChange={(v) => setDraft((d) => ({ ...d, from: v as PricingDraft["from"] }))} options={FROM} />}
                </FormField>
                {draft.from === "day" && (
                  <FormField label="First day" error={err.fromDay} hint="Earlier prices from this day on are replaced. Days change at midnight UTC.">
                    {(c) => <Input {...c} type="date" max={today()} value={draft.fromDay} onChange={(e) => setDraft((d) => ({ ...d, fromDay: e.target.value }))} className="w-44" />}
                  </FormField>
                )}
              </div>
              {draft.from === "always" && <p className="text-xs text-muted-foreground">Past estimates change with these prices, and earlier prices are no longer kept.</p>}
              {earlier.length > 0 && (
                <div className="grid gap-1 text-xs" data-testid="pricing-earlier">
                  <p className="font-medium">Earlier prices</p>
                  <ul className="grid gap-1 text-muted-foreground">
                    {earlier.map((e) => (
                      <li key={e.to}>
                        <span className="text-foreground">{e.from ? `${formatDay(e.from)} to ${formatDay(e.to)}` : `Until ${formatDay(e.to)}`}:</span> {e.prices.map((p) => `${p.label} ${p.value}`).join(", ")}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </fieldset>
          )}

          {draft.storageTiers?.length ? (
            <p className="text-xs text-muted-foreground">
              <ToneBadge tone="neutral">Storage tiers</ToneBadge> {draft.storageTiers.length} storage price tiers from the price list are kept as they are.
            </p>
          ) : null}
        </div>
      </SettingsSection>
    </form>
  );
}
