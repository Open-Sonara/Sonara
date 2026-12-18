import { describe, expect, it } from "vitest";
import {
  DEFAULT_BUDGET,
  buildBudget,
  buildPricing,
  earlierPrices,
  hasPrices,
  pricingFieldErrors,
  budgetSentence,
  draftFromPreset,
  groupLabel,
  markEdited,
  parsePercents,
  periodDays,
  pricingDraftFrom,
  validateBudget,
  validateCustomPeriod,
  validatePricingDraft,
} from "./metering";
import type { PricingPreset, TransferGroup } from "./types";

const group = (dim: string, key: string | null, label: string | null = null): TransferGroup => ({ keys: { [dim]: key }, labels: { [dim]: label }, exact_bytes: 1, estimated_bytes: 0, requests: 1, presigns: 0, measurement: "exact" });

describe("Cloud Usage labels and periods", () => {
  it("names groups, including the ones without a value", () => {
    expect(groupLabel(group("delivery", "direct"), "delivery")).toBe("Direct links");
    expect(groupLabel(group("traffic_class", "prefetch"), "traffic_class")).toBe("Next track, preloaded");
    expect(groupLabel(group("user", "u1", "zoey"), "user")).toBe("zoey");
    expect(groupLabel(group("user", "u1", null), "user")).toBe("Deleted user");
    expect(groupLabel(group("user", null), "user")).toBe("No user (shared links, background, deleted accounts)");
    expect(groupLabel(group("network", null), "network")).toBe("Not detected");
    expect(groupLabel(group("location", null), "location")).toBe("This server’s folders");
  });

  it("checks custom periods", () => {
    expect(periodDays("2026-11-01", "2026-11-07")).toBe(7);
    expect(validateCustomPeriod("", "2026-11-07")).toMatch(/first and last/);
    expect(validateCustomPeriod("2026-11-07", "2026-11-01")).toMatch(/can’t be before/);
    expect(validateCustomPeriod("2025-01-01", "2026-11-07")).toMatch(/366/);
    expect(validateCustomPeriod("2026-11-01", "2026-11-30")).toBeNull();
  });
});

describe("pricing profile drafts", () => {
  it("round-trips a profile and replaces the older request keys", () => {
    const draft = pricingDraftFrom({ currency: "usd", per_gb_month: 0.02, per_1k_class_a: 5, per_1k_class_b: 0.4, billing_cycle_day: 15, egress_tiers: [{ up_to: 10240, price: 0.09 }, { up_to: null, price: 0.05 }] });
    expect(draft.values.per_1k_write).toBe(5);
    expect(draft.values.per_1k_list).toBe(5);
    expect(draft.values.per_1k_read).toBe(0.4);
    expect(validatePricingDraft(draft)).toEqual({});
    expect(buildPricing(draft)).toEqual({
      currency: "USD", source: "manual", per_gb_month: 0.02, per_1k_write: 5, per_1k_list: 5, per_1k_read: 0.4, billing_cycle_day: 15,
      egress_tiers: [{ up_to: 10240, price: 0.09 }, { up_to: null, price: 0.05 }],
    });
    expect(buildPricing(pricingDraftFrom({}))).toEqual({});
  });

  it("validates prices, tiers, retrieval fees and the cycle day", () => {
    const draft = pricingDraftFrom({});
    draft.values.per_gb_egress = -1;
    draft.values.free_class_a_requests = 1.5;
    draft.billingCycleDay = 32;
    draft.egressTiers = [{ upTo: null, price: 0.1 }, { upTo: 5, price: null }];
    draft.retrieval = [{ storageClass: " ", price: 1 }];
    const errors = validatePricingDraft(draft);
    expect(Object.keys(errors).sort()).toEqual(["billingCycleDay", "currency", "egressTiers.0.upTo", "egressTiers.1.price", "free_class_a_requests", "per_gb_egress", "retrieval.0.storageClass"]);
  });

  it("marks presets with their date, and a hand edit makes the profile manual", () => {
    const preset: PricingPreset = { key: "b2", label: "Backblaze B2", flavors: ["b2"], as_of: "2025-06-01", url: "https://x", notes: [], notice: "", pricing: { currency: "USD", per_gb_month: 0.006 } };
    const draft = draftFromPreset(preset, { ...pricingDraftFrom({}), billingCycleDay: 3 });
    expect(draft.billingCycleDay).toBe(3);
    expect(buildPricing(draft)).toMatchObject({ source: "preset", preset: "b2", preset_as_of: "2025-06-01", billing_cycle_day: 3 });
    expect(buildPricing(markEdited(draft))).not.toHaveProperty("preset");
  });

  it("reads and saves the unit, the fees and a formula, and since when they apply", () => {
    const stored = { currency: "EUR", unit: "gb" as const, fixed_monthly: 4.9, minimum_monthly: 7, formula: "prices * 1.19" };
    const draft = pricingDraftFrom(stored);
    expect(draft).toMatchObject({ unit: "gb", formula: "prices * 1.19", from: "today" });
    expect(buildPricing(draft)).toEqual({ ...stored, source: "manual" });
    expect(buildPricing({ ...draft, from: "always" })).toEqual({ ...stored, source: "manual", valid_from: null });
    expect(buildPricing({ ...draft, from: "day", fromDay: "2026-03-01" })).toEqual({ ...stored, source: "manual", valid_from: "2026-03-01" });
    expect(validatePricingDraft({ ...draft, from: "day" }).fromDay).toMatch(/first day/);
    expect(validatePricingDraft({ ...pricingDraftFrom({}), formula: "1" }).currency).toMatch(/currency/);
    expect(validatePricingDraft({ ...draft, formula: "1+".repeat(300) }).formula).toMatch(/500/);
    // without a price there is nothing to apply from a day
    expect(buildPricing({ ...pricingDraftFrom({}), from: "always" })).toEqual({});
  });

  it("lists the prices kept for earlier days", () => {
    const pricing = {
      currency: "USD", per_gb_month: 0.03, valid_from: "2026-11-20",
      history: [{ currency: "USD", per_gb_month: 0.01 }, { currency: "USD", unit: "gb" as const, per_gb_month: 0.02, formula: "prices + 1", valid_from: "2026-03-01" }],
    };
    expect(earlierPrices(pricing, (n, c) => `${n} ${c}`)).toEqual([
      { from: "2026-03-01", to: "2026-11-19", prices: [{ label: "Storage per GB-month", value: "0.02 USD" }, { label: "Formula", value: "prices + 1" }] },
      { from: null, to: "2026-02-28", prices: [{ label: "Storage per GiB-month", value: "0.01 USD" }] },
    ]);
    expect(earlierPrices({}, String)).toEqual([]);
    expect(hasPrices(pricing)).toBe(true);
    expect(hasPrices({ currency: "USD", billing_cycle_day: 4, minimum_storage_days: 90 })).toBe(false);
    expect(hasPrices({ formula: "5" })).toBe(true);
  });

  it("puts the server's messages on the form's fields", () => {
    expect(pricingFieldErrors({ "pricing.formula": "Character 1: a isn't known.", "pricing.valid_from": "x", "pricing.per_gb_month": "y" })).toEqual({
      formula: "Character 1: a isn't known.", fromDay: "x", per_gb_month: "y",
    });
  });
});

describe("budget drafts", () => {
  it("parses percentages and validates the settings", () => {
    expect(parsePercents("90, 50 75;50")).toEqual([50, 75, 90]);
    expect(parsePercents("50, 0")).toBeNull();
    expect(validateBudget(DEFAULT_BUDGET, "50, 75, 90, 100")).toEqual({});
    const bad = { ...DEFAULT_BUDGET, monthly_allowance: 10, emergency_suspend_percent: 20, transfer_alerts: [{ scope: "provider" as const, scope_id: null, period: "day" as const, limit_gb: 0, count_estimated: false }] };
    expect(Object.keys(validateBudget(bad, "")).sort()).toEqual(["currency", "emergency_suspend_percent", "transfer_alerts.0.limit_gb", "transfer_alerts.0.scope_id", "warning_percents"]);
  });

  it("builds what's saved and words a state", () => {
    const built = buildBudget({ ...DEFAULT_BUDGET, currency: "eur", request_alerts: [{ scope: "installation", scope_id: "x", period: "billing", limit: 5, count_estimated: false }] }, "100, 50");
    expect(built.currency).toBe("EUR");
    expect(built.warning_percents).toEqual([50, 100]);
    expect(built.request_alerts[0].scope_id).toBeNull();
    const money = (n: number) => `$${n.toFixed(2)}`;
    expect(budgetSentence({ estimated_cost: 12, allowance: 10, percent: 120, suspended: true }, money)).toBe("$12.00 of $10.00 estimated (120%); cloud playback is suspended.");
    expect(budgetSentence({ estimated_cost: null, allowance: null, percent: null, suspended: false }, money)).toBe("No allowance set.");
  });
});
