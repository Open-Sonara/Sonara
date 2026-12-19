/**
 * Sonara Insights (Phase 43): the calls of dashboards, reports, exports, playlists and module extensions.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { apiErrorFromResponse } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { insightsApi } from "../api";
import type { InsightsJob } from "../types";
import type {
  Dashboard,
  DashboardAsk,
  DashboardConfig,
  DashboardData,
  DashboardList,
  DashboardTemplate,
  ExportAsk,
  ExportFile,
  ExportList,
  InsightsExtension,
  LeftOut,
  ModuleContent,
  ModuleExportFormat,
  PlaylistAsk,
  PlaylistMade,
  PortableFile,
  PortableReview,
  Report,
  ReportBody,
  ReportList,
  ReportRecipientList,
  ReportRun,
  ReportRunList,
  ReportRunSummary,
  ReportTemplate,
  RunStarted,
  WidgetPreset,
} from "./types";

const DASHBOARDS = "/insights/dashboards";
const REPORTS = "/insights/reports";
const EXPORTS = "/insights/exports";
const EXTENSIONS = "/insights/extensions";

export const dashboardsApi = {
  list: () => api.get<DashboardList>(DASHBOARDS),
  get: (id: UUID) => api.get<Dashboard>(`${DASHBOARDS}/${id}`),
  create: (body: { name: string; description?: string; icon?: string | null; config?: DashboardConfig }) => api.post<Dashboard>(DASHBOARDS, body),
  update: (id: UUID, body: { version: number; name?: string; description?: string; icon?: string | null; config?: DashboardConfig }) => api.patch<Dashboard>(`${DASHBOARDS}/${id}`, body),
  remove: (id: UUID) => api.delete<void>(`${DASHBOARDS}/${id}`),
  duplicate: (id: UUID, name?: string) => api.post<Dashboard>(`${DASHBOARDS}/${id}/duplicate`, { name }),
  setDefault: (id: UUID, on: boolean) => api.post<Dashboard>(`${DASHBOARDS}/${id}/default`, { on }),
  order: (ids: UUID[]) => api.put<DashboardList>(`${DASHBOARDS}/order`, { ids }),
  data: (id: UUID, ask: DashboardAsk, signal?: AbortSignal) => api.post<DashboardData>(`${DASHBOARDS}/${id}/data`, ask, { signal }),
  preview: (config: DashboardConfig, ask: Omit<DashboardAsk, "fresh"> = {}, signal?: AbortSignal) => api.post<DashboardData>(`${DASHBOARDS}/preview`, { config, ...ask }, { signal }),
  widgets: () => api.get<{ items: WidgetPreset[] }>(`${DASHBOARDS}/widgets`),
  templates: () => api.get<{ items: DashboardTemplate[] }>(`${DASHBOARDS}/templates`),
  fromTemplate: (template: string, name?: string) => api.post<{ dashboard: Dashboard; left_out: LeftOut[] }>(`${DASHBOARDS}/from-template`, { template, name }),
  file: (id: UUID) => api.get<PortableFile>(`${DASHBOARDS}/${id}/file`),
  importFile: (body: { file: Record<string, unknown>; name?: string; preview?: boolean }) => api.post<{ dashboard: Dashboard | null; review: PortableReview }>(`${DASHBOARDS}/import`, body),
  snapshot: (id: UUID, body: { title?: string; notify?: boolean; keep?: boolean } = {}) => api.post<RunStarted>(`${DASHBOARDS}/${id}/snapshot`, body),
};

export const reportsApi = {
  list: () => api.get<ReportList>(REPORTS),
  get: (id: UUID) => api.get<Report>(`${REPORTS}/${id}`),
  create: (body: ReportBody) => api.post<Report>(REPORTS, body),
  update: (id: UUID, body: Partial<ReportBody> & { version: number }) => api.patch<Report>(`${REPORTS}/${id}`, body),
  remove: (id: UUID) => api.delete<void>(`${REPORTS}/${id}`),
  duplicate: (id: UUID, name?: string) => api.post<Report>(`${REPORTS}/${id}/duplicate`, { name }),
  templates: () => api.get<{ items: ReportTemplate[] }>(`${REPORTS}/templates`),
  fromTemplate: (body: { template: string; name?: string; scheduled?: boolean }) => api.post<{ report: Report; left_out: LeftOut[] }>(`${REPORTS}/from-template`, body),
  file: (id: UUID) => api.get<PortableFile>(`${REPORTS}/${id}/file`),
  importFile: (body: { file: Record<string, unknown>; name?: string; preview?: boolean }) => api.post<{ report: Report | null; review: PortableReview }>(`${REPORTS}/import`, body),
  start: (id: UUID, body: { deliver?: boolean; notify?: boolean; keep?: boolean } = {}) => api.post<RunStarted>(`${REPORTS}/${id}/runs`, body),
  runs: (query: { report?: UUID; dashboard?: UUID; cursor?: string; limit?: number }) => api.get<ReportRunList>(`${REPORTS}/runs`, { query }),
  run: (id: UUID) => api.get<ReportRun>(`${REPORTS}/runs/${id}`),
  keepRun: (id: UUID, keep: boolean) => api.patch<ReportRunSummary>(`${REPORTS}/runs/${id}`, { keep }),
  removeRun: (id: UUID) => api.delete<void>(`${REPORTS}/runs/${id}`),
  recipients: (id: UUID) => api.get<ReportRecipientList>(`${REPORTS}/${id}/recipients`),
  /** Both answer with everybody who gets it now. */
  addRecipient: (id: UUID, userId: UUID) => api.post<ReportRecipientList>(`${REPORTS}/${id}/recipients`, { user_id: userId }),
  removeRecipient: (id: UUID, userId: UUID) => api.delete<ReportRecipientList>(`${REPORTS}/${id}/recipients/${userId}`),
  answer: (id: UUID, accept: boolean) => api.post<void>(`${REPORTS}/${id}/answer`, { accept }),
};

export const exportsApi = {
  list: (query: { cursor?: string; limit?: number } = {}) => api.get<ExportList>(EXPORTS, { query }),
  get: (id: UUID) => api.get<ExportFile>(`${EXPORTS}/${id}`),
  /** Made at once, or queued (`status`); then `GET` says when it's there. */
  create: (ask: ExportAsk) => api.post<ExportFile>(EXPORTS, ask),
  remove: (id: UUID) => api.delete<void>(`${EXPORTS}/${id}`),
  formats: () => api.get<{ items: ModuleExportFormat[] }>(`${EXPORTS}/formats`),
  /** For a link with `download`: the browser sends the session along. */
  href: (id: UUID) => `/api/v1${EXPORTS}/${id}/file`,
  /** Throws why a file can't be saved any more: what the account may see is looked at again each time. A browser's own download only says that it failed. */
  check: async (id: UUID) => {
    const answer = await fetch(exportsApi.href(id), { credentials: "same-origin", cache: "no-store", headers: { Range: "bytes=0-0" } });
    if (!answer.ok) throw apiErrorFromResponse(answer.status, await answer.json().catch(() => null), answer.headers);
    void answer.body?.cancel().catch(() => undefined);
  },
};

/** The designs of statistics cards, for the step of Sonara Flow that makes one (the cards themselves are W5's). */
export const cardDesignsApi = {
  list: () => api.get<{ items: { ref: string; name: string; description: string | null; own: boolean; is_default: boolean }[] }>("/insights/cards/designs"),
};

export const insightsPlaylistsApi = {
  make: (ask: PlaylistAsk) => api.post<PlaylistMade>("/insights/playlists", ask),
};

export const extensionsApi = {
  list: () => api.get<{ items: InsightsExtension[] }>(EXTENSIONS),
  turnOn: (moduleId: string, key: string, body: { inputs: string[]; settings: Record<string, unknown> }) => api.put<InsightsExtension>(`${EXTENSIONS}/${moduleId}/${key}`, body),
  turnOff: (moduleId: string, key: string) => api.delete<void>(`${EXTENSIONS}/${moduleId}/${key}`),
  content: (moduleId: string, key: string, span: { from: string; to: string }) => api.get<ModuleContent>(`${EXTENSIONS}/${moduleId}/${key}/content`, { query: span }),
  refresh: (moduleId: string, key: string, span: { from?: string; to?: string } = {}) => api.post<{ job: InsightsJob }>(`${EXTENSIONS}/${moduleId}/${key}/refresh`, span),
};

const PAUSES_MS = [700, 1000, 2000, 3000, 5000];
const GIVE_UP_MS = 15 * 60_000;

/** Whether a job is still at work. */
export const jobActive = (job: Pick<InsightsJob, "status">) => job.status === "queued" || job.status === "running" || job.status === "waiting";

export interface FollowOptions {
  onStep?: (job: InsightsJob) => void;
  signal?: AbortSignal;
  sleep?: (ms: number) => Promise<void>;
  now?: () => number;
}

/** A job until it stops (or until nobody wants to know any more): the job as it ended. */
export async function followJob(id: UUID, { onStep, signal, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)), now = Date.now }: FollowOptions = {}): Promise<InsightsJob> {
  const since = now();
  for (let round = 0; ; round += 1) {
    signal?.throwIfAborted();
    const job = await insightsApi.job(id);
    if (!jobActive(job) || now() - since > GIVE_UP_MS) return job;
    onStep?.(job);
    await sleep(PAUSES_MS[Math.min(round, PAUSES_MS.length - 1)]);
  }
}
