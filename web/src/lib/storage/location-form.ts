/**
 * Sonara Storage settings: the "Add a storage location" wizard and the location and provider forms. Drafts, client-side
 * validation (the server stays authoritative), the request bodies for each provider type, and which wizard steps may
 * be left. Secrets live only in these in-memory drafts: they're never written to local storage.
 */
import type { FieldErrors } from "@/lib/utils/validation";
import type {
  AddressingStyle,
  CachePreference,
  CredentialIn,
  Flavor,
  FlavorField,
  LocalFlavor,
  LocationIn,
  LocationMode,
  LocationPurpose,
  Pricing,
  Provider,
  ProviderIn,
  RoutePreference,
  StorageCacheSettings,
  StorageContentType,
  StorageKind,
  StorageLocation,
  StorageSettings,
  StorageTier,
  StreamingMode,
  Thresholds,
} from "./types";

export const GIB = 1024 ** 3;
/** Enabling needs a successful test within this window (contract §6). */
export const ENABLE_WINDOW_MS = 24 * 60 * 60 * 1000;
export const URL_EXPIRY_MIN = 30;
export const URL_EXPIRY_MAX = 604_800;

// --- provider types -----------------------------------------------------------------------------------------------

export const S3_FLAVOR_ORDER = ["aws", "r2", "b2", "wasabi", "mega", "minio", "garage", "gcs", "generic"] as const;
export const LOCAL_FLAVORS: { value: LocalFlavor; label: string; description: string }[] = [
  { value: "disk", label: "A folder on this server", description: "A disk or folder the Sonara containers can reach." },
  { value: "smb", label: "SMB/CIFS share", description: "A Windows or NAS share mounted into the containers." },
  { value: "nfs", label: "NFS share", description: "An NFS export mounted into the containers." },
];

/** What the new location is stored with: a provider type to create, or a provider that already exists. */
export type ProviderSource = { mode: "new"; kind: StorageKind; flavor: string } | { mode: "existing"; provider: Provider };

export function sourceKind(source: ProviderSource): StorageKind {
  return source.mode === "new" ? source.kind : source.provider.kind;
}

export function sourceFlavor(source: ProviderSource): string {
  return source.mode === "new" ? source.flavor : source.provider.flavor;
}

/** The flavors for the first step: this server, the S3 services in a fixed order, then module adapters by name. */
export function groupFlavors(flavors: Flavor[]): { local: Flavor[]; s3: Flavor[]; module: Flavor[] } {
  const rank = (f: Flavor) => {
    const i = (S3_FLAVOR_ORDER as readonly string[]).indexOf(f.flavor);
    return i === -1 ? S3_FLAVOR_ORDER.length : i;
  };
  return {
    local: flavors.filter((f) => f.kind === "local"),
    s3: flavors.filter((f) => f.kind === "s3").sort((a, b) => rank(a) - rank(b) || a.label.localeCompare(b.label)),
    module: flavors.filter((f) => f.kind === "module").sort((a, b) => a.label.localeCompare(b.label)),
  };
}

/** The provider a local location of this flavor uses: the built-in "This server" for disks, an existing share provider otherwise. */
export function localProviderFor(providers: Provider[], flavor: LocalFlavor): Provider | null {
  const local = providers.filter((p) => p.kind === "local" && p.flavor === flavor);
  return local.find((p) => p.builtin) ?? local[0] ?? null;
}

export function localProviderName(flavor: LocalFlavor): string {
  return flavor === "smb" ? "SMB/CIFS share" : flavor === "nfs" ? "NFS share" : "This server";
}

// --- connection ---------------------------------------------------------------------------------------------------

/** Field keys that are credentials (asked for in the credentials part), not connection settings. */
const CREDENTIAL_KEYS = new Set(["access_key_id", "secret_access_key", "session_token", "access_key", "secret_key", "access_key_env", "secret_env", "access_key_file", "secret_file"]);
/** Field keys that belong to the location ("Where"), not the provider. */
const LOCATION_KEYS = new Set(["bucket", "prefix", "base_path"]);
/** Connection fields that are provider columns; other S3 fields go into `options`. */
const PROVIDER_COLUMNS = new Set(["endpoint_url", "region", "addressing_style"]);

export const ADDRESSING_OPTIONS: { value: AddressingStyle; label: string }[] = [
  { value: "auto", label: "Automatic" },
  { value: "path", label: "Path (https://endpoint/bucket)" },
  { value: "virtual", label: "Virtual-hosted (https://bucket.endpoint)" },
];

/** The connection form for a flavor: its `fields` without credentials and location parts (defaults when the server lists none). */
export function connectionFields(flavor: Flavor | undefined): FlavorField[] {
  if (!flavor || flavor.kind === "local") return [];
  if (flavor.kind === "module") return flavor.fields.filter((f) => !LOCATION_KEYS.has(f.key));
  const fields = flavor.fields.filter((f) => !CREDENTIAL_KEYS.has(f.key) && !LOCATION_KEYS.has(f.key));
  if (fields.length > 0) return fields;
  return [
    {
      key: "endpoint_url",
      label: "Endpoint",
      type: "string",
      required: !flavor.defaults.endpoint_url && flavor.flavor !== "aws",
      placeholder: flavor.defaults.endpoint_url ?? "https://s3.example.com",
      help: flavor.flavor === "aws" ? "Leave empty to use Amazon’s endpoint for the region." : null,
      options: null,
    },
    { key: "region", label: "Region", type: "string", required: flavor.flavor === "aws", placeholder: flavor.defaults.region ?? "us-east-1", help: null, options: null },
    { key: "addressing_style", label: "Addressing style", type: "select", required: false, placeholder: null, help: null, options: ADDRESSING_OPTIONS },
  ];
}

/** Secret fields of a module adapter (sent as the credential, never shown again). */
export function moduleSecretFields(flavor: Flavor | undefined): FlavorField[] {
  return flavor?.kind === "module" ? flavor.fields.filter((f) => f.type === "secret" && !LOCATION_KEYS.has(f.key)) : [];
}

export type S3CredentialKind = "static" | "env" | "file";

export interface ConnectionDraft {
  providerName: string;
  localFlavor: LocalFlavor;
  /** Connection fields by key (strings, or booleans for switches). */
  values: Record<string, string | boolean>;
  credentialKind: S3CredentialKind;
  accessKeyId: string;
  secretAccessKey: string;
  sessionToken: string;
  accessKeyEnv: string;
  secretEnv: string;
  accessKeyFile: string;
  secretFile: string;
  caCertificate: string;
  connectTimeoutS: number;
  readTimeoutS: number;
  maxAttempts: number;
  allowPrivateNetwork: boolean;
}

export function initialConnection(flavor: Flavor | undefined): ConnectionDraft {
  const values: Record<string, string | boolean> = {};
  for (const field of connectionFields(flavor)) {
    const fallback = flavor?.defaults[field.key as keyof Flavor["defaults"]];
    if (field.type === "boolean") values[field.key] = false;
    else if (field.key === "addressing_style") values[field.key] = flavor?.defaults.addressing_style ?? "auto";
    else if (field.type === "select" && field.options?.length) values[field.key] = typeof fallback === "string" ? fallback : field.required ? field.options[0].value : "";
    else values[field.key] = typeof fallback === "string" ? fallback : "";
  }
  return {
    providerName: flavor && flavor.kind !== "local" ? flavor.label : "",
    localFlavor: flavor?.kind === "local" && ["disk", "smb", "nfs"].includes(flavor.flavor) ? (flavor.flavor as LocalFlavor) : "disk",
    values,
    credentialKind: "static",
    accessKeyId: "",
    secretAccessKey: "",
    sessionToken: "",
    accessKeyEnv: "",
    secretEnv: "",
    accessKeyFile: "",
    secretFile: "",
    caCertificate: "",
    connectTimeoutS: 5,
    readTimeoutS: 30,
    maxAttempts: 3,
    allowPrivateNetwork: false,
  };
}

/** An endpoint address: https, or plain http only for private-network providers; no user name or password in it. */
export function validateEndpoint(raw: string, allowPrivate: boolean): string | null {
  const value = raw.trim();
  if (!value) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return "Enter the full address, starting with https://.";
  }
  if (url.protocol === "http:") {
    return allowPrivate ? null : "Plain http works only for providers on your private network. Use https, or allow private network access under Advanced.";
  }
  if (url.protocol !== "https:") return "Enter the full address, starting with https://.";
  if (url.username || url.password) return "Leave the user name and password out of the address; enter the keys under Credentials.";
  if (!url.hostname) return "Enter the full address, starting with https://.";
  return null;
}

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

function text(values: Record<string, string | boolean>, key: string): string {
  const v = values[key];
  return typeof v === "string" ? v.trim() : "";
}

export function validateConnection(source: ProviderSource | null, draft: ConnectionDraft, flavor: Flavor | undefined): FieldErrors {
  const errors: FieldErrors = {};
  if (!source || source.mode === "existing" || source.kind === "local") return errors;
  const name = draft.providerName.trim();
  if (!name) errors.providerName = "Give the provider a name, for example “Backblaze (music)”.";
  else if (name.length > 100) errors.providerName = "Use at most 100 characters.";

  for (const field of connectionFields(flavor)) {
    if (field.type === "boolean") continue;
    const value = text(draft.values, field.key);
    const secret = field.type === "secret";
    if (secret) {
      if (field.required && !value) errors[field.key] = `Enter the ${field.label.toLowerCase()}.`;
      continue;
    }
    if (field.required && !value && !(source.flavor === "r2" && field.key === "account_id" && text(draft.values, "endpoint_url"))) {
      errors[field.key] = `Enter the ${field.label.toLowerCase()}.`;
      continue;
    }
    if (!value) continue;
    if (field.type === "number" && !Number.isFinite(Number(value))) errors[field.key] = "Enter a number.";
    if (field.key === "endpoint_url") {
      const problem = validateEndpoint(value, draft.allowPrivateNetwork);
      if (problem) errors[field.key] = problem;
    }
    if (field.key === "account_id" && source.flavor === "r2" && !/^[a-f0-9]{32}$/i.test(value)) {
      errors[field.key] = "A Cloudflare account ID is 32 characters: digits and the letters a–f. It’s in the R2 overview in the Cloudflare dashboard.";
    }
  }
  if (source.flavor === "r2" && !text(draft.values, "endpoint_url") && !text(draft.values, "account_id") && !errors.account_id && "account_id" in draft.values) {
    errors.account_id = "Enter your Cloudflare account ID.";
  }

  if (source.kind === "s3") {
    if (draft.credentialKind === "static") {
      if (!draft.accessKeyId.trim()) errors.accessKeyId = "Enter the access key ID.";
      if (!draft.secretAccessKey) errors.secretAccessKey = "Enter the secret access key.";
    } else if (draft.credentialKind === "env") {
      if (!ENV_NAME.test(draft.accessKeyEnv.trim())) errors.accessKeyEnv = "Enter the name of an environment variable, such as SONARA_S3_ACCESS_KEY.";
      if (!ENV_NAME.test(draft.secretEnv.trim())) errors.secretEnv = "Enter the name of an environment variable, such as SONARA_S3_SECRET_KEY.";
    } else {
      if (!draft.accessKeyFile.trim().startsWith("/")) errors.accessKeyFile = "Enter the full path of the file, such as /run/secrets/s3_access_key.";
      if (!draft.secretFile.trim().startsWith("/")) errors.secretFile = "Enter the full path of the file, such as /run/secrets/s3_secret_key.";
    }
  }

  const ca = draft.caCertificate.trim();
  if (ca && !(ca.includes("-----BEGIN CERTIFICATE-----") && ca.includes("-----END CERTIFICATE-----"))) {
    errors.caCertificate = "Paste the certificate in PEM format, from -----BEGIN CERTIFICATE----- to -----END CERTIFICATE-----.";
  }
  if (!Number.isInteger(draft.connectTimeoutS) || draft.connectTimeoutS < 1 || draft.connectTimeoutS > 300) errors.connectTimeoutS = "Use 1–300 seconds.";
  if (!Number.isInteger(draft.readTimeoutS) || draft.readTimeoutS < 1 || draft.readTimeoutS > 3600) errors.readTimeoutS = "Use 1–3600 seconds.";
  if (!Number.isInteger(draft.maxAttempts) || draft.maxAttempts < 1 || draft.maxAttempts > 20) errors.maxAttempts = "Use 1–20 attempts.";
  return errors;
}

/** The credential part of a new S3 provider (or a new credential for rotation). */
export function buildS3Credential(draft: Pick<ConnectionDraft, "credentialKind" | "accessKeyId" | "secretAccessKey" | "sessionToken" | "accessKeyEnv" | "secretEnv" | "accessKeyFile" | "secretFile">, label?: string): CredentialIn {
  const withLabel = label?.trim() ? { label: label.trim() } : {};
  if (draft.credentialKind === "env") return { kind: "env", access_key_env: draft.accessKeyEnv.trim(), secret_env: draft.secretEnv.trim(), ...withLabel };
  if (draft.credentialKind === "file") return { kind: "file", access_key_file: draft.accessKeyFile.trim(), secret_file: draft.secretFile.trim(), ...withLabel };
  return {
    kind: "static",
    access_key_id: draft.accessKeyId.trim(),
    secret_access_key: draft.secretAccessKey,
    ...(draft.sessionToken.trim() ? { session_token: draft.sessionToken.trim() } : {}),
    ...withLabel,
  };
}

function fieldValue(field: FlavorField, raw: string | boolean | undefined): unknown {
  if (field.type === "boolean") return raw === true;
  const value = typeof raw === "string" ? raw.trim() : "";
  if (!value) return undefined;
  if (field.type === "number") return Number(value);
  return field.type === "secret" ? raw : value;
}

/**
 * The body that creates a provider (or describes one for an unsaved test):
 * - S3: endpoint, region and addressing as columns, other fields in `options`, the credential as chosen. Cloudflare R2's
 *   endpoint comes from the account ID when no endpoint is given.
 * - Modules: secret fields as the credential's `values`, the rest in `options.config`.
 * - This server: no endpoint and no credential.
 */
export function buildProviderIn(source: { kind: StorageKind; flavor: string }, draft: ConnectionDraft, flavor: Flavor | undefined): ProviderIn {
  const advanced = {
    connect_timeout_s: draft.connectTimeoutS,
    read_timeout_s: draft.readTimeoutS,
    max_attempts: draft.maxAttempts,
  };
  if (source.kind === "local") {
    return { name: localProviderName(draft.localFlavor), kind: "local", flavor: draft.localFlavor, ...advanced, credential: { kind: "none" } };
  }
  const body: ProviderIn = {
    name: draft.providerName.trim(),
    kind: source.kind,
    flavor: source.flavor,
    allow_private_network: draft.allowPrivateNetwork,
    ...advanced,
  };
  const ca = draft.caCertificate.trim();
  if (ca) body.ca_certificate = ca;
  const fields = connectionFields(flavor);

  if (source.kind === "module") {
    const config: Record<string, unknown> = {};
    const secrets: Record<string, unknown> = {};
    for (const field of fields) {
      const value = fieldValue(field, draft.values[field.key]);
      if (value === undefined) continue;
      (field.type === "secret" ? secrets : config)[field.key] = value;
    }
    body.options = { config };
    body.credential = { kind: "module", values: secrets };
    return body;
  }

  const options: Record<string, unknown> = {};
  for (const field of fields) {
    const value = fieldValue(field, draft.values[field.key]);
    if (value === undefined) continue;
    if (field.key === "endpoint_url") body.endpoint_url = String(value);
    else if (field.key === "region") body.region = String(value);
    else if (field.key === "addressing_style") body.addressing_style = value as AddressingStyle;
    else if (field.key !== "account_id" && !PROVIDER_COLUMNS.has(field.key)) options[field.key] = value;
  }
  const accountId = text(draft.values, "account_id");
  if (source.flavor === "r2" && !body.endpoint_url && accountId) body.endpoint_url = `https://${accountId.toLowerCase()}.r2.cloudflarestorage.com`;
  if (Object.keys(options).length > 0) body.options = options;
  body.credential = buildS3Credential(draft);
  return body;
}

// --- where --------------------------------------------------------------------------------------------------------

export interface WhereDraft {
  name: string;
  bucket: string;
  prefix: string;
  basePath: string;
  purpose: LocationPurpose;
  mode: LocationMode;
}

export function initialWhere(): WhereDraft {
  return { name: "", bucket: "", prefix: "", basePath: "", purpose: "library", mode: "read_only" };
}

/** "/Music//Rock" → "Music/Rock/": no leading slash, single slashes, a trailing slash when not empty. */
export function normalizePrefix(raw: string): string {
  const trimmed = raw.trim().replace(/\/{2,}/g, "/").replace(/^\/+/, "");
  if (!trimmed) return "";
  return trimmed.endsWith("/") ? trimmed : `${trimmed}/`;
}

export function validatePrefix(raw: string): string | null {
  const prefix = normalizePrefix(raw);
  if (!prefix) return null;
  if (prefix.length > 512) return "Use at most 512 characters.";
  if (/[\\\u0000-\u001f\u007f]/.test(prefix)) return "Use forward slashes between folders, without backslashes or control characters.";
  if (prefix.split("/").some((part) => part === "." || part === "..")) return "Leave out “.” and “..” folders.";
  if (!/^[\p{L}\p{N} _.\-/()!*'&+,=@~]+$/u.test(prefix)) return "Use letters, digits, spaces and - _ . ( ) ! * ' & + , = @ ~ only.";
  return null;
}

export function validateBucket(raw: string): string | null {
  const bucket = raw.trim();
  if (!bucket) return "Enter the bucket name.";
  if (bucket.length < 3 || bucket.length > 63) return "Bucket names are 3–63 characters.";
  if (!/^[a-z0-9][a-z0-9._-]*[a-z0-9]$/.test(bucket)) return "Bucket names use lowercase letters, digits, dots and hyphens, and start and end with a letter or digit.";
  return null;
}

export function validateBasePath(raw: string): string | null {
  const path = raw.trim();
  if (!path) return "Choose the folder.";
  if (!path.startsWith("/")) return "Enter the full path, starting with /.";
  if (path.split("/").some((part) => part === "..")) return "Leave out “..” in the path.";
  return null;
}

export function validateWhere(where: WhereDraft, kind: StorageKind): FieldErrors {
  const errors: FieldErrors = {};
  const name = where.name.trim();
  if (!name) errors.name = "Give the location a name, for example “Music on R2”.";
  else if (name.length > 100) errors.name = "Use at most 100 characters.";
  if (kind === "s3") {
    const bucket = validateBucket(where.bucket);
    if (bucket) errors.bucket = bucket;
  }
  if (kind === "local") {
    const base = validateBasePath(where.basePath);
    if (base) errors.basePath = base;
  } else {
    const prefix = validatePrefix(where.prefix);
    if (prefix) errors.prefix = prefix;
  }
  return errors;
}

// --- options ------------------------------------------------------------------------------------------------------

/** Content types a location can hold (contract §10). The rest are explained, never offered. */
const ROUTABLE_ANYWHERE: StorageContentType[] = ["audio", "lossless", "archived", "video", "album_artwork", "artist_artwork", "backups", "audio_backups"];
const LOCAL_ONLY: StorageContentType[] = ["acquisition_temp", "transcode_cache"];

export function routableContentTypes(kind: StorageKind): StorageContentType[] {
  return kind === "local" ? [...ROUTABLE_ANYWHERE, ...LOCAL_ONLY] : [...ROUTABLE_ANYWHERE];
}

/** Why the remaining content types can't be chosen for a location of this kind. */
export function unroutableNotes(kind: StorageKind): string[] {
  const notes = [
    "Lyrics files always stay next to their audio.",
    "Audio analysis data, waveforms and module assets are kept in Sonara’s database, not in storage locations.",
  ];
  if (kind !== "local") notes.push("Temporary acquisitions and the transcoding cache need fast disk on this server, so only locations on this server can hold them.");
  return notes;
}

export interface OptionsDraft {
  tier: StorageTier;
  priority: number;
  /** In GB (1 GB = 1024³ bytes); null means no quota. */
  quotaGb: number | null;
  acceptAll: boolean;
  mediaTypes: StorageContentType[];
  storageClass: string | null;
  streamingMode: StreamingMode;
  urlExpiryS: number;
  maxConcurrency: number;
  requestsPerSecond: number | null;
  cachePolicy: CachePreference;
  fetchForAnalysis: boolean;
  /** Phase 34: routing preferences for local and remote clients. */
  routeLocal: RoutePreference;
  routeRemote: RoutePreference;
  /** The location's own prices (they override its provider's profile); `extra` keeps keys this form doesn't edit. */
  pricing: { currency: string; per_gb_month: number | null; per_gb_egress: number | null; per_gb_ingress: number | null; per_1k_class_a: number | null; per_1k_class_b: number | null; minimum_storage_days: number | null; extra?: Pricing };
  thresholds: { monthly_cost_warning: number | null; daily_egress_gb_limit: number | null; restrict_background: boolean; count_estimated?: boolean };
}

/**
 * The keys the location form edits; anything else in a location's prices is kept as it is. `valid_from` and `history`
 * aren't sent back: the server keeps the prices before for the days before.
 */
const FORM_PRICING_KEYS = new Set(["valid_from", "history", "currency", "per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "minimum_storage_days"]);

export function initialOptions(flavor?: Pick<Flavor, "flavor"> | null, defaultUrlExpiry = 300): OptionsDraft {
  return {
    tier: "hot",
    priority: 100,
    quotaGb: null,
    acceptAll: true,
    mediaTypes: [],
    storageClass: null,
    streamingMode: "proxied",
    urlExpiryS: defaultUrlExpiry,
    maxConcurrency: 4,
    requestsPerSecond: null,
    cachePolicy: "default",
    fetchForAnalysis: true,
    routeLocal: "allow",
    routeRemote: "allow",
    pricing: {
      currency: "USD",
      per_gb_month: null,
      per_gb_egress: null,
      per_gb_ingress: null,
      per_1k_class_a: null,
      per_1k_class_b: null,
      // Wasabi charges every object for at least 90 days.
      minimum_storage_days: flavor?.flavor === "wasabi" ? 90 : null,
    },
    thresholds: { monthly_cost_warning: null, daily_egress_gb_limit: null, restrict_background: false },
  };
}

const num = (v: number | null | undefined): number | null => (v == null || !Number.isFinite(v) ? null : v);

export function optionsFromLocation(location: StorageLocation): OptionsDraft {
  const p: Pricing = location.pricing ?? {};
  const t: Thresholds = location.thresholds ?? {};
  return {
    tier: location.tier,
    priority: location.priority,
    quotaGb: location.quota_bytes ? Math.round((location.quota_bytes / GIB) * 100) / 100 : null,
    acceptAll: location.media_types.length === 0,
    mediaTypes: [...location.media_types],
    storageClass: location.storage_class,
    streamingMode: location.streaming_mode,
    urlExpiryS: location.url_expiry_s,
    maxConcurrency: location.max_concurrency,
    requestsPerSecond: location.requests_per_second,
    cachePolicy: location.cache_policy,
    fetchForAnalysis: location.fetch_for_analysis,
    routeLocal: location.route_local ?? "allow",
    routeRemote: location.route_remote ?? "allow",
    pricing: {
      currency: p.currency ?? "USD",
      per_gb_month: num(p.per_gb_month),
      per_gb_egress: num(p.per_gb_egress),
      per_gb_ingress: num(p.per_gb_ingress),
      per_1k_class_a: num(p.per_1k_class_a),
      per_1k_class_b: num(p.per_1k_class_b),
      minimum_storage_days: num(p.minimum_storage_days),
      extra: Object.fromEntries(Object.entries(p).filter(([k]) => !FORM_PRICING_KEYS.has(k))) as Pricing,
    },
    thresholds: {
      monthly_cost_warning: num(t.monthly_cost_warning),
      daily_egress_gb_limit: num(t.daily_egress_gb_limit),
      restrict_background: Boolean(t.restrict_background),
      count_estimated: Boolean(t.count_estimated),
    },
  };
}

/** Optional numbers: empty (NaN) and null both mean "not set". */
const optional = (v: number | null): number | null => (v == null || Number.isNaN(v) ? null : v);

export function validateOptions(options: OptionsDraft, kind: StorageKind): FieldErrors {
  const errors: FieldErrors = {};
  if (!Number.isInteger(options.priority) || options.priority < 0 || options.priority > 10_000) errors.priority = "Use a whole number from 0 to 10,000.";
  const quota = optional(options.quotaGb);
  if (quota !== null && !(quota > 0)) errors.quotaGb = "Enter a size above 0, or leave it empty for no quota.";
  if (!options.acceptAll && options.mediaTypes.length === 0) errors.mediaTypes = "Choose at least one kind of content, or accept everything.";
  const allowed = new Set(routableContentTypes(kind));
  if (!options.acceptAll && options.mediaTypes.some((t) => !allowed.has(t))) errors.mediaTypes = "Some of the chosen content can’t be stored on this kind of location.";
  if (!Number.isInteger(options.urlExpiryS) || options.urlExpiryS < URL_EXPIRY_MIN || options.urlExpiryS > URL_EXPIRY_MAX) {
    errors.urlExpiryS = `Use ${URL_EXPIRY_MIN.toLocaleString("en-US")}–${URL_EXPIRY_MAX.toLocaleString("en-US")} seconds (7 days).`;
  }
  if (!Number.isInteger(options.maxConcurrency) || options.maxConcurrency < 1 || options.maxConcurrency > 64) errors.maxConcurrency = "Use 1–64.";
  const rps = optional(options.requestsPerSecond);
  if (rps !== null && !(rps > 0)) errors.requestsPerSecond = "Enter a number above 0, or leave it empty for no limit.";
  const currency = options.pricing.currency.trim();
  if (currency && !/^[A-Za-z]{3}$/.test(currency)) errors["pricing.currency"] = "Use a three-letter currency code, such as USD or EUR.";
  for (const key of ["per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "minimum_storage_days"] as const) {
    const v = optional(options.pricing[key]);
    if (v !== null && v < 0) errors[`pricing.${key}`] = "Use 0 or more.";
  }
  for (const key of ["monthly_cost_warning", "daily_egress_gb_limit"] as const) {
    const v = optional(options.thresholds[key]);
    if (v !== null && v < 0) errors[`thresholds.${key}`] = "Use 0 or more.";
  }
  return errors;
}

/**
 * Streaming choices for a location: direct needs signed links, which this server and module adapters don't have.
 * `gateway` (an existing S3 location's Streaming tab only) adds the cloud gateway, available once it's set up.
 */
export function streamingChoices(
  kind: StorageKind,
  capabilities: { presigned_urls?: boolean } | readonly string[] | null | undefined,
  gateway?: { configured: boolean },
): { mode: StreamingMode; available: boolean; reason: string | null }[] {
  const presign = Array.isArray(capabilities) ? capabilities.includes("presigned_urls") : Boolean((capabilities as { presigned_urls?: boolean } | null | undefined)?.presigned_urls);
  const reason =
    kind === "local"
      ? "Files on this server are always streamed by Sonara."
      : kind === "module"
        ? "Module storage is always streamed through Sonara: module adapters can’t make signed links."
        : presign
          ? null
          : "This provider doesn’t make signed links, so it streams through Sonara.";
  const choices: { mode: StreamingMode; available: boolean; reason: string | null }[] = (["proxied", "direct", "auto"] as const).map((mode) => ({
    mode,
    available: mode === "proxied" || reason === null,
    reason: mode === "proxied" ? null : reason,
  }));
  if (gateway && kind === "s3") {
    choices.push({ mode: "gateway", available: gateway.configured, reason: gateway.configured ? null : "Set up the cloud gateway below first." });
  }
  return choices;
}

function cleanPricing(p: OptionsDraft["pricing"]): Pricing {
  const out: Pricing = { ...(p.extra ?? {}) };
  const currency = p.currency.trim().toUpperCase();
  if (currency) out.currency = currency;
  for (const key of ["per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "minimum_storage_days"] as const) {
    const v = optional(p[key]);
    if (v !== null) out[key] = v;
  }
  return out;
}

function cleanThresholds(t: OptionsDraft["thresholds"]): Thresholds {
  const out: Thresholds = { restrict_background: t.restrict_background };
  const warn = optional(t.monthly_cost_warning);
  const egress = optional(t.daily_egress_gb_limit);
  if (warn !== null) out.monthly_cost_warning = warn;
  if (egress !== null) out.daily_egress_gb_limit = egress;
  if (t.count_estimated) out.count_estimated = true;
  return out;
}

/** The options part of a location body (shared by create and update). */
export function buildOptionsBody(options: OptionsDraft, kind: StorageKind): Omit<LocationIn, "provider_id" | "name"> {
  const quota = optional(options.quotaGb);
  const rps = optional(options.requestsPerSecond);
  const allowed = new Set(routableContentTypes(kind));
  return {
    tier: options.tier,
    priority: options.priority,
    quota_bytes: quota === null ? null : Math.round(quota * GIB),
    media_types: options.acceptAll ? [] : options.mediaTypes.filter((t) => allowed.has(t)),
    storage_class: kind === "s3" ? options.storageClass : null,
    streaming_mode: kind === "s3" ? options.streamingMode : "proxied",
    url_expiry_s: options.urlExpiryS,
    max_concurrency: options.maxConcurrency,
    requests_per_second: rps,
    cache_policy: options.cachePolicy,
    fetch_for_analysis: options.fetchForAnalysis,
    route_local: options.routeLocal,
    route_remote: options.routeRemote,
    pricing: cleanPricing(options.pricing),
    thresholds: cleanThresholds(options.thresholds),
  };
}

/** The "where" part of a location body: bucket and prefix for S3, the base path here, a prefix for modules. */
export function buildWhereBody(where: WhereDraft, kind: StorageKind): Pick<LocationIn, "name" | "purpose" | "mode" | "bucket" | "prefix" | "base_path"> {
  return {
    name: where.name.trim(),
    purpose: where.purpose,
    mode: where.mode,
    bucket: kind === "s3" ? where.bucket.trim() : null,
    prefix: kind === "local" ? "" : normalizePrefix(where.prefix),
    base_path: kind === "local" ? where.basePath.trim().replace(/\/+$/, "") || "/" : null,
  };
}

export function buildLocationIn(where: WhereDraft, options: OptionsDraft, kind: StorageKind, providerId: string): LocationIn {
  return { provider_id: providerId, ...buildWhereBody(where, kind), ...buildOptionsBody(options, kind) };
}

// --- the wizard ---------------------------------------------------------------------------------------------------

export const WIZARD_STEPS = [
  { id: "provider", label: "Provider" },
  { id: "connection", label: "Connection" },
  { id: "where", label: "Where" },
  { id: "test", label: "Test" },
  { id: "options", label: "Options" },
  { id: "save", label: "Save" },
] as const;

export type WizardStep = (typeof WIZARD_STEPS)[number]["id"];

/** Everything a connection test depends on; a passing test counts only while this stays the same. Kept in memory only. */
export function testSignature(source: ProviderSource | null, connection: ConnectionDraft, where: WhereDraft): string {
  if (!source) return "";
  const kind = sourceKind(source);
  const provider = source.mode === "existing" ? { id: source.provider.id } : { kind, flavor: source.flavor, connection: kind === "local" ? { flavor: connection.localFlavor } : connection };
  return JSON.stringify({ provider, where: buildWhereBody(where, kind) });
}

export interface WizardGate {
  source: ProviderSource | null;
  connectionErrors: FieldErrors;
  whereErrors: FieldErrors;
  optionsErrors: FieldErrors;
  /** The last test and the signature it ran with. */
  test: { ok: boolean; signature: string } | null;
  signature: string;
}

/** Whether the person may go on from a step, and why not. */
export function canContinue(step: WizardStep, gate: WizardGate): { ok: boolean; reason: string | null } {
  const no = (reason: string) => ({ ok: false, reason });
  const errorsLeft = (errors: FieldErrors) => Object.keys(errors).length > 0;
  switch (step) {
    case "provider":
      return gate.source ? { ok: true, reason: null } : no("Choose where the files are stored.");
    case "connection":
      if (!gate.source) return no("Choose where the files are stored.");
      return errorsLeft(gate.connectionErrors) ? no("Fix the highlighted fields.") : { ok: true, reason: null };
    case "where":
      return errorsLeft(gate.whereErrors) ? no("Fix the highlighted fields.") : { ok: true, reason: null };
    case "test":
      if (!gate.test) return no("Run the connection test first.");
      if (gate.test.signature !== gate.signature) return no("The connection changed since the last test. Test it again.");
      return gate.test.ok ? { ok: true, reason: null } : no("The test failed. Fix the problem and test again.");
    case "options":
      return errorsLeft(gate.optionsErrors) ? no("Fix the highlighted fields.") : { ok: true, reason: null };
    case "save":
      return { ok: false, reason: null };
  }
}

/** Enabling needs a successful test of the saved location within the last 24 hours (the server checks it too). */
export function canEnable(location: Pick<StorageLocation, "enabled" | "last_test_ok" | "last_test_at">, now: Date = new Date()): { ok: boolean; reason: string | null } {
  if (location.enabled) return { ok: false, reason: "It’s already enabled." };
  if (!location.last_test_at || location.last_test_ok == null) return { ok: false, reason: "Test the connection first." };
  if (!location.last_test_ok) return { ok: false, reason: "The last test failed. Fix the problem and test again." };
  const at = new Date(location.last_test_at).getTime();
  if (!Number.isFinite(at) || now.getTime() - at > ENABLE_WINDOW_MS) return { ok: false, reason: "The last successful test is more than a day old. Test the connection again." };
  return { ok: true, reason: null };
}

/** Which provider a new location uses when saved, and whether it has to be created first. */
export function providerPlan(
  source: ProviderSource,
  providers: Provider[],
  connection: ConnectionDraft,
  flavor: Flavor | undefined,
): { providerId: string; create: null } | { providerId: null; create: ProviderIn } {
  if (source.mode === "existing") return { providerId: source.provider.id, create: null };
  if (source.kind === "local") {
    const existing = localProviderFor(providers, connection.localFlavor);
    if (existing) return { providerId: existing.id, create: null };
  }
  return { providerId: null, create: buildProviderIn(source, connection, flavor) };
}

// --- settings groups ----------------------------------------------------------------------------------------------

function wholeIn(errors: FieldErrors, key: string, value: number, min: number, max: number, unit = "") {
  if (!Number.isInteger(value) || value < min || value > max) errors[key] = `Use a whole number from ${min.toLocaleString("en-US")} to ${max.toLocaleString("en-US")}${unit}.`;
}

/** The `storage` settings group (contract §14); the server checks the same and more. */
export function validateStorageSettings(v: StorageSettings): FieldErrors {
  const errors: FieldErrors = {};
  wholeIn(errors, "default_url_expiry_s", v.default_url_expiry_s, URL_EXPIRY_MIN, URL_EXPIRY_MAX, " seconds");
  wholeIn(errors, "health_check_interval_s", v.health_check_interval_s, 30, 86_400, " seconds");
  wholeIn(errors, "failure_threshold", v.failure_threshold, 1, 100);
  wholeIn(errors, "circuit_base_s", v.circuit_base_s, 1, 86_400, " seconds");
  wholeIn(errors, "circuit_max_s", v.circuit_max_s, 1, 86_400, " seconds");
  if (!errors.circuit_base_s && !errors.circuit_max_s && v.circuit_max_s < v.circuit_base_s) errors.circuit_max_s = "The longest wait can’t be shorter than the first.";
  if (!Number.isFinite(v.staging_max_gb) || v.staging_max_gb <= 0) errors.staging_max_gb = "Enter a size above 0.";
  if (!Number.isFinite(v.background_fetch_daily_gb) || v.background_fetch_daily_gb < 0) errors.background_fetch_daily_gb = "Use 0 (no limit) or more.";
  if (!Number.isFinite(v.default_scan_rps) || v.default_scan_rps <= 0) errors.default_scan_rps = "Enter a number above 0.";
  wholeIn(errors, "integrity_daily_sample", v.integrity_daily_sample, 0, 100_000);
  return errors;
}

/** The `storage_cache` settings group (contract §8). */
export function validateCacheSettings(v: StorageCacheSettings): FieldErrors {
  const errors: FieldErrors = {};
  if (!Number.isFinite(v.max_size_gb) || v.max_size_gb <= 0) errors.max_size_gb = "Enter a size above 0.";
  if (!Number.isFinite(v.min_free_gb) || v.min_free_gb < 0) errors.min_free_gb = "Use 0 or more.";
  wholeIn(errors, "expiration_days", v.expiration_days, 0, 3650, " days");
  wholeIn(errors, "prefetch_interval_minutes", v.prefetch_interval_minutes, 5, 10_080, " minutes");
  wholeIn(errors, "max_concurrent_downloads", v.max_concurrent_downloads, 1, 32);
  wholeIn(errors, "max_item_mb", v.max_item_mb, 1, 1_048_576, " MB");
  return errors;
}
