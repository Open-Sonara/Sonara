import { describe, expect, it } from "vitest";
import {
  acceptsContent,
  changeAction,
  contentTypesFor,
  describeRule,
  draftFromRule,
  draftToPayload,
  emptyDraft,
  excludedContentTypes,
  hasErrors,
  locationChoices,
  nextPriority,
  reorderRules,
  validateRule,
} from "./rules";
import type { RoutingRule, RuleField, StorageLocation } from "./types";

function location(over: Partial<StorageLocation> & { id: string; name: string }): StorageLocation {
  return {
    purpose: "general",
    provider: { id: "p", name: "Provider", kind: "s3", flavor: "minio" },
    bucket: "music",
    prefix: "",
    base_path: null,
    mode: "read_write",
    enabled: true,
    quota_bytes: null,
    priority: 100,
    tier: "hot",
    media_types: [],
    storage_class: null,
    streaming_mode: "proxied",
    url_expiry_s: 300,
    max_concurrency: 4,
    requests_per_second: null,
    cache_policy: "default",
    fetch_for_analysis: true,
    pricing: {},
    thresholds: {},
    background_restricted: false,
    restricted_reason: null,
    health: { status: "healthy", checked_at: null, error: null, unavailable_since: null },
    capabilities: {},
    used_bytes: null,
    object_count: null,
    usage_checked_at: null,
    library_root: null,
    events: { enabled: false, configured: false },
    last_test_at: null,
    last_test_ok: true,
    created_at: "2026-11-01T00:00:00Z",
    ...over,
  };
}

const LOCATIONS = [
  location({ id: "cold", name: "Cold", tier: "cold" }),
  location({ id: "local", name: "Scratch", provider: { id: "b", name: "This server", kind: "local", flavor: "disk" } }),
  location({ id: "ro", name: "Old NAS", mode: "read_only" }),
  location({ id: "off", name: "Off", enabled: false }),
  location({ id: "videos", name: "Videos only", media_types: ["video"] }),
];
const FIELDS: RuleField[] = [{ id: "play_count", label: "Plays", type: "number", ops: ["lt"] }];

describe("content types", () => {
  it("offers only routable types, and temporary ones only for placing", () => {
    const place = contentTypesFor("place").map((c) => c.value);
    expect(place).toContain("transcode_cache");
    expect(place).not.toContain("lyrics");
    expect(place).not.toContain("analysis");
    expect(contentTypesFor("migrate").map((c) => c.value)).not.toContain("acquisition_temp");
  });

  it("lists what can't be routed, with the reason", () => {
    const excluded = excludedContentTypes("replicate");
    expect(excluded.find((e) => e.info.value === "waveform")?.reason).toBe("Stored in the database, not as files.");
    expect(excluded.find((e) => e.info.value === "lyrics")?.reason).toMatch(/follow their audio/);
    expect(excluded.find((e) => e.info.value === "transcode_cache")?.reason).toMatch(/Temporary files/);
  });

  it("matches location media types (audio covers lossless)", () => {
    expect(acceptsContent({ media_types: [] }, "video")).toBe(true);
    expect(acceptsContent({ media_types: ["audio"] }, "lossless")).toBe(true);
    expect(acceptsContent({ media_types: ["video"] }, "audio")).toBe(false);
  });
});

describe("destinations", () => {
  it("lists enabled locations with why some can't be chosen", () => {
    const choices = locationChoices(LOCATIONS, "audio");
    expect(choices.map((c) => c.location.id)).not.toContain("off");
    expect(choices.find((c) => c.location.id === "ro")?.reason).toBe("Read-only");
    expect(choices.find((c) => c.location.id === "videos")?.reason).toMatch(/Doesn’t accept audio files/);
    expect(choices[0].reason).toBeNull();
  });

  it("keeps temporary content on this server", () => {
    const choices = locationChoices(LOCATIONS, "acquisition_temp");
    expect(choices.find((c) => c.location.id === "cold")?.reason).toBe("Not on this server");
    expect(choices.find((c) => c.location.id === "local")?.reason).toBeNull();
  });

  it("puts backups of replaced audio anywhere but a library (Phase 36), and only by placing them", () => {
    const withLibrary = [...LOCATIONS, location({ id: "lib", name: "Library bucket", purpose: "library" })];
    const choices = locationChoices(withLibrary, "audio_backups");
    expect(choices.find((c) => c.location.id === "lib")?.reason).toBe("Holds a library");
    expect(choices.find((c) => c.location.id === "cold")?.reason).toBeNull();
    expect(contentTypesFor("place").map((c) => c.value)).toContain("audio_backups");
    expect(contentTypesFor("replicate").map((c) => c.value)).not.toContain("audio_backups");
  });
});

describe("the rule draft", () => {
  it("validates what the server needs", () => {
    const draft = emptyDraft("migrate");
    const errors = validateRule(draft, { fields: FIELDS, locations: LOCATIONS });
    expect(errors.name).toBe("Give the rule a name.");
    expect(errors.location_id).toBe("Choose where it goes.");
    const ok = { ...draft, name: "Tier old music", location_id: "cold" };
    expect(hasErrors(validateRule(ok, { fields: FIELDS, locations: LOCATIONS }))).toBe(false);
    expect(validateRule({ ...ok, location_id: "ro" }, { fields: FIELDS, locations: LOCATIONS }).location_id).toMatch(/read-only/);
    const incomplete = { ...ok, conditions: { all: [{ field: "play_count", op: "lt", value: null }] } };
    const e = validateRule(incomplete, { fields: FIELDS, locations: LOCATIONS });
    expect(e.nodes).toEqual({ "0": "Enter a number." });
    expect(e.conditions).toBe("Some conditions aren’t complete.");
  });

  it("builds the request with options and role only where they apply", () => {
    const base = { ...emptyDraft("migrate"), name: " Tier ", location_id: "cold", delete_source: true, verify: "size" as const };
    expect(draftToPayload(base)).toEqual({
      name: "Tier",
      enabled: true,
      action: "migrate",
      content_type: "audio",
      conditions: null,
      location_id: "cold",
      role: null,
      schedule: "daily",
      options: { delete_source: true, verify: "size" },
    });
    const copy = draftToPayload({ ...changeAction(base, "replicate"), role: "backup" });
    expect(copy.options).toEqual({ verify: "size" });
    expect(copy.role).toBe("backup");
    const place = draftToPayload(changeAction(base, "place"));
    expect(place.schedule).toBeNull();
    expect(place.options).toEqual({});
    expect(place.role).toBeNull();
  });

  it("changing the action drops what no longer fits", () => {
    const temp = { ...emptyDraft("place"), content_type: "transcode_cache" as const };
    const moved = changeAction(temp, "migrate");
    expect(moved.content_type).toBe("audio");
    expect(moved.schedule).toBe("daily");
    expect(changeAction({ ...emptyDraft("replicate"), schedule: "on_import" }, "migrate").schedule).toBe("daily");
    expect(changeAction({ ...emptyDraft("replicate"), schedule: null }, "migrate").schedule).toBeNull();
    expect(changeAction({ ...emptyDraft("migrate"), delete_source: true }, "replicate").delete_source).toBe(false);
  });

  it("reads a saved rule back", () => {
    const rule: RoutingRule = {
      id: "r1",
      name: "Copy favorites",
      enabled: false,
      priority: 20,
      action: "replicate",
      content_type: "lossless",
      conditions: { field: "play_count", op: "lt", value: 3 },
      location: { id: "cold", name: "Cold", tier: "cold" },
      role: "replica",
      schedule: "on_import",
      options: { verify: "size" },
      last_run_at: null,
      created_at: "2026-11-01T00:00:00Z",
    };
    const draft = draftFromRule(rule);
    expect(draft.conditions).toEqual({ all: [{ field: "play_count", op: "lt", value: 3 }] });
    expect(draft).toMatchObject({ enabled: false, role: "replica", schedule: "on_import", verify: "size", location_id: "cold" });
    expect(describeRule(rule)).toBe("Lossless recordings → Cold · After each import");
  });
});

describe("priorities", () => {
  const rules = [
    { id: "a", name: "A", priority: 10 },
    { id: "b", name: "B", priority: 20 },
    { id: "c", name: "C", priority: 30 },
  ];

  it("moves a rule and renumbers only what changes", () => {
    expect(reorderRules(rules, 2, -1)).toEqual([
      { id: "c", priority: 20 },
      { id: "b", priority: 30 },
    ]);
    expect(reorderRules(rules, 0, -1)).toEqual([]);
    expect(reorderRules(rules, 2, 1)).toEqual([]);
  });

  it("untangles equal priorities", () => {
    const tied = [
      { id: "a", name: "A", priority: 100 },
      { id: "b", name: "B", priority: 100 },
    ];
    expect(reorderRules(tied, 1, -1)).toEqual([
      { id: "b", priority: 10 },
      { id: "a", priority: 20 },
    ]);
  });

  it("puts new rules last", () => {
    expect(nextPriority([])).toBe(10);
    expect(nextPriority(rules)).toBe(40);
  });
});
