/**
 * Sonara Insights (Phase 43): the query keys. What rests on plays sits under `insightsKeys.numbers`: newer plays make all of
 * it stale at once (`./realtime.ts`). Pages take the root for what they show and add their own parts behind it:
 * `[...insightsKeys.numbers, "sessions", period]`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { CompareRequest, InsightsQuery, ItemsRequest } from "./types";

export const insightsKeys = {
  all: ["insights"] as const,
  status: ["insights", "status"] as const,
  vocabulary: ["insights", "vocabulary"] as const,
  methodology: ["insights", "methodology"] as const,
  preferences: ["insights", "preferences"] as const,
  filters: ["insights", "filters"] as const,
  jobs: ["insights", "jobs"] as const,
  /** Everything counted from plays, whoever's page it is on. */
  numbers: ["insights", "numbers"] as const,
  query: (query: InsightsQuery | null) => ["insights", "numbers", "query", query] as const,
  items: (request: ItemsRequest | null) => ["insights", "numbers", "items", request] as const,
  /** W3: what is known about one's plays, and what the checks of one's numbers found. */
  data: ["insights", "numbers", "data"] as const,
  compare: (request: CompareRequest) => ["insights", "numbers", "compare", request] as const,
  /** W2. */
  achievements: ["insights", "achievements"] as const,
  /** W3: what rests on the library and the server, not on plays. */
  library: ["insights", "library"] as const,
  server: ["insights", "server"] as const,
  /** W4. */
  dashboards: ["insights", "dashboards"] as const,
  dashboard: (id: string) => ["insights", "dashboards", id] as const,
  reports: ["insights", "reports"] as const,
  report: (id: string) => ["insights", "reports", id] as const,
  exports: ["insights", "exports"] as const,
  extensions: ["insights", "extensions"] as const,
  /** W5: shares, links and the public page. */
  sharing: ["insights", "sharing"] as const,
};
