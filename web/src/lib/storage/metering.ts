/**
 * Cloud Usage, pricing profiles and budgets (Phase 34): labels, and the drafts behind the pricing and budget editors.
 * Pure functions, unit tested.
 */
import type { Tone } from "@/components/ui/tone-badge";
import type { FieldErrors } from "@/lib/utils/validation";
import type {
  BudgetSettings,
  Measurement,
  PriceTier,
  PricingPreset,
  ProviderPricing,
  RequestAlert,
  TransferAlert,
  TransferDimension,
  TransferGroup,
  UsagePeriod,
} from "./types";

export const PERIOD_OPTIONS: { value: UsagePeriod; label: string }[] = [
  { value: "day", label: "Today" },
  { value: "week", label: "7 days" },
  { value: "month", label: "30 days" },
  { value: "billing", label: "Billing period" },
  { value: "custom", label: "Custom" },
];

export const MEASUREMENT_LABELS: Record<Measurement, string> = {
  exact: "Exact",
  estimated: "Estimated",
  reported: "Reported by gateway",
  billed: "Billed",
  mixed: "Exact and estimated",
};

export const MEASUREMENT_TONES: Record<Measurement, Tone> = {
  exact: "good",
  estimated: "warning",
  reported: "neutral",
  billed: "neutral",
  mixed: "warning",
};

export const DELIVERY_LABELS: Record<string, string> = {
  local: "This server’s disks",
  cached: "Cache",
  proxied: "Through Sonara",
  direct: "Direct links",
  gateway: "Managed gateway",
  transcoded: "Converted copies",
};

export const TRAFFIC_LABELS: Record<string, string> = {
  interactive: "Playback",
  prefetch: "Next track, preloaded",
  offline: "Offline downloads",
  sync: "Library sync",
  background: "Background work",
};

export const MEDIA_LABELS: Record<string, string> = { audio: "Audio", video: "Video", artwork: "Artwork", other: "Other" };
export const NETWORK_LABELS: Record<string, string> = { local: "Local network", remote: "Remote" };

export const DIMENSION_LABELS: Record<TransferDimension, string> = {
  day: "Day",
  provider: "Provider",
  location: "Location",
  user: "User",
  device: "Device",
  media_type: "Audio or video",
  traffic_class: "Purpose",
  delivery: "Delivery",
  network: "Network",
};

export const ENFORCEMENT_LABELS: Record<string, string> = {
  strict: "Strict",
  estimated: "Estimated",
  mixed: "Estimated for direct links",
};

export const COST_CATEGORY_LABELS: Record<string, string> = {
  storage: "Storage",
  egress: "Downloads",
  ingress: "Uploads",
  write: "Write requests",
  list: "List requests",
  read: "Read requests",
  retrieval: "Retrieval fees",
  restore: "Restore requests",
  early_deletion: "Early deletions",
  gateway: "Gateway",
  formula: "By your formula",
  fixed: "Fixed fee",
  minimum: "Up to the minimum charge",
};

/** The name of a group's key in one dimension, for display. */
export function groupLabel(group: TransferGroup, dim: TransferDimension): string {
  const key = group.keys[dim] ?? null;
  const label = group.labels[dim] ?? null;
  if (dim === "delivery") return DELIVERY_LABELS[key ?? ""] ?? key ?? "Unknown";
  if (dim === "traffic_class") return TRAFFIC_LABELS[key ?? ""] ?? key ?? "Unknown";
  if (dim === "media_type") return MEDIA_LABELS[key ?? ""] ?? key ?? "Unknown";
  if (dim === "network") return key ? (NETWORK_LABELS[key] ?? key) : "Not detected";
  if (dim === "user") return key ? (label ?? "Deleted user") : "No user (shared links, background, deleted accounts)";
  if (dim === "device") return key ? (label ?? "Deleted device") : "No device given";
  if (dim === "provider" || dim === "location") return key ? (label ?? key) : "This server’s folders";
  return label ?? key ?? "Unknown";
}

export function groupBytes(group: Pick<TransferGroup, "exact_bytes" | "estimated_bytes">): number {
  return group.exact_bytes + group.estimated_bytes;
}

/** Days between two ISO dates, both included (custom periods allow at most 366). */
export function periodDays(start: string, end: string): number {
  const a = Date.parse(`${start}T00:00:00Z`);
  const b = Date.parse(`${end}T00:00:00Z`);
  if (Number.isNaN(a) || Number.isNaN(b)) return 0;
  return Math.round((b - a) / 86_400_000) + 1;
}

export function validateCustomPeriod(start: string, end: string): string | null {
  if (!start || !end) return "Choose the first and last day.";
  const days = periodDays(start, end);
  if (days < 1) return "The last day can’t be before the first.";
  if (days > 366) return "Choose at most 366 days.";
  return null;
}

// --- the pricing profile editor -------------------------------------------------------------------------------

export const PRICE_FIELDS = [
  { key: "per_gb_month", label: "Storage per GB-month", group: "storage" },
  { key: "per_gb_egress", label: "Downloads per GB", group: "transfer" },
  { key: "per_gb_ingress", label: "Uploads per GB", group: "transfer" },
  { key: "per_1k_write", label: "1,000 write requests", group: "requests" },
  { key: "per_1k_list", label: "1,000 list requests", group: "requests" },
  { key: "per_1k_read", label: "1,000 read requests", group: "requests" },
  { key: "per_1k_restore", label: "1,000 restore requests", group: "requests" },
  { key: "free_storage_gb", label: "Free storage", group: "free", suffix: "GB-month" },
  { key: "free_egress_gb", label: "Free downloads", group: "free", suffix: "GB" },
  { key: "free_class_a_requests", label: "Free write and list requests", group: "free", integer: true },
  { key: "free_class_b_requests", label: "Free read requests", group: "free", integer: true },
  { key: "free_egress_multiple_of_stored", label: "Free downloads as a multiple of data stored", group: "free", suffix: "×" },
  { key: "minimum_storage_days", label: "Minimum storage days", group: "storage", integer: true, suffix: "days" },
  { key: "gateway_per_1m_requests", label: "Gateway: 1 million requests", group: "gateway" },
  { key: "gateway_compute_per_1m_requests", label: "Gateway compute: 1 million requests", group: "gateway" },
  { key: "fixed_monthly", label: "Fixed fee", group: "bill" },
  { key: "minimum_monthly", label: "Minimum charge", group: "bill" },
] as const;

export const FORMULA_MAX = 500;

export type PriceKey = (typeof PRICE_FIELDS)[number]["key"];

export interface PricingDraft {
  currency: string;
  billingCycleDay: number | null;
  values: Record<PriceKey, number | null>;
  egressTiers: { upTo: number | null; price: number | null }[];
  retrieval: { storageClass: string; price: number | null }[];
  source: "manual" | "preset";
  preset: string | null;
  presetAsOf: string | null;
  storageTiers: PriceTier[] | null;
  unit: "gb" | "gib";
  formula: string;
  /** Since when changed prices apply: the ones before stay for the days before. */
  from: "today" | "day" | "always";
  fromDay: string;
}

const finite = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

export function pricingDraftFrom(p: ProviderPricing | undefined | null): PricingDraft {
  const pricing = p ?? {};
  const values = Object.fromEntries(PRICE_FIELDS.map((f) => [f.key, finite(pricing[f.key])])) as Record<PriceKey, number | null>;
  // the older request keys fill in the newer fields, so a saved profile shows what's charged
  if (values.per_1k_write == null && finite(pricing.per_1k_class_a) != null) values.per_1k_write = finite(pricing.per_1k_class_a);
  if (values.per_1k_list == null && finite(pricing.per_1k_class_a) != null) values.per_1k_list = finite(pricing.per_1k_class_a);
  if (values.per_1k_read == null && finite(pricing.per_1k_class_b) != null) values.per_1k_read = finite(pricing.per_1k_class_b);
  return {
    currency: pricing.currency ?? "",
    billingCycleDay: finite(pricing.billing_cycle_day),
    values,
    egressTiers: (pricing.egress_tiers ?? []).map((t) => ({ upTo: t.up_to, price: t.price })),
    retrieval: Object.entries(pricing.retrieval_per_gb ?? {}).map(([storageClass, price]) => ({ storageClass, price })),
    source: pricing.source === "preset" ? "preset" : "manual",
    preset: pricing.preset ?? null,
    presetAsOf: pricing.preset_as_of ?? null,
    storageTiers: pricing.storage_tiers ?? null,
    unit: pricing.unit === "gb" ? "gb" : "gib",
    formula: pricing.formula ?? "",
    from: "today",
    fromDay: "",
  };
}

/** Whether a profile has any price, so that a change has earlier prices to keep. */
export function hasPrices(p: ProviderPricing | undefined | null): boolean {
  const pricing = p ?? {};
  return (
    PRICE_FIELDS.some((f) => f.group !== "free" && f.key !== "minimum_storage_days" && finite(pricing[f.key]) !== null) ||
    [pricing.per_1k_class_a, pricing.per_1k_class_b].some((v) => finite(v) !== null) ||
    Boolean(pricing.formula || pricing.storage_tiers?.length || pricing.egress_tiers?.length || Object.keys(pricing.retrieval_per_gb ?? {}).length)
  );
}

export interface EarlierPrices {
  /** The first and last day they applied (null: from the beginning). */
  from: string | null;
  to: string;
  prices: { label: string; value: string }[];
}

/** The prices kept for earlier days, newest first, each with the days it applied and what it charged. */
export function earlierPrices(p: ProviderPricing | undefined | null, money: (amount: number, currency?: string) => string): EarlierPrices[] {
  const history = p?.history ?? [];
  const starts = [...history.slice(1).map((h) => h.valid_from), p?.valid_from];
  return history
    .map((entry, i) => ({
      from: entry.valid_from ?? null,
      to: dayBefore(starts[i] ?? ""),
      prices: [
        ...PRICE_FIELDS.filter((f) => f.group !== "free" && f.key !== "minimum_storage_days" && finite(entry[f.key]) !== null).map((f) => ({
          label: f.label.replace("GB", entry.unit === "gb" ? "GB" : "GiB"),
          value: money(entry[f.key] as number, entry.currency),
        })),
        ...(entry.formula ? [{ label: "Formula", value: entry.formula }] : []),
      ],
    }))
    .reverse();
}

function dayBefore(day: string): string {
  const at = Date.parse(`${day}T00:00:00Z`);
  return Number.isNaN(at) ? day : new Date(at - 86_400_000).toISOString().slice(0, 10);
}

/** A draft from a preset: its prices, marked as a preset with its date. */
export function draftFromPreset(preset: PricingPreset, current: PricingDraft): PricingDraft {
  const next = pricingDraftFrom({ ...preset.pricing, source: "preset", preset: preset.key, preset_as_of: preset.as_of });
  return { ...next, billingCycleDay: current.billingCycleDay, from: current.from, fromDay: current.fromDay };
}

const optional = (v: number | null): number | null => (v == null || Number.isNaN(v) ? null : v);

export function validatePricingDraft(d: PricingDraft): FieldErrors {
  const errors: FieldErrors = {};
  const currency = d.currency.trim();
  if (currency && !/^[A-Za-z]{3}$/.test(currency)) errors.currency = "Use a three-letter currency code, such as USD or EUR.";
  const anyPrice = PRICE_FIELDS.some((f) => optional(d.values[f.key]) !== null) || d.egressTiers.length > 0 || d.formula.trim() !== "";
  if (anyPrice && !currency) errors.currency = "Choose the currency of these prices.";
  for (const f of PRICE_FIELDS) {
    const v = optional(d.values[f.key]);
    if (v === null) continue;
    if (v < 0) errors[f.key] = "Use 0 or more.";
    else if ("integer" in f && f.integer && !Number.isInteger(v)) errors[f.key] = "Use a whole number.";
  }
  const day = optional(d.billingCycleDay);
  if (day !== null && (!Number.isInteger(day) || day < 1 || day > 31)) errors.billingCycleDay = "Use a day from 1 to 31.";
  if (d.formula.trim().length > FORMULA_MAX) errors.formula = `Use at most ${FORMULA_MAX} characters.`;
  if (d.from === "day" && !/^\d{4}-\d{2}-\d{2}$/.test(d.fromDay)) errors.fromDay = "Choose the first day these prices apply.";
  let previous = 0;
  d.egressTiers.forEach((t, i) => {
    const price = optional(t.price);
    const upTo = optional(t.upTo);
    if (price === null || price < 0) errors[`egressTiers.${i}.price`] = "Enter a price of 0 or more.";
    if (upTo === null && i < d.egressTiers.length - 1) errors[`egressTiers.${i}.upTo`] = "Only the last tier can be unlimited.";
    if (upTo !== null && upTo <= previous) errors[`egressTiers.${i}.upTo`] = "Each tier must go higher than the one before.";
    if (upTo !== null) previous = upTo;
  });
  d.retrieval.forEach((r, i) => {
    if (!r.storageClass.trim()) errors[`retrieval.${i}.storageClass`] = "Enter the storage class.";
    const price = optional(r.price);
    if (price === null || price < 0) errors[`retrieval.${i}.price`] = "Enter a price of 0 or more.";
  });
  return errors;
}

/** The profile to save (null values left out; the older request keys are replaced by the newer ones). */
export function buildPricing(d: PricingDraft): ProviderPricing {
  const out: ProviderPricing = {};
  const currency = d.currency.trim().toUpperCase();
  if (currency) out.currency = currency;
  out.source = d.source;
  if (d.source === "preset" && d.preset) {
    out.preset = d.preset;
    if (d.presetAsOf) out.preset_as_of = d.presetAsOf;
  }
  for (const f of PRICE_FIELDS) {
    const v = optional(d.values[f.key]);
    if (v !== null) (out as Record<string, unknown>)[f.key] = v;
  }
  const day = optional(d.billingCycleDay);
  if (day !== null) out.billing_cycle_day = day;
  if (d.egressTiers.length) out.egress_tiers = d.egressTiers.map((t) => ({ up_to: optional(t.upTo), price: optional(t.price) ?? 0 }));
  if (d.storageTiers?.length) out.storage_tiers = d.storageTiers;
  const retrieval = Object.fromEntries(d.retrieval.filter((r) => r.storageClass.trim()).map((r) => [r.storageClass.trim(), optional(r.price) ?? 0]));
  if (Object.keys(retrieval).length) out.retrieval_per_gb = retrieval;
  if (d.formula.trim()) out.formula = d.formula.trim();
  if (Object.keys(out).length === 1 && out.source === "manual" && d.unit === "gib") return {};
  if (d.unit === "gb") out.unit = "gb";
  if (d.from === "always") out.valid_from = null;
  if (d.from === "day") out.valid_from = d.fromDay;
  return out;
}

/** The server's messages about a profile, under the names the form's fields have. */
export function pricingFieldErrors(fields: FieldErrors): FieldErrors {
  const names: Record<string, string> = { "pricing.formula": "formula", "pricing.valid_from": "fromDay", "pricing.currency": "currency" };
  return Object.fromEntries(Object.entries(fields).map(([name, message]) => [names[name] ?? name.replace(/^pricing\./, ""), message]));
}

/** Whether a draft changed what's charged (a preset edited by hand becomes a manual profile). */
export function markEdited(d: PricingDraft): PricingDraft {
  return d.source === "preset" ? { ...d, source: "manual" } : d;
}

// --- the budget editor ----------------------------------------------------------------------------------------

export const DEFAULT_BUDGET: BudgetSettings = {
  billing_cycle_day: 1,
  currency: null,
  monthly_allowance: null,
  provider_allowances: {},
  warning_percents: [50, 75, 90, 100],
  emergency_suspend_percent: null,
  max_replication_storage_gb: null,
  max_background_requests: null,
  transfer_alerts: [],
  request_alerts: [],
  cache_hit_rate_floor: null,
  cache_hit_rate_days: 7,
  cache_hit_rate_min_lookups: 100,
};

/** "50, 75, 90, 100" → [50, 75, 90, 100]; null when something isn't a whole number from 1 to 1,000. */
export function parsePercents(text: string): number[] | null {
  const parts = text.split(/[\s,;]+/).filter(Boolean);
  const values = parts.map(Number);
  if (values.some((v) => !Number.isInteger(v) || v < 1 || v > 1000)) return null;
  return [...new Set(values)].sort((a, b) => a - b);
}

export function validateBudget(b: BudgetSettings, percentsText: string): FieldErrors {
  const errors: FieldErrors = {};
  if (!Number.isInteger(b.billing_cycle_day) || b.billing_cycle_day < 1 || b.billing_cycle_day > 31) errors.billing_cycle_day = "Use a day from 1 to 31.";
  if (b.currency && !/^[A-Za-z]{3}$/.test(b.currency)) errors.currency = "Use a three-letter currency code, such as USD or EUR.";
  if (b.monthly_allowance != null && !(b.monthly_allowance > 0)) errors.monthly_allowance = "Enter an amount above 0, or leave it empty.";
  if (b.monthly_allowance != null && !b.currency) errors.currency = "Choose the currency of the allowance.";
  for (const [id, amount] of Object.entries(b.provider_allowances)) {
    if (!(amount > 0)) errors[`provider_allowances.${id}`] = "Enter an amount above 0, or remove it.";
  }
  if (parsePercents(percentsText) === null || !percentsText.trim()) errors.warning_percents = "List whole percentages from 1 to 1,000, such as 50, 75, 90, 100.";
  const emergency = b.emergency_suspend_percent;
  if (emergency != null && (!Number.isInteger(emergency) || emergency < 50 || emergency > 1000)) errors.emergency_suspend_percent = "Use 50–1,000 %.";
  if (b.max_replication_storage_gb != null && !(b.max_replication_storage_gb > 0)) errors.max_replication_storage_gb = "Enter a size above 0, or leave it empty.";
  if (b.max_background_requests != null && !(Number.isInteger(b.max_background_requests) && b.max_background_requests > 0)) errors.max_background_requests = "Enter a whole number above 0, or leave it empty.";
  if (b.cache_hit_rate_floor != null && !(b.cache_hit_rate_floor > 0 && b.cache_hit_rate_floor <= 100)) errors.cache_hit_rate_floor = "Use a percentage from 1 to 100.";
  b.transfer_alerts.forEach((a, i) => {
    if (!(a.limit_gb > 0)) errors[`transfer_alerts.${i}.limit_gb`] = "Enter a size above 0.";
    if (a.scope !== "installation" && a.scope !== "user" && !a.scope_id) errors[`transfer_alerts.${i}.scope_id`] = "Choose one.";
  });
  b.request_alerts.forEach((a, i) => {
    if (!(Number.isInteger(a.limit) && a.limit > 0)) errors[`request_alerts.${i}.limit`] = "Enter a whole number above 0.";
    if (a.scope !== "installation" && !a.scope_id) errors[`request_alerts.${i}.scope_id`] = "Choose one.";
  });
  return errors;
}

/** The settings to save: percentages parsed, the currency upper-cased, empty scope ids dropped where they mean "all". */
export function buildBudget(b: BudgetSettings, percentsText: string): BudgetSettings {
  const clean = <T extends TransferAlert | RequestAlert>(a: T): T => ({ ...a, scope_id: a.scope === "installation" ? null : a.scope_id || null });
  return {
    ...b,
    currency: b.currency ? b.currency.trim().toUpperCase() : null,
    warning_percents: parsePercents(percentsText) ?? b.warning_percents,
    transfer_alerts: b.transfer_alerts.map(clean),
    request_alerts: b.request_alerts.map(clean),
  };
}

/** One sentence about a budget state, for the Cloud Usage page. */
export function budgetSentence(state: { estimated_cost: number | null; allowance: number | null; percent: number | null; suspended: boolean }, money: (n: number) => string): string {
  if (state.allowance == null || state.estimated_cost == null) return "No allowance set.";
  const pct = state.percent != null ? ` (${Math.round(state.percent)}%)` : "";
  return `${money(state.estimated_cost)} of ${money(state.allowance)} estimated${pct}${state.suspended ? "; cloud playback is suspended" : ""}.`;
}
