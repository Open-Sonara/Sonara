import { describe, expect, it } from "vitest";
import {
  ENABLE_WINDOW_MS,
  GIB,
  buildLocationIn,
  buildProviderIn,
  canContinue,
  canEnable,
  connectionFields,
  groupFlavors,
  initialConnection,
  initialOptions,
  initialWhere,
  normalizePrefix,
  providerPlan,
  routableContentTypes,
  streamingChoices,
  testSignature,
  unroutableNotes,
  validateBasePath,
  validateBucket,
  validateCacheSettings,
  validateConnection,
  validateEndpoint,
  validateOptions,
  validatePrefix,
  validateStorageSettings,
  validateWhere,
  type ConnectionDraft,
  type ProviderSource,
  type WizardGate,
} from "./location-form";
import type { Flavor, FlavorField, Provider, StorageCacheSettings, StorageSettings } from "./types";

function flavor(over: Partial<Flavor> & Pick<Flavor, "kind" | "flavor">): Flavor {
  return {
    label: over.flavor,
    description: "",
    fields: [],
    defaults: { endpoint_url: null, region: null, addressing_style: null },
    capabilities: [],
    storage_classes: [],
    notes: [],
    module: null,
    ...over,
  };
}

const f = (key: string, label: string, over: Partial<FlavorField> = {}): FlavorField => ({ key, label, type: "string", required: false, placeholder: null, help: null, options: null, ...over });

const R2 = flavor({ kind: "s3", flavor: "r2", label: "Cloudflare R2", fields: [f("account_id", "Account ID", { required: true }), f("endpoint_url", "Endpoint"), f("access_key_id", "Access key ID"), f("secret_access_key", "Secret", { type: "secret" })], defaults: { endpoint_url: null, region: "auto", addressing_style: "path" } });
const AWS = flavor({ kind: "s3", flavor: "aws", label: "Amazon S3", fields: [f("region", "Region", { required: true }), f("endpoint_url", "Endpoint")], defaults: { endpoint_url: null, region: "us-east-1", addressing_style: "virtual" } });
const MINIO = flavor({ kind: "s3", flavor: "minio", label: "MinIO", fields: [f("endpoint_url", "Endpoint", { required: true }), f("region", "Region"), f("addressing_style", "Addressing", { type: "select", options: [{ value: "path", label: "Path" }, { value: "virtual", label: "Virtual" }] })], defaults: { endpoint_url: null, region: "us-east-1", addressing_style: "path" } });
const GENERIC = flavor({ kind: "s3", flavor: "generic", label: "Other S3-compatible", fields: [f("endpoint_url", "Endpoint", { required: true }), f("checksum_mode", "Checksums", { type: "select", options: [{ value: "when_required", label: "When required" }] }), f("bucket", "Bucket")] });
const WEBDAV = flavor({ kind: "module", flavor: "io.example.webdav:webdav", label: "WebDAV", fields: [f("url", "Server address", { required: true }), f("username", "User name"), f("password", "Password", { type: "secret", required: true }), f("verify", "Check the certificate", { type: "boolean" }), f("prefix", "Prefix")] });
const DISK = flavor({ kind: "local", flavor: "disk", label: "This server" });

type NewSource = Extract<ProviderSource, { mode: "new" }>;
const source = (kind: NewSource["kind"], fl: string): NewSource => ({ mode: "new", kind, flavor: fl });
const s3 = (fl: string): NewSource => source("s3", fl);

function filled(base: ConnectionDraft, over: Partial<ConnectionDraft>): ConnectionDraft {
  return { ...base, accessKeyId: "AKIAEXAMPLE7QX2", secretAccessKey: "s3cr3t/value", ...over };
}

function provider(over: Partial<Provider> & Pick<Provider, "id" | "kind" | "flavor">): Provider {
  return {
    name: over.id,
    builtin: false,
    endpoint_url: null,
    region: null,
    addressing_style: "auto",
    allow_private_network: false,
    has_ca_certificate: false,
    connect_timeout_s: 5,
    read_timeout_s: 30,
    max_attempts: 3,
    options: {},
    credential: null,
    credentials: [],
    locations: 0,
    last_test_at: null,
    last_test_ok: null,
    created_at: "2026-11-01T00:00:00Z",
    ...over,
  };
}

describe("provider types", () => {
  it("lists this server, then the S3 services in a fixed order, then modules by name", () => {
    const groups = groupFlavors([flavor({ kind: "s3", flavor: "generic" }), WEBDAV, flavor({ kind: "s3", flavor: "aws" }), DISK, R2, flavor({ kind: "module", flavor: "a:sftp", label: "SFTP" })]);
    expect(groups.local.map((x) => x.flavor)).toEqual(["disk"]);
    expect(groups.s3.map((x) => x.flavor)).toEqual(["aws", "r2", "generic"]);
    expect(groups.module.map((x) => x.label)).toEqual(["SFTP", "WebDAV"]);
  });

  it("keeps credentials and the bucket out of the connection fields", () => {
    expect(connectionFields(R2).map((x) => x.key)).toEqual(["account_id", "endpoint_url"]);
    expect(connectionFields(GENERIC).map((x) => x.key)).toEqual(["endpoint_url", "checksum_mode"]);
    expect(connectionFields(WEBDAV).map((x) => x.key)).toEqual(["url", "username", "password", "verify"]);
    expect(connectionFields(DISK)).toEqual([]);
  });

  it("falls back to endpoint, region and addressing when the server lists no fields", () => {
    const fields = connectionFields(flavor({ kind: "s3", flavor: "garage", defaults: { endpoint_url: null, region: "garage", addressing_style: "path" } }));
    expect(fields.map((x) => x.key)).toEqual(["endpoint_url", "region", "addressing_style"]);
    expect(fields[0].required).toBe(true);
  });

  it("starts the connection with the flavor's defaults", () => {
    const c = initialConnection(MINIO);
    expect(c.providerName).toBe("MinIO");
    expect(c.values).toEqual({ endpoint_url: "", region: "us-east-1", addressing_style: "path" });
    expect(initialConnection(WEBDAV).values.verify).toBe(false);
    expect(initialConnection(DISK).localFlavor).toBe("disk");
  });
});

describe("connection validation", () => {
  it("accepts https endpoints and plain http only for private networks", () => {
    expect(validateEndpoint("https://s3.example.com", false)).toBeNull();
    expect(validateEndpoint("", false)).toBeNull();
    expect(validateEndpoint("http://192.168.1.10:9000", false)).toMatch(/private network/);
    expect(validateEndpoint("http://192.168.1.10:9000", true)).toBeNull();
    expect(validateEndpoint("https://user:pass@s3.example.com", false)).toMatch(/user name and password/);
    expect(validateEndpoint("s3.example.com", false)).toMatch(/https:\/\//);
    expect(validateEndpoint("ftp://s3.example.com", true)).toMatch(/https:\/\//);
  });

  it("asks for Cloudflare's account ID unless an endpoint is given", () => {
    const base = filled(initialConnection(R2), {});
    expect(validateConnection(s3("r2"), base, R2).account_id).toBeDefined();
    expect(validateConnection(s3("r2"), { ...base, values: { ...base.values, account_id: "nope" } }, R2).account_id).toMatch(/32 characters/);
    expect(validateConnection(s3("r2"), { ...base, values: { ...base.values, account_id: "0123456789abcdef0123456789abcdef" } }, R2)).toEqual({});
    expect(validateConnection(s3("r2"), { ...base, values: { ...base.values, endpoint_url: "https://acc.r2.cloudflarestorage.com" } }, R2)).toEqual({});
  });

  it("checks each kind of credential", () => {
    const base = { ...initialConnection(AWS), values: { region: "eu-west-1", endpoint_url: "" } };
    expect(Object.keys(validateConnection(s3("aws"), base, AWS)).sort()).toEqual(["accessKeyId", "secretAccessKey"]);
    expect(Object.keys(validateConnection(s3("aws"), { ...base, credentialKind: "env", accessKeyEnv: "MY KEY", secretEnv: "S3_SECRET" }, AWS))).toEqual(["accessKeyEnv"]);
    expect(Object.keys(validateConnection(s3("aws"), { ...base, credentialKind: "file", accessKeyFile: "/run/secrets/a", secretFile: "relative" }, AWS))).toEqual(["secretFile"]);
  });

  it("checks the provider name, required fields, the certificate and the timeouts", () => {
    const draft = filled(initialConnection(MINIO), { providerName: " ", caCertificate: "not a cert", connectTimeoutS: 0, maxAttempts: Number.NaN });
    const errors = validateConnection(s3("minio"), draft, MINIO);
    expect(Object.keys(errors).sort()).toEqual(["caCertificate", "connectTimeoutS", "endpoint_url", "maxAttempts", "providerName"]);
  });

  it("asks for required module secrets", () => {
    const draft = { ...initialConnection(WEBDAV), values: { url: "https://dav.example.com", username: "", password: "", verify: true } };
    expect(validateConnection({ mode: "new", kind: "module", flavor: WEBDAV.flavor }, draft, WEBDAV)).toEqual({ password: "Enter the password." });
  });

  it("has nothing to check for this server or a saved provider", () => {
    expect(validateConnection({ mode: "new", kind: "local", flavor: "disk" }, initialConnection(DISK), DISK)).toEqual({});
    expect(validateConnection({ mode: "existing", provider: provider({ id: "p", kind: "s3", flavor: "aws" }) }, initialConnection(undefined), AWS)).toEqual({});
  });
});

describe("provider bodies", () => {
  it("Amazon S3: region as a column and a static credential without an empty session token", () => {
    const draft = filled(initialConnection(AWS), { values: { region: "eu-west-1", endpoint_url: "" } });
    const body = buildProviderIn(s3("aws"), draft, AWS);
    expect(body).toMatchObject({ name: "Amazon S3", kind: "s3", flavor: "aws", region: "eu-west-1", allow_private_network: false, connect_timeout_s: 5, read_timeout_s: 30, max_attempts: 3 });
    expect(body.endpoint_url).toBeUndefined();
    expect(body.credential).toEqual({ kind: "static", access_key_id: "AKIAEXAMPLE7QX2", secret_access_key: "s3cr3t/value" });
    expect(body.options).toBeUndefined();
  });

  it("Cloudflare R2: the endpoint comes from the account ID, which isn't sent on its own", () => {
    const draft = filled(initialConnection(R2), { values: { account_id: "0123456789ABCDEF0123456789abcdef", endpoint_url: "" } });
    const body = buildProviderIn(s3("r2"), draft, R2);
    expect(body.endpoint_url).toBe("https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com");
    expect(body.options).toBeUndefined();
  });

  it("MinIO on a private network: http endpoint, path addressing, a custom CA, environment credentials", () => {
    const draft: ConnectionDraft = {
      ...initialConnection(MINIO),
      values: { endpoint_url: " http://nas.local:9000 ", region: "", addressing_style: "path" },
      allowPrivateNetwork: true,
      caCertificate: "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n",
      credentialKind: "env",
      accessKeyEnv: "MINIO_KEY",
      secretEnv: "MINIO_SECRET",
    };
    const body = buildProviderIn(s3("minio"), draft, MINIO);
    expect(body).toMatchObject({ endpoint_url: "http://nas.local:9000", addressing_style: "path", allow_private_network: true, credential: { kind: "env", access_key_env: "MINIO_KEY", secret_env: "MINIO_SECRET" } });
    expect(body.region).toBeUndefined();
    expect(body.ca_certificate).toBe("-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----");
  });

  it("other S3 fields go into options; secret files are sent as paths", () => {
    const draft = { ...initialConnection(GENERIC), values: { endpoint_url: "https://s3.example.com", checksum_mode: "when_required" }, credentialKind: "file" as const, accessKeyFile: "/run/secrets/a", secretFile: "/run/secrets/b" };
    const body = buildProviderIn(s3("generic"), draft, GENERIC);
    expect(body.options).toEqual({ checksum_mode: "when_required" });
    expect(body.credential).toEqual({ kind: "file", access_key_file: "/run/secrets/a", secret_file: "/run/secrets/b" });
  });

  it("module adapters: secrets as the credential, the rest in options.config", () => {
    const draft = { ...initialConnection(WEBDAV), values: { url: "https://dav.example.com", username: "me", password: " pa ss ", verify: true } };
    const body = buildProviderIn(source("module", WEBDAV.flavor), draft, WEBDAV);
    expect(body.options).toEqual({ config: { url: "https://dav.example.com", username: "me", verify: true } });
    expect(body.credential).toEqual({ kind: "module", values: { password: " pa ss " } });
  });

  it("this server: no endpoint and no credential, named after the kind of share", () => {
    const body = buildProviderIn(source("local", "disk"), { ...initialConnection(DISK), localFlavor: "smb" }, DISK);
    expect(body).toMatchObject({ name: "SMB/CIFS share", kind: "local", flavor: "smb", credential: { kind: "none" } });
    expect(body.endpoint_url).toBeUndefined();
  });

  it("uses the built-in provider for disks, an existing share provider when there is one, and creates the rest", () => {
    const builtin = provider({ id: "builtin", kind: "local", flavor: "disk", builtin: true });
    const nfs = provider({ id: "nfs", kind: "local", flavor: "nfs" });
    const local: ProviderSource = { mode: "new", kind: "local", flavor: "disk" };
    expect(providerPlan(local, [nfs, builtin], initialConnection(DISK), DISK)).toEqual({ providerId: "builtin", create: null });
    expect(providerPlan(local, [nfs, builtin], { ...initialConnection(DISK), localFlavor: "nfs" }, DISK)).toEqual({ providerId: "nfs", create: null });
    expect(providerPlan(local, [builtin], { ...initialConnection(DISK), localFlavor: "smb" }, DISK).create).toMatchObject({ flavor: "smb" });
    expect(providerPlan({ mode: "existing", provider: nfs }, [], initialConnection(undefined), undefined)).toEqual({ providerId: "nfs", create: null });
    expect(providerPlan(s3("aws"), [builtin], filled(initialConnection(AWS), {}), AWS).create).toMatchObject({ kind: "s3", flavor: "aws" });
  });
});

describe("where", () => {
  it("normalizes prefixes", () => {
    expect(normalizePrefix("")).toBe("");
    expect(normalizePrefix("  /Music//Rock ")).toBe("Music/Rock/");
    expect(normalizePrefix("music/")).toBe("music/");
  });

  it("refuses unsafe prefixes, bucket names and paths", () => {
    expect(validatePrefix("music/2024")).toBeNull();
    expect(validatePrefix("a/../b")).toMatch(/“\.\.”/);
    expect(validatePrefix("a\\b")).toMatch(/backslashes/);
    expect(validatePrefix("a/b?c")).toMatch(/letters, digits/);
    expect(validateBucket("my-music")).toBeNull();
    expect(validateBucket("ab")).toMatch(/3–63/);
    expect(validateBucket("My_Music")).toMatch(/lowercase/);
    expect(validateBasePath("/data/nas")).toBeNull();
    expect(validateBasePath("data/nas")).toMatch(/starting with \//);
    expect(validateBasePath("/data/../etc")).toMatch(/“\.\.”/);
  });

  it("asks for what each kind needs", () => {
    const where = { ...initialWhere(), name: "Music" };
    expect(Object.keys(validateWhere(where, "s3"))).toEqual(["bucket"]);
    expect(Object.keys(validateWhere(where, "local"))).toEqual(["basePath"]);
    expect(validateWhere(where, "module")).toEqual({});
    expect(Object.keys(validateWhere({ ...where, name: "" }, "module"))).toEqual(["name"]);
  });
});

describe("options and location bodies", () => {
  it("offers only content each kind of location can hold, and says why the rest can't be chosen", () => {
    expect(routableContentTypes("s3")).not.toContain("transcode_cache");
    expect(routableContentTypes("local")).toContain("acquisition_temp");
    expect(routableContentTypes("s3")).toContain("audio_backups"); // Phase 36: backups of replaced audio
    for (const kind of ["s3", "local", "module"] as const) {
      expect(routableContentTypes(kind)).not.toContain("lyrics");
      expect(routableContentTypes(kind)).not.toContain("analysis");
    }
    expect(unroutableNotes("s3").join(" ")).toMatch(/fast disk on this server/);
    expect(unroutableNotes("local").join(" ")).not.toMatch(/fast disk/);
  });

  it("validates the options", () => {
    const o = initialOptions();
    expect(validateOptions(o, "s3")).toEqual({});
    const errors = validateOptions({ ...o, priority: -1, quotaGb: 0, acceptAll: false, mediaTypes: [], urlExpiryS: 10, maxConcurrency: 0, requestsPerSecond: 0, pricing: { ...o.pricing, currency: "dollars", per_gb_month: -1 } }, "s3");
    expect(Object.keys(errors).sort()).toEqual(["maxConcurrency", "mediaTypes", "pricing.currency", "pricing.per_gb_month", "priority", "quotaGb", "requestsPerSecond", "urlExpiryS"]);
    expect(validateOptions({ ...o, acceptAll: false, mediaTypes: ["transcode_cache"] }, "s3").mediaTypes).toMatch(/can’t be stored/);
  });

  it("prefills Wasabi's 90-day minimum and the server's link lifetime", () => {
    expect(initialOptions({ flavor: "wasabi" }).pricing.minimum_storage_days).toBe(90);
    expect(initialOptions({ flavor: "r2" }, 900).urlExpiryS).toBe(900);
  });

  it("builds an S3 location", () => {
    const where = { name: " Music on R2 ", bucket: " my-music ", prefix: "/library", basePath: "", purpose: "library" as const, mode: "read_only" as const };
    const options = { ...initialOptions(), quotaGb: 1.5, streamingMode: "direct" as const, storageClass: "STANDARD_IA", acceptAll: false, mediaTypes: ["audio" as const, "lossless" as const], pricing: { ...initialOptions().pricing, currency: "eur", per_gb_month: 0.015 }, thresholds: { monthly_cost_warning: 5, daily_egress_gb_limit: null, restrict_background: true } };
    expect(buildLocationIn(where, options, "s3", "p1")).toEqual({
      provider_id: "p1",
      name: "Music on R2",
      purpose: "library",
      mode: "read_only",
      bucket: "my-music",
      prefix: "library/",
      base_path: null,
      tier: "hot",
      priority: 100,
      quota_bytes: Math.round(1.5 * GIB),
      media_types: ["audio", "lossless"],
      storage_class: "STANDARD_IA",
      streaming_mode: "direct",
      url_expiry_s: 300,
      max_concurrency: 4,
      requests_per_second: null,
      cache_policy: "default",
      fetch_for_analysis: true,
      route_local: "allow",
      route_remote: "allow",
      pricing: { currency: "EUR", per_gb_month: 0.015 },
      thresholds: { restrict_background: true, monthly_cost_warning: 5 },
    });
  });

  it("builds a local location: a base path, no bucket, always streamed by Sonara", () => {
    const where = { ...initialWhere(), name: "NAS", basePath: "/data/nas/", prefix: "ignored/" };
    const body = buildLocationIn(where, { ...initialOptions(), streamingMode: "direct", storageClass: "GLACIER", quotaGb: Number.NaN }, "local", "builtin");
    expect(body).toMatchObject({ base_path: "/data/nas", bucket: null, prefix: "", streaming_mode: "proxied", storage_class: null, quota_bytes: null, media_types: [] });
  });

  it("offers direct streaming only where signed links exist", () => {
    expect(streamingChoices("s3", { presigned_urls: true }).every((c) => c.available)).toBe(true);
    expect(streamingChoices("s3", ["presigned_urls"]).every((c) => c.available)).toBe(true);
    const noPresign = streamingChoices("s3", { presigned_urls: false });
    expect(noPresign.filter((c) => c.available).map((c) => c.mode)).toEqual(["proxied"]);
    expect(streamingChoices("module", null)[1].reason).toMatch(/Module storage/);
    expect(streamingChoices("local", null)[1].reason).toMatch(/always streamed by Sonara/);
  });

  it("offers the cloud gateway on an existing S3 location only, available once it's set up", () => {
    expect(streamingChoices("s3", { presigned_urls: true }).map((c) => c.mode)).toEqual(["proxied", "direct", "auto"]);
    const notYet = streamingChoices("s3", { presigned_urls: true }, { configured: false }).find((c) => c.mode === "gateway");
    expect(notYet).toEqual({ mode: "gateway", available: false, reason: "Set up the cloud gateway below first." });
    const ready = streamingChoices("s3", { presigned_urls: false }, { configured: true }).find((c) => c.mode === "gateway");
    expect(ready?.available).toBe(true);
    expect(streamingChoices("local", null, { configured: true }).some((c) => c.mode === "gateway")).toBe(false);
  });
});

describe("wizard steps", () => {
  const where = { ...initialWhere(), name: "Music", bucket: "my-music" };
  const draft = filled(initialConnection(AWS), { values: { region: "eu-west-1", endpoint_url: "" } });
  const signature = testSignature(s3("aws"), draft, where);
  const gate = (over: Partial<WizardGate>): WizardGate => ({ source: s3("aws"), connectionErrors: {}, whereErrors: {}, optionsErrors: {}, test: null, signature, ...over });

  it("needs a choice, then valid fields", () => {
    expect(canContinue("provider", gate({ source: null })).ok).toBe(false);
    expect(canContinue("provider", gate({})).ok).toBe(true);
    expect(canContinue("connection", gate({ connectionErrors: { accessKeyId: "x" } })).ok).toBe(false);
    expect(canContinue("where", gate({ whereErrors: { bucket: "x" } })).reason).toBe("Fix the highlighted fields.");
    expect(canContinue("options", gate({})).ok).toBe(true);
  });

  it("can't go past the test without a passing test of exactly these details", () => {
    expect(canContinue("test", gate({})).reason).toBe("Run the connection test first.");
    expect(canContinue("test", gate({ test: { ok: false, signature } })).ok).toBe(false);
    expect(canContinue("test", gate({ test: { ok: true, signature } })).ok).toBe(true);
    const changed = testSignature(s3("aws"), { ...draft, secretAccessKey: "another" }, where);
    expect(changed).not.toBe(signature);
    expect(canContinue("test", gate({ test: { ok: true, signature }, signature: changed })).reason).toMatch(/changed/);
    // Options don't change what the test checked.
    expect(testSignature(s3("aws"), draft, { ...where })).toBe(signature);
    expect(testSignature(s3("aws"), draft, { ...where, prefix: "other/" })).not.toBe(signature);
  });

  it("can't enable before a passing test from the last day", () => {
    const now = new Date("2026-11-30T12:00:00Z");
    expect(canEnable({ enabled: false, last_test_ok: null, last_test_at: null }, now)).toEqual({ ok: false, reason: "Test the connection first." });
    expect(canEnable({ enabled: false, last_test_ok: false, last_test_at: "2026-11-30T11:00:00Z" }, now).reason).toMatch(/failed/);
    expect(canEnable({ enabled: false, last_test_ok: true, last_test_at: new Date(now.getTime() - ENABLE_WINDOW_MS - 1000).toISOString() }, now).reason).toMatch(/more than a day old/);
    expect(canEnable({ enabled: false, last_test_ok: true, last_test_at: "2026-11-30T11:00:00Z" }, now)).toEqual({ ok: true, reason: null });
    expect(canEnable({ enabled: true, last_test_ok: true, last_test_at: "2026-11-30T11:00:00Z" }, now).ok).toBe(false);
  });
});

describe("settings groups", () => {
  const storage: StorageSettings = {
    allow_private_endpoints: false,
    default_url_expiry_s: 300,
    health_check_interval_s: 300,
    failure_threshold: 3,
    circuit_base_s: 30,
    circuit_max_s: 900,
    staging_max_gb: 10,
    background_fetch_daily_gb: 50,
    default_scan_rps: 20,
    integrity_daily_sample: 50,
    verify_by_readback: true,
    remote_backups_include_secret_key: false,
  };
  const cache: StorageCacheSettings = { enabled: true, max_size_gb: 20, min_free_gb: 5, expiration_days: 30, eviction: "lru", cache_on_play: true, prefetch: true, prefetch_interval_minutes: 60, max_concurrent_downloads: 2, auto_cleanup: true, max_item_mb: 2048 };

  it("accepts the defaults", () => {
    expect(validateStorageSettings(storage)).toEqual({});
    expect(validateCacheSettings(cache)).toEqual({});
  });

  it("reports values out of range", () => {
    expect(Object.keys(validateStorageSettings({ ...storage, default_url_expiry_s: 5, circuit_max_s: 10, background_fetch_daily_gb: -1, staging_max_gb: Number.NaN })).sort()).toEqual([
      "background_fetch_daily_gb",
      "circuit_max_s",
      "default_url_expiry_s",
      "staging_max_gb",
    ]);
    expect(Object.keys(validateCacheSettings({ ...cache, max_size_gb: 0, expiration_days: -1, max_concurrent_downloads: 0 })).sort()).toEqual(["expiration_days", "max_concurrent_downloads", "max_size_gb"]);
  });
});
