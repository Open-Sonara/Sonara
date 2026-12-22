import type { InfiniteData } from "@tanstack/react-query";
import type { AppNotification, NotificationsPage } from "@/lib/api/types";
import { insightsPageBuilt } from "@/lib/insights/nav";

const UUID = /^[0-9a-f-]{36}$/i;
/** A Rewind period key: 2026, 2026-Q4, 2026-11, 2026-W47, all, or a custom range. */
const PERIOD = /^(all|\d{4}(-Q[1-4]|-\d{2}|-W\d{2})?|\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2})$/;

/** Where clicking a notification goes, from its `data` (null when it has nowhere to go). */
export function notificationTarget(n: Pick<AppNotification, "data"> & Partial<Pick<AppNotification, "category">>): string | null {
  const id = (key: string) => {
    const value = n.data?.[key];
    return typeof value === "string" && UUID.test(value) ? value : null;
  };
  const flow = flowTarget(n, id);
  if (flow) return flow;
  // Phase 35: Sonara Collections notifications open the collection, else the Collections center.
  if (n.category === "collections" || n.data?.kind === "collections") return id("collection_id") ? `/collections/${id("collection_id")}` : "/collections";
  // Phase 36: Sonara Quality notifications open the recording, else the Quality center.
  if (n.category === "quality" || n.data?.kind === "quality") return id("track_id") ? `/tracks/${id("track_id")}` : "/quality";
  // Phase 37: Sonara Watch notifications open the release (WX's release page), else the Watch center.
  if (n.category === "watch" || n.data?.kind === "watch") return id("release_group_id") ? `/watch/releases/${id("release_group_id")}` : "/watch";
  // Phase 41: Sonara Time Machine notifications (category `timemachine`; opt-in) open the Time Machine center.
  if (n.category === "timemachine") return "/time-machine";
  // Phase 42: Sonara Blend notifications (category `blend`) open the Blend, else the list. Before `playlist_id`: the
  // playlist a Blend keeps for you isn't what they are about. An invitation (`data.event: "invitation"`) opens it among
  // your invitations, where you decide: you aren't in that Blend yet.
  if (n.category === "blend" && n.data?.event === "invitation") return id("blend_id") ? `/blends/invitations?blend=${id("blend_id")}` : "/blends/invitations";
  if (n.category === "blend") return id("blend_id") ? `/blends/${id("blend_id")}` : "/blends";
  // Phase 44: a light that follows the music was paused after failing (to administrators): its page.
  if (n.data?.kind === "visualizer_light") return id("light_id") ? `/visualizer/lights/devices/${id("light_id")}` : "/visualizer/lights#devices";
  // Phase 43: an account at ListenBrainz or Last.fm that has to be connected again.
  if (n.category === "scrobbling") return "/settings/integrations/scrobbling";
  // Phase 43: Sonara Insights notifications (category `insights`, `data.event` says which) open the page they're about.
  if (n.category === "insights") return insightsTarget(n.data?.event, id("report_id"), id("run_id"));
  // Phase 38: Sonara Migration notifications (category `migration`) open the job (its preview, progress or report), else
  // the Migration center. Only the category counts: Sonara Storage's own jobs also send `data.kind: "migration"`.
  // An export's "ready" or "failed" notification (`data.kind: "migration_export"`, no job) opens the Exports page.
  if (n.data?.kind === "migration_export") return "/migration/exports";
  if (n.category === "migration") return id("job_id") ? `/migration/jobs/${id("job_id")}` : "/migration";
  // Phase 31: a Sonara Storage migration or replication job (category `system`, `data.kind` naming the job's kind) opens
  // that storage job's page.
  if (n.data?.kind === "migration" || n.data?.kind === "replication") {
    const job = id("job_id");
    return job ? `/settings/storage/${n.data.kind === "migration" ? "migrations" : "replications"}/${job}` : "/settings/storage";
  }
  // Compilation imports (a split that is done, or waits for review) open the import, not the playlist imports.
  if (n.data?.kind === "compilation") return id("import_id") ? `/compilations/${id("import_id")}` : "/compilations";
  if (id("playlist_id")) return `/playlists/${id("playlist_id")}`;
  if (id("import_id")) return `/imports/${id("import_id")}`;
  if (id("subscription_id")) return `/subscriptions/${id("subscription_id")}`;
  if (id("download_id")) return "/downloads";
  // Phase 12/13: an inbox run report, a Rewind that is ready.
  if (n.data?.kind === "inbox") return id("run_id") ? `/library/inbox/runs/${id("run_id")}` : "/library/inbox";
  if (n.data?.kind === "rewind") {
    const period = n.data?.period;
    return typeof period === "string" && PERIOD.test(period) ? `/rewind/${period}` : "/rewind";
  }
  // Phase 11: recognition runs and automatic duplicate decisions.
  if (n.data?.kind === "recognition") return "/library/recognition";
  if (n.data?.kind === "duplicates") return "/library/duplicates";
  return null;
}

/**
 * A report opens at the run it's about (`?run=`): by the time somebody reads it there may be a newer one. A run without a
 * report (made once from a dashboard) opens from the list. Achievements told about together open like one.
 */
export function insightsTarget(event: unknown, report: string | null, run: string | null, built: (page: "reports" | "exports" | "achievements") => boolean = insightsPageBuilt): string {
  if ((event === "report_ready" || event === "report_failed") && built("reports")) return `/insights/reports${report ? `/${report}` : ""}${run ? `?run=${run}` : ""}`;
  if (event === "export_ready" && built("exports")) return "/insights/exports";
  if ((event === "achievement" || event === "digest") && built("achievements")) return "/insights/achievements";
  return "/insights";
}

/**
 * Phase 29 (Sonara Flow): approvals open the approvals page; other flow notifications (a failed or suspended
 * workflow, a workflow's own in-app message) open the execution, else the workflow's history, else the list.
 * Flow notifications use the category `flow` or `data.kind` `flow` / `flow_approval`.
 */
function flowTarget(n: Pick<AppNotification, "data"> & Partial<Pick<AppNotification, "category">>, id: (key: string) => string | null): string | null {
  const kind = n.data?.kind;
  const flow = n.category === "flow" || kind === "flow" || kind === "flow_approval";
  if (!flow) return null;
  if (kind === "flow_approval" || id("approval_id")) return "/flow/approvals";
  if (id("execution_id")) return `/flow/runs/${id("execution_id")}`;
  if (id("workflow_id")) return `/flow/${id("workflow_id")}/runs`;
  return "/flow";
}

/**
 * "3 times" when a merged notification's title doesn't already say how many (titles like
 * "Sam added 5 tracks" carry their own count), otherwise null.
 */
export function countLabel(n: Pick<AppNotification, "count" | "title">): string | null {
  if (n.count <= 1 || /\d/.test(n.title)) return null;
  return `${n.count} times`;
}

export const CATEGORY_LABELS: Record<string, string> = {
  playlists: "Playlists",
  imports: "Imports",
  subscriptions: "Subscriptions",
  downloads: "Downloads",
  library: "Library",
  system: "System",
  account: "Account and security",
  rewind: "Rewind",
  flow: "Flow",
  scrobbling: "Scrobbling",
};

type Pages = InfiniteData<NotificationsPage, string | null>;

/** A live notification (new or merged) goes to the top of the first page, replacing its old copy. */
export function withNotification(data: Pages | undefined, n: AppNotification, unread: number, unreadOnly: boolean): Pages | undefined {
  if (!data) return data;
  const pages = data.pages.map((page) => ({ ...page, items: page.items.filter((item) => item.id !== n.id), unread_count: unread }));
  if (!unreadOnly || !n.read) pages[0] = { ...pages[0], items: [n, ...pages[0].items] };
  return { ...data, pages };
}

/** Applies read/unread to the given ids (or all) in cached pages. */
export function withRead(data: Pages | undefined, ids: string[] | "all", read: boolean, unread: number, unreadOnly: boolean): Pages | undefined {
  if (!data) return data;
  const hit = (id: string) => ids === "all" || ids.includes(id);
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      unread_count: unread,
      items: page.items.map((item) => (hit(item.id) ? { ...item, read } : item)).filter((item) => !(unreadOnly && item.read && read && hit(item.id))),
    })),
  };
}

/** Drops notifications from cached pages (deleted, or "Clear read"). */
export function without(data: Pages | undefined, keep: (n: AppNotification) => boolean, unread: number): Pages | undefined {
  if (!data) return data;
  return { ...data, pages: data.pages.map((page) => ({ ...page, unread_count: unread, items: page.items.filter(keep) })) };
}
