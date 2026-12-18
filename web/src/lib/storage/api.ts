/** Sonara Storage (Phase 31): the `/api/v1/storage` client, the storage parts of other APIs, and query keys. */
import { api } from "@/lib/api/client";
import type { LibraryRoot, UUID } from "@/lib/api/types";
import type {
  BilledCharge,
  BackgroundStatus,
  BrowsePage,
  BudgetOverview,
  BudgetSettings,
  CacheEntry,
  CachePolicy,
  CachePolicyIn,
  CacheSummary,
  Credential,
  CredentialIn,
  EnforcementEntry,
  Flavor,
  HealthRecord,
  IntegrityCheck,
  IntegrityResult,
  IntegritySummary,
  JobItem,
  JobItemState,
  JobState,
  LocationIn,
  LocationPatch,
  LocationPurpose,
  MediaPin,
  MigrationIn,
  MigrationJob,
  FormulaHelp,
  PricingPreset,
  Provider,
  ProviderIn,
  ReplicationIn,
  ReplicationJob,
  ReportIn,
  RoutingRule,
  RoutingRuleIn,
  RuleField,
  RulePreview,
  Selection,
  StorageLocation,
  StorageReportFile,
  TestReport,
  TransferKind,
  TrackStorage,
  UsagePeriod,
  UsageReport,
  NetworkInfo,
  VariantsOverview,
} from "./types";

const enc = encodeURIComponent;
const base = "/storage";

interface Items<T> {
  items: T[];
}

interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export const storageApi = {
  flavors: () => api.get<Items<Flavor>>(`${base}/flavors`),

  // providers and credentials
  providers: () => api.get<Items<Provider>>(`${base}/providers`),
  provider: (id: UUID) => api.get<Provider>(`${base}/providers/${enc(id)}`),
  createProvider: (body: ProviderIn) => api.post<Provider>(`${base}/providers`, body),
  updateProvider: (id: UUID, body: Partial<Omit<ProviderIn, "credential" | "kind" | "flavor">>) =>
    api.patch<Provider>(`${base}/providers/${enc(id)}`, body),
  deleteProvider: (id: UUID) => api.delete<void>(`${base}/providers/${enc(id)}`),
  addCredential: (id: UUID, body: CredentialIn) => api.post<Credential>(`${base}/providers/${enc(id)}/credentials`, body),
  testCredential: (id: UUID, credentialId: UUID) =>
    api.post<TestReport>(`${base}/providers/${enc(id)}/credentials/${enc(credentialId)}/test`),
  activateCredential: (id: UUID, credentialId: UUID) =>
    api.post<Provider>(`${base}/providers/${enc(id)}/credentials/${enc(credentialId)}/activate`),
  deleteCredential: (id: UUID, credentialId: UUID) =>
    api.delete<void>(`${base}/providers/${enc(id)}/credentials/${enc(credentialId)}`),
  buckets: (id: UUID) => api.get<Items<{ name: string; created_at: string | null }>>(`${base}/providers/${enc(id)}/buckets`),

  // locations
  locations: (purpose?: LocationPurpose) => api.get<Items<StorageLocation>>(`${base}/locations`, { query: { purpose } }),
  location: (id: UUID) => api.get<StorageLocation>(`${base}/locations/${enc(id)}`),
  createLocation: (body: LocationIn) => api.post<StorageLocation>(`${base}/locations`, body),
  updateLocation: (id: UUID, body: LocationPatch) =>
    api.patch<StorageLocation>(`${base}/locations/${enc(id)}`, body),
  deleteLocation: (id: UUID) => api.delete<void>(`${base}/locations/${enc(id)}`),
  testLocation: (id: UUID) => api.post<TestReport>(`${base}/locations/${enc(id)}/test`),
  /** Tests a provider and location that aren't saved yet; nothing is stored. */
  testUnsaved: (provider: ProviderIn, location: Omit<LocationIn, "provider_id">) =>
    api.post<TestReport>(`${base}/test`, { provider, location }),
  enableLocation: (id: UUID) => api.post<StorageLocation>(`${base}/locations/${enc(id)}/enable`),
  disableLocation: (id: UUID) => api.post<StorageLocation>(`${base}/locations/${enc(id)}/disable`),
  health: (id: UUID, days = 7) => api.get<Items<HealthRecord>>(`${base}/locations/${enc(id)}/health`, { query: { days } }),
  refreshUsage: (id: UUID) => api.post<StorageLocation>(`${base}/locations/${enc(id)}/usage/refresh`),
  browse: (id: UUID, prefix = "", cursor?: string | null) =>
    api.get<BrowsePage>(`${base}/locations/${enc(id)}/browse`, { query: { prefix, cursor: cursor ?? undefined } }),
  /** The provider event notification address, shown once. */
  eventsToken: (id: UUID) => api.post<{ url: string }>(`${base}/locations/${enc(id)}/events-token`),
  configureCors: (id: UUID, origins: string[]) => api.post<{ ok: boolean; detail: string | null }>(`${base}/locations/${enc(id)}/cors`, { origins }),
  mediaOrigins: () => api.get<{ origins: string[] }>(`${base}/media-origins`),
  /** A presigned URL of a tiny silent WAV: load it in an <audio> element to see whether direct playback works here. */
  directCheck: (id: UUID) => api.post<{ url: string; expires_at: string }>(`${base}/locations/${enc(id)}/direct-check`),
  /** Phase 34: the cloud gateway's address for a short silent test file, for the browser to try. */
  gatewayCheck: (id: UUID) => api.post<{ url: string; expires_at: string }>(`${base}/locations/${enc(id)}/gateway-check`),

  /** A library folder on an enabled storage location (POST /library/roots with `storage_location_id`). */
  addLibraryRoot: (body: { storage_location_id: UUID; name: string }) => api.post<LibraryRoot>("/library/roots", body),

  // track storage
  trackStorage: (trackId: UUID) => api.get<TrackStorage>(`/tracks/${enc(trackId)}/storage`),
  restoreTrack: (trackId: UUID, days: number) => api.post<TrackStorage>(`/tracks/${enc(trackId)}/storage/restore`, { days }),

  // Phase 34: where clients are, and stored streaming variants
  network: () => api.get<NetworkInfo>(`${base}/network`),
  variants: () => api.get<VariantsOverview>(`${base}/variants`),
  generateVariants: (body: { profile: string; all?: boolean; track_ids?: UUID[] }) => api.post<{ queued: number }>(`${base}/variants/generate`, body),
  sweepVariants: () => api.post<{ outdated: number; requeued: number; deleted: number; orphans: number }>(`${base}/variants/sweep`),

  // cache
  cache: () => api.get<CacheSummary>(`${base}/cache`),
  cacheEntries: (params: { pinned?: boolean; q?: string; cursor?: string | null; limit?: number } = {}) =>
    api.get<Page<CacheEntry>>(`${base}/cache/entries`, {
      query: { pinned: params.pinned, q: params.q || undefined, cursor: params.cursor ?? undefined, limit: params.limit },
    }),
  pin: (body: MediaPin) => api.post<{ pinned: number; queued: number }>(`${base}/cache/pin`, body),
  unpin: (body: MediaPin) => api.post<{ unpinned: number }>(`${base}/cache/unpin`, body),
  evict: (body: { entry_ids?: UUID[]; unpinned?: boolean }) =>
    api.post<{ evicted: number; freed_bytes: number }>(`${base}/cache/evict`, body),
  prefetch: () => api.post<{ queued: number }>(`${base}/cache/prefetch`),
  cachePolicies: () => api.get<Items<CachePolicy>>(`${base}/cache/policies`),
  createCachePolicy: (body: CachePolicyIn) => api.post<CachePolicy>(`${base}/cache/policies`, body),
  updateCachePolicy: (id: UUID, body: Partial<CachePolicyIn>) => api.patch<CachePolicy>(`${base}/cache/policies/${enc(id)}`, body),
  deleteCachePolicy: (id: UUID) => api.delete<void>(`${base}/cache/policies/${enc(id)}`),

  // routing rules
  ruleFields: () => api.get<Items<RuleField>>(`${base}/rules/fields`),
  rules: () => api.get<Items<RoutingRule>>(`${base}/rules`),
  createRule: (body: RoutingRuleIn) => api.post<RoutingRule>(`${base}/rules`, body),
  updateRule: (id: UUID, body: Partial<RoutingRuleIn>) => api.patch<RoutingRule>(`${base}/rules/${enc(id)}`, body),
  deleteRule: (id: UUID) => api.delete<void>(`${base}/rules/${enc(id)}`),
  previewRule: (body: { rule: RoutingRuleIn } | { rule_id: UUID }) => api.post<RulePreview>(`${base}/rules/preview`, body),
  runRule: (id: UUID) => api.post<{ job_id: UUID; kind: "migration" | "replication" }>(`${base}/rules/${enc(id)}/run`),

  // migrations
  migrations: (params: { state?: JobState; cursor?: string | null } = {}) =>
    api.get<Page<MigrationJob>>(`${base}/migrations`, { query: { state: params.state, cursor: params.cursor ?? undefined } }),
  migration: (id: UUID) => api.get<MigrationJob>(`${base}/migrations/${enc(id)}`),
  createMigration: (body: MigrationIn) => api.post<MigrationJob>(`${base}/migrations`, body),
  migrationItems: (id: UUID, params: { state?: JobItemState; cursor?: string | null } = {}) =>
    api.get<Page<JobItem>>(`${base}/migrations/${enc(id)}/items`, { query: { state: params.state, cursor: params.cursor ?? undefined } }),
  migrationAction: (id: UUID, action: "start" | "pause" | "resume" | "cancel" | "rollback") =>
    api.post<MigrationJob>(`${base}/migrations/${enc(id)}/${action}`),

  // replication
  replications: (params: { state?: JobState; cursor?: string | null } = {}) =>
    api.get<Page<ReplicationJob>>(`${base}/replications`, { query: { state: params.state, cursor: params.cursor ?? undefined } }),
  replication: (id: UUID) => api.get<ReplicationJob>(`${base}/replications/${enc(id)}`),
  createReplication: (body: ReplicationIn) => api.post<ReplicationJob>(`${base}/replications`, body),
  replicationItems: (id: UUID, params: { state?: JobItemState; cursor?: string | null } = {}) =>
    api.get<Page<JobItem>>(`${base}/replications/${enc(id)}/items`, { query: { state: params.state, cursor: params.cursor ?? undefined } }),
  replicationAction: (id: UUID, action: "start" | "pause" | "resume" | "cancel") =>
    api.post<ReplicationJob>(`${base}/replications/${enc(id)}/${action}`),

  // copies
  setPreferredCopy: (copyId: UUID, preferred: boolean) =>
    api.patch<TrackStorage>(`${base}/copies/${enc(copyId)}`, { preferred_for_streaming: preferred }),
  deleteCopy: (copyId: UUID) => api.delete<void>(`${base}/copies/${enc(copyId)}`, { query: { confirm: true } }),
  restoreCopy: (copyId: UUID, days: number) => api.post<TrackStorage>(`${base}/copies/${enc(copyId)}/restore`, { days }),

  // integrity
  verify: (body: { selection?: Selection; location_id?: UUID; sample?: number }) =>
    api.post<{ queued: number }>(`${base}/integrity/verify`, body),
  integrity: (params: { result?: IntegrityResult; location_id?: UUID; cursor?: string | null } = {}) =>
    api.get<Page<IntegrityCheck>>(`${base}/integrity`, {
      query: { result: params.result, location_id: params.location_id, cursor: params.cursor ?? undefined },
    }),
  integritySummary: () => api.get<IntegritySummary>(`${base}/integrity/summary`),

  // usage and reports (Cloud Usage)
  usage: (params: { days?: number; location_id?: UUID; period?: UsagePeriod; start?: string; end?: string } = {}) =>
    api.get<UsageReport>(`${base}/usage`, {
      query: { days: params.days, location_id: params.location_id, period: params.period, start: params.start, end: params.end },
    }),
  createReport: (body?: ReportIn) => api.post<StorageReportFile>(`${base}/reports`, body),

  // pricing, billed charges, budget, enforcement (Phase 34)
  pricingPresets: () => api.get<Items<PricingPreset> & { notice: string; formula?: FormulaHelp }>(`${base}/pricing-presets`),
  billedCharges: (providerId?: UUID) => api.get<Items<BilledCharge>>(`${base}/billed-charges`, { query: { provider_id: providerId } }),
  addBilledCharge: (body: { provider_id: UUID; period_start: string; amount: string; currency: string; note?: string | null }) =>
    api.post<BilledCharge>(`${base}/billed-charges`, body),
  deleteBilledCharge: (id: UUID) => api.delete<void>(`${base}/billed-charges/${enc(id)}`),
  billingPeriods: (providerId?: UUID, count = 12) =>
    api.get<Items<{ start: string; end: string }>>(`${base}/billing-periods`, { query: { provider_id: providerId, count } }),
  budget: () => api.get<BudgetOverview>(`${base}/budget`),
  checkBudget: () => api.post<BudgetOverview>(`${base}/budget/check`),
  budgetSettings: () => api.get<BudgetSettings>("/settings/storage_budget"),
  saveBudgetSettings: (body: BudgetSettings) => api.put<BudgetSettings>("/settings/storage_budget", body),
  enforcement: () => api.get<Items<{ location: { id: UUID; name: string; provider: string; kind: string } } & Omit<EnforcementEntry, "location_id" | "name" | "provider" | "kind">> & { notes: string[] }>(`${base}/enforcement`),
  // background transfers (Phase 34)
  background: () => api.get<BackgroundStatus>(`${base}/background`),
  pauseBackground: (body: { kinds?: TransferKind[] | null; until?: string | null; until_next_billing_period?: boolean; reason?: string }) =>
    api.post<BackgroundStatus>(`${base}/background/pause`, body),
  resumeBackground: (body: { kinds?: TransferKind[] | null } = {}) => api.post<{ resumed: number }>(`${base}/background/resume`, body),

};

export const storageKeys = {
  all: ["storage"] as const,
  flavors: ["storage", "flavors"] as const,
  providers: ["storage", "providers"] as const,
  provider: (id: UUID) => ["storage", "providers", id] as const,
  locations: ["storage", "locations"] as const,
  locationsBy: (purpose: string) => ["storage", "locations", "by", purpose] as const,
  location: (id: UUID) => ["storage", "locations", id] as const,
  health: (id: UUID, days: number) => ["storage", "locations", id, "health", days] as const,
  browse: (id: UUID, prefix: string) => ["storage", "locations", id, "browse", prefix] as const,
  mediaOrigins: ["storage", "media-origins"] as const,
  trackStorage: (trackId: UUID) => ["storage", "track", trackId] as const,
  network: ["storage", "network"] as const,
  variants: ["storage", "variants"] as const,
  cache: ["storage", "cache"] as const,
  cacheEntries: (pinned: boolean | undefined, q: string) => ["storage", "cache", "entries", pinned ?? "all", q] as const,
  cachePolicies: ["storage", "cache", "policies"] as const,
  ruleFields: ["storage", "rules", "fields"] as const,
  rules: ["storage", "rules"] as const,
  migrations: (state: string) => ["storage", "migrations", state] as const,
  migration: (id: UUID) => ["storage", "migration", id] as const,
  migrationItems: (id: UUID, state: string) => ["storage", "migration", id, "items", state] as const,
  replications: (state: string) => ["storage", "replications", state] as const,
  replication: (id: UUID) => ["storage", "replication", id] as const,
  replicationItems: (id: UUID, state: string) => ["storage", "replication", id, "items", state] as const,
  integrity: (result: string, locationId: string) => ["storage", "integrity", result, locationId] as const,
  integritySummary: ["storage", "integrity", "summary"] as const,
  usage: (period: string, locationId: string, start = "", end = "") => ["storage", "usage", period, locationId, start, end] as const,
  pricingPresets: ["storage", "pricing-presets"] as const,
  billedCharges: (providerId: string) => ["storage", "billed-charges", providerId] as const,
  billingPeriods: (providerId: string) => ["storage", "billing-periods", providerId] as const,
  budget: ["storage", "budget"] as const,
  budgetSettings: ["storage", "budget", "settings"] as const,
  background: ["storage", "background"] as const,
};
