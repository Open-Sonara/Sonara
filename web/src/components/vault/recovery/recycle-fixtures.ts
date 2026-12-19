/**
 * Sonara Vault (Phase 40), W2: answers shaped like the server's recycle bin routes and a fake API client for the
 * recycle bin's unit tests (not used by the app). Test files route `@/lib/api/client` here with `vi.mock` and answer
 * requests with `binFake.on(method, path, answer)`; an unanswered request fails with its path, so a test never passes
 * on a guess. Requests keep their options, so a test can see `waitForProtection`.
 */
import { ApiError } from "@/lib/api/errors";
import type { BinEntry, BinEntryDetail, BinRetention, PointsSummary, PrivacyExplanation, PurgePreview } from "@/lib/vault/recycle";

export const BIN_IDS = {
  me: "0193a2b4-0000-7000-8000-000000000001",
  other: "0193a2b4-0000-7000-8000-000000000002",
  entry: "0193a2b4-0000-7000-8000-0000000000a1",
  entry2: "0193a2b4-0000-7000-8000-0000000000a2",
  album: "0193a2b4-0000-7000-8000-0000000000a3",
  child: "0193a2b4-0000-7000-8000-0000000000a4",
  track: "0193a2b4-0000-7000-8000-0000000000b1",
  job: "0193a2b4-0000-7000-8000-0000000000c1",
  operation: "0193a2b4-0000-7000-8000-0000000000d1",
} as const;

export const AT = "2026-12-01T10:00:00Z";

type Handler = (body: unknown, query: Record<string, unknown> | undefined) => unknown;
export interface BinCall {
  method: string;
  path: string;
  body: unknown;
  query: Record<string, unknown> | undefined;
  options: Record<string, unknown> | undefined;
}

export const binFake = {
  routes: new Map<string, Handler>(),
  calls: [] as BinCall[],
  reset() {
    this.routes.clear();
    this.calls.length = 0;
  },
  /** Answer `METHOD /path` (a value, or a function of the body and query; throw an ApiError to refuse). */
  on(method: string, path: string, answer: unknown) {
    this.routes.set(`${method} ${path}`, typeof answer === "function" ? (answer as Handler) : () => answer);
  },
  sent(method: string, path: string): BinCall[] {
    return this.calls.filter((c) => c.method === method && c.path === path);
  },
  async request(method: string, path: string, body: unknown, options: Record<string, unknown> | undefined): Promise<unknown> {
    const query = options?.query as Record<string, unknown> | undefined;
    this.calls.push({ method, path, body, query, options });
    const handler = this.routes.get(`${method} ${path}`);
    if (!handler) throw new ApiError({ status: 599, code: "unrouted", message: `No fake answer for ${method} ${path}` });
    return handler(body, query);
  },
};

/** The `api` and `apiRequest` replacements for `vi.mock("@/lib/api/client", ...)`. */
export function binClient() {
  const call =
    (method: string, hasBody: boolean) =>
    (path: string, a?: unknown, b?: unknown): Promise<unknown> =>
      binFake.request(method, path, hasBody ? a : undefined, (hasBody ? b : a) as Record<string, unknown> | undefined);
  return {
    api: { get: call("GET", false), post: call("POST", true), put: call("PUT", true), patch: call("PATCH", true), delete: call("DELETE", false) },
    apiRequest: (path: string, options: { method?: string; body?: unknown } & Record<string, unknown> = {}) => binFake.request(options.method ?? "GET", path, options.body, options),
  };
}

export function conflict(message: string, details: Record<string, unknown> = {}): ApiError {
  return new ApiError({ status: 409, code: "conflict", message, details });
}

export function protectionPending(): ApiError {
  return new ApiError({ status: 409, code: "protection_pending", message: "Sonara is protecting this first; it continues when that's done.", details: { operation_id: BIN_IDS.operation, job_id: BIN_IDS.job } });
}

export function protectionBlocked(message = "No destination is reachable"): ApiError {
  return new ApiError({ status: 409, code: "protection_blocked", message, details: { operation_id: BIN_IDS.operation } });
}

export function binEntry(over: Partial<BinEntry> = {}): BinEntry {
  return {
    id: BIN_IDS.entry, entity_type: "playlist", entity_id: "0193a2b4-0000-7000-8000-0000000000f1", label: "Road trip", owner_id: BIN_IDS.me,
    owner: "me", personal: true, deleted_by_id: BIN_IDS.me, deleted_by: "me", reason: null, operation_id: null, state: "trashed",
    restorable: true, blocker: null, deleted_at: AT, expires_at: "2026-12-31T10:00:00Z", restored_at: null, purged_at: null,
    group_id: null, children: {}, has_snapshot: true, copy_possible: false, files: 0, held_files: 0,
    ...over,
  };
}

export function binDetail(over: Partial<BinEntryDetail> = {}): BinEntryDetail {
  return { ...binEntry(), relationships: {}, media: [], entries: [], ...over };
}

export function points(over: Partial<PointsSummary> = {}): PointsSummary {
  return { count: 0, oldest_at: null, newest_at: null, expires_by: null, open_ended: 0, pinned: 0, protected_until: null, locked_until: null, destinations: [], ...over };
}

export function purgePreview(over: Partial<PurgePreview> = {}): PurgePreview {
  return {
    entry_id: BIN_IDS.entry, entity_type: "playlist", label: "Road trip", count: 1,
    items: [{ entry_id: BIN_IDS.entry, entity_type: "playlist", entity_id: "0193a2b4-0000-7000-8000-0000000000f1", label: "Road trip" }],
    entities: { recordings: 0, audio_files: 0, other: 1 }, files: { delete: 0, delete_bytes: 0, left_in_place: 0 }, shared: {},
    recovery_points: points(), media_backups: null, protection: null, blockers: [],
    consequence: "Road trip is deleted permanently. No recovery point holds it.",
    ...over,
  };
}

export function privacy(over: Partial<PrivacyExplanation> = {}): PrivacyExplanation {
  return {
    user_id: BIN_IDS.me, points: points({ count: 2, expires_by: "2027-01-10T00:00:00Z" }), deletions: [],
    history_deletion: "Deleting your listening history removes it from Sonara now; 2 recovery points still hold it until 10 January 2027.",
    selection_deletion: "Deleting the listening you choose removes it from Sonara now; 2 recovery points still hold it until 10 January 2027.",
    insights_deletion: "Deleting what Insights keeps about you removes it from Sonara now; 2 recovery points still hold it until 10 January 2027.",
    downloaded_files: "Files that were downloaded, sent by email or saved by a module before can’t be taken back.",
    watch_deletion: "Deleting Watch data removes it now; 2 recovery points still hold it until 10 January 2027.",
    timemachine_deletion: "Deleting your Time Machine data removes it now; 2 recovery points still hold it until 10 January 2027.",
    blend_deletion: "What you shared, voted and wrote in a Blend you leave is deleted; 2 recovery points still hold it until 10 January 2027.",
    account_deletion: "Deleting the account removes it now; 2 recovery points still hold it until 10 January 2027.",
    reapplied: true,
    ...over,
  };
}

export function retention(over: Partial<BinRetention> = {}): BinRetention {
  return { days: 30, purge_files: false, ...over };
}
