/**
 * Sonara Migration (Phase 38), MX: answers shaped like the server's and a fake API client for the Migration center's
 * unit tests (not used by the app). Test files route `@/lib/api/client` here with `vi.mock` and answer requests with
 * `fake.on(method, path, handler)`; an unanswered request fails with the path, so a test never passes on a guess.
 */
import { ApiError } from "@/lib/api/errors";
import type { CategoryInfo, JobMetrics, JobSummary, MigrationOverview, MigrationSettings, WizardState } from "@/lib/migration/center";
import type { CapabilityReport, JobPreview, JobView, PlanView, ProviderInfo, ReviewItemView, SourceView, WizardStep } from "@/lib/migration/types";
import { WIZARD_STEPS } from "@/lib/migration/types";

export const IDS = {
  me: "0193a2b4-0000-7000-8000-000000000001",
  admin: "0193a2b4-0000-7000-8000-000000000002",
  plan: "0193a2b4-0000-7000-8000-0000000000a1",
  source: "0193a2b4-0000-7000-8000-0000000000b1",
  job: "0193a2b4-0000-7000-8000-0000000000c1",
  job2: "0193a2b4-0000-7000-8000-0000000000c2",
  review: "0193a2b4-0000-7000-8000-0000000000d1",
  review2: "0193a2b4-0000-7000-8000-0000000000d2",
  user: "0193a2b4-0000-7000-8000-0000000000e1",
} as const;

const AT = "2026-12-01T10:00:00Z";

type Handler = (body: unknown, query: Record<string, unknown> | undefined) => unknown;
export interface FakeCall {
  method: string;
  path: string;
  body: unknown;
  query: Record<string, unknown> | undefined;
}

export const fake = {
  routes: new Map<string, Handler>(),
  calls: [] as FakeCall[],
  reset() {
    this.routes.clear();
    this.calls.length = 0;
  },
  /** Answer `METHOD /path` (a value, or a function of the body and query; throw an ApiError to refuse). */
  on(method: string, path: string, answer: unknown) {
    this.routes.set(`${method} ${path}`, typeof answer === "function" ? (answer as Handler) : () => answer);
  },
  sent(method: string, path: string): FakeCall[] {
    return this.calls.filter((c) => c.method === method && c.path === path);
  },
  async request(method: string, path: string, body: unknown, query: Record<string, unknown> | undefined): Promise<unknown> {
    this.calls.push({ method, path, body, query });
    const handler = this.routes.get(`${method} ${path}`);
    if (!handler) throw new ApiError({ status: 599, code: "unrouted", message: `No fake answer for ${method} ${path}` });
    return handler(body, query);
  },
};

/** The `api` and `apiRequest` replacements for `vi.mock("@/lib/api/client", ...)`. */
export function fakeClient() {
  const call =
    (method: string, hasBody: boolean) =>
    (path: string, a?: unknown, b?: unknown): Promise<unknown> => {
      const options = (hasBody ? b : a) as { query?: Record<string, unknown> } | undefined;
      return fake.request(method, path, hasBody ? a : undefined, options?.query);
    };
  return {
    api: { get: call("GET", false), post: call("POST", true), put: call("PUT", true), patch: call("PATCH", true), delete: call("DELETE", false) },
    apiRequest: (path: string, options: { method?: string; body?: unknown; formData?: FormData; query?: Record<string, unknown> } = {}) => fake.request(options.method ?? "GET", path, options.formData ?? options.body, options.query),
  };
}

export function notBuilt(feature = "feature"): ApiError {
  return new ApiError({ status: 501, code: "not_supported", message: `${feature} isn’t built yet.`, details: { feature } });
}

export function invalid(fields: Record<string, string[]>): ApiError {
  return new ApiError({ status: 422, code: "validation_error", message: "Some fields are invalid.", details: { fields } });
}

export function jobView(over: Partial<JobView> = {}): JobView {
  return {
    id: IDS.job, kind: "import", state: "running", step: "apply", waiting_for: null, plan_id: IDS.plan, source_id: IDS.source, owner_id: IDS.me,
    counters: {}, preview_at: AT, preview_expires_at: null, approved_at: AT, approved_by_id: IDS.me, started_at: AT, finished_at: null, created_at: AT,
    error: null, automation_policy: {}, open_reviews: 0, rollback_of_id: null, followup_reviewed_at: null, stages: [],
    ...over,
  }; // prettier-ignore
}

export function metrics(over: Partial<JobMetrics> = {}): JobMetrics {
  return {
    job_id: IDS.job, kind: "import", state: "running", step: "apply", waiting_for: null,
    plan: { id: IDS.plan, name: "From Navidrome", mode: "simple" },
    source: { id: IDS.source, name: "Home server", adapter: "navidrome", adapter_name: "Navidrome", scope: "personal" },
    media_mode: null, current: { category: "playlists", label: "Playlists", stage: "apply" },
    progress: { fraction: 0.5, processed: 50, expected: 100, categories_done: 0, categories_total: 1 },
    processed: 50, imported: 40, matched: 30, merged: 0, skipped: 2, duplicates_prevented: 3, failed: 1, review: 4, bytes: 0,
    speed: null, remaining: { records: 50, bytes: null, categories: 1 }, eta_seconds: null, eta_at: null, eta_reason: "measuring", quotas: [],
    categories: [{ category: "playlists", label: "Playlists", state: "running", discovered: 100, imported: 40, matched: 30, merged: 0, skipped: 2, failed: 1, review: 4, duplicates_prevented: 3, bytes: 0, expected: 100, unavailable: null, error: null, stages: [] }],
    created_at: AT, started_at: AT, finished_at: null, preview_expires_at: null, error: null,
    ...over,
  }; // prettier-ignore
}

export function summary(over: Partial<JobSummary> = {}): JobSummary {
  return {
    job_id: IDS.job2, kind: "import", state: "completed", waiting_for: null, plan_name: "Old library", source: { id: IDS.source, name: "Home server", adapter: "navidrome", adapter_name: "Navidrome" },
    imported: 12, matched: 10, failed: 0, review: 0, created_at: AT, finished_at: AT, preview_expires_at: null,
    ...over,
  }; // prettier-ignore
}

export function overview(over: Partial<MigrationOverview> = {}): MigrationOverview {
  return {
    everyone: false,
    counts: { active: 0, awaiting_approval: 0, paused: 0, waiting: 0, completed: 0, completed_with_errors: 0, failed: 0, cancelled: 0, rolled_back: 0 },
    active: [], awaiting_approval: [], recent: [], reviews: { open: 0, deferred: 0, kinds: {} }, sources: { active: 0, error: 0, disconnected: 0 }, plans: { draft: 0, ready: 0 },
    ...over,
  }; // prettier-ignore
}

export function plan(over: Partial<PlanView> = {}): PlanView {
  return {
    id: IDS.plan, owner_id: IDS.me, source_id: IDS.source, name: "From Navidrome", mode: "simple", wizard_step: "connection",
    categories: { playlists: { enabled: true, options: {} } }, media_mode: null, matching: {}, metadata_policy: {}, playlist_conflict: "separate",
    automation_policy: { mode: "suppress" }, sync: {}, state: "draft", template_ref: null, cutover_at: null, created_at: AT, updated_at: AT, user_mappings: [],
    ...over,
  }; // prettier-ignore
}

export function source(over: Partial<SourceView> = {}): SourceView {
  return {
    id: IDS.source, adapter: "navidrome", name: "Home server", owner_id: IDS.me, scope: "personal", base_url: "https://music.example.org", account_ref: "alice",
    installation_id: null, detected_version: "0.53", provider_account_id: null, storage_location_id: null, library_root_id: null, upload_ids: [], settings: {},
    capabilities: null, capabilities_checked_at: null, state: "active", last_error: null, last_tested_at: AT, created_at: AT, updated_at: AT, disconnected_at: null,
    credential: { kind: "password", key_hint: null, remove_after: "completion", expires_at: null, has_ca: false, has_extra: true, created_at: AT, updated_at: AT, last_used_at: null },
    credential_missing: false,
    ...over,
  }; // prettier-ignore
}

export function report(over: Partial<CapabilityReport> = {}): CapabilityReport {
  return {
    adapter: "navidrome", version: "0.53", checked_at: AT,
    categories: { playlists: { level: "full", reason: null, incremental: true }, favorites: { level: "partial", reason: "Only starred tracks.", incremental: false }, ratings: { level: "full", reason: null, incremental: false }, history: { level: "unsupported", reason: "Navidrome keeps no listening history.", incremental: false } },
    areas: {}, notes: [], report_version: 1,
    ...over,
  }; // prettier-ignore
}

export function categoryInfo(key: CategoryInfo["key"], over: Partial<CategoryInfo> = {}): CategoryInfo {
  return { key, label: key[0].toUpperCase() + key.slice(1).replace(/_/g, " "), description: `About ${key}.`, personal: true, manage_only: false, built: true, ...over };
}

export function preview(over: Partial<JobPreview["preview"]> = {}): JobPreview {
  return {
    job_id: IDS.job, fingerprint: "fp-1", expires_at: "2026-12-02T10:00:00Z",
    preview: {
      version: 1, generated_at: AT, expires_at: "2026-12-02T10:00:00Z",
      source: { id: IDS.source, adapter: "navidrome", name: "Home server", installation_id: null, version: "0.53" },
      capabilities: report(),
      categories: { playlists: { category: "playlists", records: 12, matched: 10, unmatched: 2, duplicates: 0, conflicts: 1, unsupported: 0, review: 2, bytes: null, destructive: [], warnings: [], unavailable: null, details: {}, level: "full" } },
      unsupported: [{ category: "history", label: "Listening history", level: "unsupported", reason: "Navidrome keeps no listening history." }],
      destructive: [], warnings: [{ category: "playlists", text: "2 tracks weren’t found in your library." }], totals: { records: 12 }, users: [], sections: [], config_fingerprint: "cfg",
      ...over,
    },
  }; // prettier-ignore
}

export function review(over: Partial<ReviewItemView> = {}): ReviewItemView {
  return {
    id: IDS.review, kind: "unmatched_recording", category: "playlists", state: "open", source_key: "track:1", source_id: IDS.source, job_id: IDS.job, owner_id: IDS.me,
    mapping_id: null, payload: { title: "Northern Lights", artists: ["Aurora"] }, actions: ["choose", "search", "skip", "create_wishlist", "defer"], resolution: null, created_at: AT, resolved_at: null,
    ...over,
  }; // prettier-ignore
}

export function provider(over: Partial<ProviderInfo> = {}): ProviderInfo {
  return {
    id: "navidrome", name: "Navidrome", scopes: ["personal", "server"], available: true, reason: null, alternative: null, allowed: true, auth_methods: ["password"],
    supported_versions: null, categories: {}, export_formats: [], media: "none", rate_limit: null, limitations: [], requirements: [], module_id: null, config_schema: null,
    ...over,
  }; // prettier-ignore
}

export function settings(over: Partial<MigrationSettings> = {}): MigrationSettings {
  return {
    allow_private_networks: false, allow_loopback: false, max_upload_mb: 2048, upload_retention_hours: 72, max_concurrent_jobs: 2, default_automation_policy: "suppress",
    history_dedupe_seconds: 30, batch_size: 200, keep_credentials_default: false, temp_retention_hours: 24,
    ...over,
  }; // prettier-ignore
}

const LABELS: Record<WizardStep, string> = {
  source: "Source", connection: "Connection", discovery: "What the source offers", categories: "What to import", users: "Accounts", libraries: "Libraries and files",
  matching: "Matching and conflicts", preview: "Preview", warnings: "Warnings", confirm: "Confirm", progress: "Progress", results: "Results", review: "Review", sync: "Synchronization",
}; // prettier-ignore

/** A draft whose steps up to `done` are completed; `skip` lists steps that don't apply, with why. */
export function wizard(done: WizardStep | null, skip: Partial<Record<WizardStep, string>> = {}, over: Partial<WizardState> = {}): WizardState {
  const doneAt = done ? WIZARD_STEPS.indexOf(done) : -1;
  const steps = WIZARD_STEPS.map((key, i) => ({ key, label: LABELS[key], applies: !skip[key], reason: skip[key] ?? null, done: i <= doneAt && !skip[key] }));
  const next = steps.find((s, i) => i > doneAt && s.applies)?.key ?? null;
  return { plan_id: IDS.plan, mode: "simple", steps, current: done, next, complete: next === null, job_id: null, ...over };
}
