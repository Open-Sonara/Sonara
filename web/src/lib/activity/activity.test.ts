import { describe, expect, it } from "vitest";
import type { ActivityKey, ActivitySection, ActivitySummary, Permission } from "@/lib/api/types";
import {
  activityBadge,
  activityCurrent,
  activityHref,
  activityLabel,
  activityPercent,
  activityPollInterval,
  activityStatus,
  canSeeActivity,
  visibleSections,
} from "./activity";

function section(key: ActivityKey, values: Partial<ActivitySection> = {}): ActivitySection {
  return {
    key, running: 0, queued: 0, waiting: 0, attention: 0, failed_recent: 0, finished_recent: 0, current: null,
    current_detail: null, progress: null, items_done: null, paused: false, last_finished_at: null, ...values,
  };
}

const summary = (...sections: ActivitySection[]): ActivitySummary => ({ active: 0, attention: 0, sections });
const who = (...permissions: Permission[]) => ({ permissions });

describe("activity sections", () => {
  it("keeps downloads and scans, and the others only while something happens", () => {
    const shown = visibleSections(
      summary(section("downloads"), section("scans"), section("imports"), section("subscriptions", { queued: 1 }),
        section("automations", { attention: 1 }), section("backups", { failed_recent: 1 }), section("inbox", { finished_recent: 4 })),
    );
    expect(shown.map((s) => s.key)).toEqual(["downloads", "scans", "subscriptions", "automations", "backups"]);
  });

  it("links each row to its page, approvals first when they wait", () => {
    const manager = who("library.manage");
    expect(activityHref(section("downloads"), manager)).toBe("/downloads");
    expect(activityHref(section("scans"), manager)).toBe("/settings/library");
    expect(activityHref(section("scans"), who("library.scan"))).toBeNull();
    expect(activityHref(section("subscriptions"), manager)).toBe("/imports?tab=subscriptions");
    expect(activityHref(section("automations"), manager)).toBe("/flow/runs");
    expect(activityHref(section("automations", { attention: 2 }), manager)).toBe("/flow/approvals");
    expect(activityHref(section("storage", { running: 1 }), manager)).toBe("/settings/storage/migrations");
    expect(activityHref(section("storage", { running: 1, attention: 2 }), manager)).toBe("/settings/storage/migrations");
    expect(activityHref(section("storage", { attention: 2 }), manager)).toBe("/settings/storage/integrity");
  });

  it("shows storage jobs only while they run, wait or failed", () => {
    expect(visibleSections(summary(section("storage"))).map((s) => s.key)).toEqual([]);
    expect(visibleSections(summary(section("storage", { attention: 1 }))).map((s) => s.key)).toEqual(["storage"]);
  });

  it("is offered to people with any background work to see", () => {
    expect(canSeeActivity(who("library.view", "library.stream"))).toBe(false);
    expect(canSeeActivity(who("imports.create"))).toBe(true);
    expect(canSeeActivity(who("storage.manage"))).toBe(true);
    expect(canSeeActivity(null)).toBe(false);
  });
});

describe("activity status", () => {
  const now = new Date("2026-11-30T12:00:00Z");

  it("describes downloads", () => {
    expect(activityStatus(section("downloads"), now)).toBe("Nothing downloading");
    expect(activityStatus(section("downloads", { finished_recent: 12 }), now)).toBe("Nothing downloading · 12 finished in the last day");
    expect(activityStatus(section("downloads", { running: 2, queued: 1500, waiting: 3, attention: 1, failed_recent: 1 }), now)).toBe(
      "2 downloading · 1,500 queued · 1 to approve · 2 waiting · 1 download failed in the last day",
    );
    expect(activityStatus(section("downloads", { queued: 4, paused: true }), now)).toBe("Paused · 4 queued");
  });

  it("describes scans", () => {
    expect(activityStatus(section("scans"), now)).toBe("No scans yet");
    expect(activityStatus(section("scans", { running: 1, items_done: 1234 }), now)).toBe("Scanning every library · 1,234 files checked");
    expect(activityStatus(section("scans", { running: 1, current: "Music", items_done: 1 }), now)).toBe("Scanning Music · 1 file checked");
    expect(activityStatus(section("scans", { queued: 1, failed_recent: 2 }), now)).toBe("1 waiting · 2 scans failed in the last day");
    expect(activityStatus(section("scans", { last_finished_at: "2026-11-30T10:00:00Z" }), now)).toMatch(/^Last scan finished 2 hours ago$/);
  });

  it("names the one thing running, and counts several", () => {
    expect(activityStatus(section("imports", { running: 1, current: "Road trip", queued: 2 }), now)).toBe("Matching “Road trip” · 2 queued");
    expect(activityStatus(section("imports", { running: 2, current: "Road trip" }), now)).toBe("2 matching");
    expect(activityStatus(section("subscriptions", { running: 1, current: "Daily mix" }), now)).toBe("Syncing Daily mix");
    expect(activityStatus(section("automations", { attention: 1, running: 1, current: "Tidy up", waiting: 2 }), now)).toBe(
      "1 approval waiting for you · Running Tidy up · 2 waiting",
    );
    expect(activityStatus(section("backups", { running: 1 }), now)).toBe("Backing up");
    expect(activityStatus(section("inbox", { failed_recent: 1 }), now)).toBe("1 run failed in the last day");
  });

  it("describes storage jobs: the running one by name with its share done, then what waits and failed", () => {
    expect(activityStatus(section("storage", { running: 1, current: "Moving 1,204 files to Archive", progress: 0.34 }), now)).toBe("Moving 1,204 files to Archive · 34%");
    expect(activityStatus(section("storage", { running: 1, current: "Copy to Backup B2" }), now)).toBe("Copy to Backup B2");
    expect(activityStatus(section("storage", { running: 1 }), now)).toBe("1 storage job running");
    expect(activityStatus(section("storage", { running: 2, current: "x", progress: 0.5, queued: 3 }), now)).toBe("2 storage jobs running · 3 waiting");
    expect(activityStatus(section("storage", { attention: 2, failed_recent: 1 }), now)).toBe("2 integrity checks failed in the last day · 1 job failed in the last day");
    expect(activityStatus(section("storage", { finished_recent: 2 }), now)).toBe("2 finished in the last day");
  });

  it("shows the download in progress with its share done", () => {
    const downloading = section("downloads", { running: 1, current: "Midnight City", current_detail: "M83", progress: 0.426 });
    expect(activityCurrent(downloading)).toBe("Midnight City — M83");
    expect(activityPercent(downloading)).toBe(43);
    expect(activityCurrent(section("downloads", { current: "Old" }))).toBeNull();
    expect(activityPercent(section("scans", { running: 1 }))).toBeNull();
  });
});

describe("activity button", () => {
  it("labels and badges what's in progress", () => {
    expect(activityLabel(0, 0)).toBe("Activity");
    expect(activityLabel(3, 1)).toBe("Activity, 3 in progress, 1 waiting for you");
    expect(activityBadge(7)).toBe("7");
    expect(activityBadge(120)).toBe("99+");
  });

  it("polls quickly only while something runs", () => {
    expect(activityPollInterval(undefined)).toBe(30_000);
    expect(activityPollInterval(summary(section("downloads", { queued: 3 })))).toBe(10_000);
    expect(activityPollInterval(summary(section("downloads", { queued: 3 }), section("scans", { running: 1 })))).toBe(3_000);
  });
});
