/**
 * The activity button in the top bar: what runs in the background (GET /me/activity), one row per kind of work,
 * each leading to its page. Downloads and library scans always have a row (when you may see them); the others only
 * while something runs, waits, needs you or failed in the last day.
 */
import type { ActivityKey, ActivitySection, ActivitySummary, Permission, User } from "@/lib/api/types";
import { hasAnyPermission, hasPermission } from "@/lib/auth/permissions";
import { formatRelativeTime } from "@/lib/utils/format";

type Who = Pick<User, "permissions"> | null | undefined;

/** Anyone with one of these has at least one section (the server decides which). */
export const ACTIVITY_PERMISSIONS: readonly Permission[] = [
  "acquisition.request", "library.scan", "imports.create", "library.manage", "flow.use", "flow.manage", "system.manage",
  "storage.manage",
];

export function canSeeActivity(user: Who): boolean {
  return hasAnyPermission(user, ACTIVITY_PERMISSIONS);
}

export const ACTIVITY_TITLES: Record<ActivityKey, string> = {
  downloads: "Downloads",
  scans: "Library scans",
  imports: "Imports",
  subscriptions: "Subscriptions",
  inbox: "Inbox",
  compilations: "Compilations",
  automations: "Automations",
  backups: "Backups",
  storage: "Storage jobs",
};

const ALWAYS: ReadonlySet<ActivityKey> = new Set(["downloads", "scans"]);

export function isBusy(s: ActivitySection): boolean {
  return s.running + s.queued + s.waiting + s.attention + s.failed_recent > 0;
}

export function visibleSections(summary: ActivitySummary): ActivitySection[] {
  return summary.sections.filter((s) => ALWAYS.has(s.key) || isBusy(s));
}

/** Where a row leads; null when there's no page this person can open (scans without `library.manage`). */
export function activityHref(s: ActivitySection, user: Who): string | null {
  switch (s.key) {
    case "downloads":
      return "/downloads";
    case "scans":
      return hasPermission(user, "library.manage") ? "/settings/library" : null;
    case "imports":
      return "/imports";
    case "subscriptions":
      return "/imports?tab=subscriptions";
    case "compilations":
      return "/compilations";
    case "inbox":
      return "/library/inbox";
    case "automations":
      return s.attention > 0 ? "/flow/approvals" : "/flow/runs";
    case "backups":
      return "/settings/backups";
    case "storage":
      // Failed integrity checks with nothing moving: the integrity results; otherwise the migrations.
      return s.attention > 0 && s.running + s.queued === 0 ? "/settings/storage/integrity" : "/settings/storage/migrations";
  }
}

const num = (n: number) => n.toLocaleString("en-US");
const count = (n: number, one: string, many: string) => `${num(n)} ${n === 1 ? one : many}`;
const failed = (n: number, one: string, many: string) => `${count(n, one, many)} failed in the last day`;

/** One line about a section: what runs, what waits, what failed lately; or when it last ran. */
export function activityStatus(s: ActivitySection, now: Date = new Date()): string {
  const parts: string[] = [];
  const single = s.running === 1 && s.current;
  switch (s.key) {
    case "downloads": {
      if (s.running) parts.push(`${num(s.running)} downloading`);
      if (s.queued) parts.push(`${num(s.queued)} queued`);
      if (s.attention) parts.push(`${num(s.attention)} to approve`);
      if (s.waiting > s.attention) parts.push(`${num(s.waiting - s.attention)} waiting`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "download", "downloads"));
      if (!parts.length) {
        parts.push("Nothing downloading");
        if (s.finished_recent) parts.push(`${num(s.finished_recent)} finished in the last day`);
      }
      if (s.paused) parts.unshift("Paused");
      break;
    }
    case "scans": {
      if (s.running) {
        const what = single ? `Scanning ${s.current}` : s.running === 1 ? "Scanning every library" : `${num(s.running)} scans running`;
        parts.push(s.running === 1 && s.items_done ? `${what} · ${count(s.items_done, "file", "files")} checked` : what);
      }
      if (s.queued) parts.push(`${num(s.queued)} waiting`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "scan", "scans"));
      if (!parts.length) parts.push(s.last_finished_at ? `Last scan finished ${formatRelativeTime(s.last_finished_at, now)}` : "No scans yet");
      break;
    }
    case "imports":
      if (s.running) parts.push(single ? `Matching “${s.current}”` : `${num(s.running)} matching`);
      if (s.queued) parts.push(`${num(s.queued)} queued`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "import", "imports"));
      break;
    case "subscriptions":
      if (s.running) parts.push(single ? `Syncing ${s.current}` : `${num(s.running)} syncing`);
      if (s.queued) parts.push(`${num(s.queued)} waiting to sync`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "sync", "syncs"));
      break;
    case "compilations":
      if (s.running) parts.push(single ? `Processing “${s.current}”` : `${num(s.running)} processing`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "import", "imports"));
      break;
    case "inbox":
      if (s.running) parts.push("Sorting new files");
      if (s.queued) parts.push(`${num(s.queued)} waiting`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "run", "runs"));
      break;
    case "automations":
      if (s.attention) parts.push(`${count(s.attention, "approval", "approvals")} waiting for you`);
      if (s.running) parts.push(single ? `Running ${s.current}` : `${num(s.running)} running`);
      if (s.queued) parts.push(`${num(s.queued)} starting`);
      if (s.waiting) parts.push(`${num(s.waiting)} waiting`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "run", "runs"));
      break;
    case "backups":
      if (s.running) parts.push("Backing up");
      if (s.queued) parts.push("Backup queued");
      if (s.failed_recent) parts.push(failed(s.failed_recent, "backup", "backups"));
      break;
    case "storage": {
      // `current` is the running job's name, e.g. "Moving 1,204 files to Archive"; `progress` its share of the bytes.
      if (s.running) {
        const percent = activityPercent(s);
        const what = single ? (s.current as string) : `${count(s.running, "storage job", "storage jobs")} running`;
        parts.push(s.running === 1 && percent !== null ? `${what} · ${percent}%` : what);
      }
      if (s.queued) parts.push(`${num(s.queued)} waiting`);
      if (s.attention) parts.push(`${count(s.attention, "integrity check", "integrity checks")} failed in the last day`);
      if (s.failed_recent) parts.push(failed(s.failed_recent, "job", "jobs"));
      break;
    }
  }
  if (!parts.length) parts.push(s.finished_recent ? `${num(s.finished_recent)} finished in the last day` : "Nothing running");
  return parts.join(" · ");
}

/** The download in progress ("Title — Artist"); the other sections say what runs in their status line. */
export function activityCurrent(s: ActivitySection): string | null {
  if (s.key !== "downloads" || !s.running || !s.current) return null;
  return s.current_detail ? `${s.current} — ${s.current_detail}` : s.current;
}

/** 0–100 for the running item's bar, or null when it doesn't report progress. */
export function activityPercent(s: ActivitySection): number | null {
  if (!s.running || s.progress === null || !Number.isFinite(s.progress)) return null;
  return Math.max(0, Math.min(100, Math.round(s.progress * 100)));
}

export function activityLabel(active: number, attention: number): string {
  const parts = ["Activity"];
  if (active) parts.push(`${num(active)} in progress`);
  if (attention) parts.push(`${num(attention)} waiting for you`);
  return parts.join(", ");
}

export function activityBadge(active: number): string {
  return active > 99 ? "99+" : String(active);
}

/** Every 3 seconds while something runs, 10 while something only waits its turn, 30 otherwise. */
export function activityPollInterval(summary: ActivitySummary | undefined): number {
  const sections = summary?.sections ?? [];
  if (sections.some((s) => s.running > 0)) return 3_000;
  if (sections.some((s) => s.queued > 0)) return 10_000;
  return 30_000;
}
