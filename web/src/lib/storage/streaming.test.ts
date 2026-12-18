import { describe, expect, it } from "vitest";
import { snapBitrate } from "@/lib/player/quality";
import { buildOptionsBody, initialOptions, optionsFromLocation } from "./location-form";
import { looksLikeNetwork, networksFromText, validateStreamingSettings, variantCounts } from "./streaming";
import type { StorageLocation, StorageStreamingSettings, VariantProfile } from "./types";

const profile = (overrides: Partial<VariantProfile> = {}): VariantProfile => ({
  key: "remote_opus_128",
  label: "Remote Opus 128",
  codec: "opus",
  bitrate_kbps: 128,
  sample_rate_hz: null,
  channels: 2,
  quality: "standard",
  location_id: null,
  enabled: true,
  ...overrides,
});

const settings = (overrides: Partial<StorageStreamingSettings> = {}): StorageStreamingSettings => ({
  local_networks: ["127.0.0.0/8", "192.168.0.0/16", "fc00::/7"],
  variants_enabled: false,
  variant_profiles: [profile()],
  variants_on_import: false,
  variants_on_request: false,
  variant_daily_limit: 500,
  ...overrides,
});

describe("local networks", () => {
  it("reads one network per line or comma, without blanks or repeats", () => {
    expect(networksFromText("192.168.0.0/16\n\n 10.0.0.0/8 ,fd00::/8\n192.168.0.0/16")).toEqual(["192.168.0.0/16", "10.0.0.0/8", "fd00::/8"]);
  });

  it("recognises IPv4 and IPv6 networks and single addresses", () => {
    for (const ok of ["10.0.0.0/8", "192.168.1.5", "::1/128", "fe80::/10", "2001:db8::1"]) expect(looksLikeNetwork(ok)).toBe(true);
    for (const bad of ["10.0.0.0/33", "300.1.1.1", "home", "fe80::/129", ""]) expect(looksLikeNetwork(bad)).toBe(false);
  });
});

describe("streaming settings validation", () => {
  it("accepts the defaults", () => {
    expect(validateStreamingSettings(settings())).toEqual({});
  });

  it("flags bad networks, keys, names, bitrates and two profiles serving one quality", () => {
    const errors = validateStreamingSettings(
      settings({
        local_networks: ["192.168.0.0/16", "my wifi"],
        variant_daily_limit: 0,
        variant_profiles: [profile(), profile({ key: "remote_opus_128", label: " ", bitrate_kbps: 600 }), profile({ key: "Bad Key", quality: "standard" })],
      }),
    );
    expect(errors.local_networks).toContain("my wifi");
    expect(errors.variant_daily_limit).toBeTruthy();
    expect(errors["variant_profiles.1.key"]).toMatch(/Another profile/);
    expect(errors["variant_profiles.1.label"]).toBeTruthy();
    expect(errors["variant_profiles.1.bitrate_kbps"]).toBeTruthy();
    expect(errors["variant_profiles.2.key"]).toMatch(/lower-case/);
    expect(errors["variant_profiles.1.quality"]).toMatch(/serves this quality/);
  });

  it("lets a switched-off profile share a quality", () => {
    expect(validateStreamingSettings(settings({ variant_profiles: [profile(), profile({ key: "other", enabled: false })] }))).toEqual({});
  });
});

describe("variant counts", () => {
  it("summarises the states", () => {
    expect(variantCounts(undefined)).toBe("None made yet");
    expect(variantCounts({ counts: { present: 1200, pending: 3, generating: 1, failed: 2, outdated: 5 } })).toBe("1,200 stored · 4 waiting · 5 outdated · 2 failed");
  });
});

describe("location routing preferences", () => {
  it("default to allow and round-trip through the location form", () => {
    expect(initialOptions().routeLocal).toBe("allow");
    const body = buildOptionsBody({ ...initialOptions(), routeLocal: "prefer", routeRemote: "avoid" }, "s3");
    expect(body.route_local).toBe("prefer");
    expect(body.route_remote).toBe("avoid");
    const older = { pricing: {}, thresholds: {}, media_types: [] } as unknown as StorageLocation;
    expect(optionsFromLocation(older).routeRemote).toBe("allow"); // an older server leaves them out
  });

  it("leaves since when a location's prices apply to the server, so a change keeps the earlier ones", () => {
    const priced = { thresholds: {}, media_types: [], pricing: { currency: "EUR", per_gb_month: 0.02, per_1k_restore: 1, valid_from: "2026-03-01", history: [{ currency: "EUR", per_gb_month: 0.01 }] } } as unknown as StorageLocation;
    expect(buildOptionsBody(optionsFromLocation(priced), "s3").pricing).toEqual({ currency: "EUR", per_gb_month: 0.02, per_1k_restore: 1 });
  });
});

describe("custom bitrates", () => {
  it("snap to the server's steps", () => {
    expect(snapBitrate(100)).toBe(96);
    expect(snapBitrate(null)).toBe(192);
    expect(snapBitrate(330)).toBe(320);
  });
});
