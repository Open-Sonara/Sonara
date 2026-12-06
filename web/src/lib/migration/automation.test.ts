import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  activationText,
  chosenEvents,
  defaultWorkflowIds,
  effectLabels,
  type FollowupPreview,
  type FollowupWorkflow,
  followupDue,
  followupResultText,
  hasFollowup,
  heldBackText,
  migrationAutomationApi,
  migrationAutomationKeys,
  monitoringItemsText,
  monitoringReviewable,
  parsePlanPreset,
  parseTemplateRef,
  presetProblemLines,
  qualityAnalysisText,
  requestsText,
  waitingKinds,
  windowText,
} from "./automation";
import { migrationKeys } from "./api";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const read = (method: string) => (path: string) => {
    calls.push({ method, path });
    return Promise.resolve({});
  };
  const write = (method: string) => (path: string, body?: unknown) => {
    calls.push({ method, path, ...(body !== undefined ? { body } : {}) });
    return Promise.resolve({});
  };
  return { api: { get: read("get"), delete: read("delete"), post: write("post"), put: write("put"), patch: write("patch") } };
});

beforeEach(() => {
  calls.length = 0;
});

const JOB = "0193a2b4-0000-7000-8000-000000000001";
const PLAN = "0193a2b4-0000-7000-8000-000000000002";
const W1 = "0193a2b4-0000-7000-8000-0000000000a1";
const W2 = "0193a2b4-0000-7000-8000-0000000000a2";
const W3 = "0193a2b4-0000-7000-8000-0000000000a3";

function workflow(over: Partial<FollowupWorkflow>): FollowupWorkflow {
  return {
    id: W1, name: "Liked → playlist", scope: "personal", owner_id: null, event_types: ["track.liked"], events: 0, can_approve: true,
    acquires: false, replicates: false, monitors: false, notifies: false, destructive: false, ...over,
  };
}

function preview(over: Partial<FollowupPreview> = {}): FollowupPreview {
  return {
    job_id: JOB, state: "completed", policy: "defer", finished: true, reviewed_at: null, can_review: true,
    events: { stored: 7, pending: 7, replayed: 0, not_kept: 0, deferred: { "track.liked": 5, "artist.followed": 2 }, suppressed: {} },
    event_types: [
      { event_type: "track.liked", label: "Liked tracks", pending: 5, people: 1 },
      { event_type: "artist.followed", label: "Followed artists", pending: 2, people: 1 },
    ],
    workflows: [
      workflow({ id: W1, event_types: ["track.liked"], events: 5 }),
      workflow({ id: W2, name: "Follow → monitor", event_types: ["artist.followed"], events: 2, monitors: true }),
      workflow({ id: W3, name: "Someone else's", event_types: ["track.liked", "artist.followed"], events: 7, can_approve: false }),
    ],
    monitoring: {}, replay_limit: 500, max_deferred: 10000, ...over,
  };
}

describe("migration automation client", () => {
  it("calls the documented endpoints with their bodies", async () => {
    await migrationAutomationApi.followup(JOB);
    await migrationAutomationApi.approveFollowup(JOB, { workflow_ids: [W1], discard: true });
    await migrationAutomationApi.approveFollowup(JOB, { workflow_ids: [] });
    await migrationAutomationApi.monitoring(JOB);
    await migrationAutomationApi.activateMonitoring(JOB);
    await migrationAutomationApi.activateMonitoring(JOB, []);
    await migrationAutomationApi.activateMonitoring(JOB, ["artists", "subscriptions"]);
    await migrationAutomationApi.qualityAnalysis(JOB);
    await migrationAutomationApi.qualityAnalysis(JOB, 50);
    await migrationAutomationApi.applyTemplate(PLAN, { format: "sonara-migration-plan" });
    await migrationAutomationApi.applyTemplate(PLAN, { format: "sonara-migration-plan" }, "io.github.open-sonara.plan.plex-to-sonara@1.0.0");
    expect(calls).toEqual([
      { method: "get", path: `/migration/jobs/${JOB}/followup` },
      { method: "post", path: `/migration/jobs/${JOB}/followup`, body: { selection: { workflow_ids: [W1], discard: true } } },
      { method: "post", path: `/migration/jobs/${JOB}/followup`, body: { selection: { workflow_ids: [] } } },
      { method: "get", path: `/migration/jobs/${JOB}/monitoring` },
      { method: "post", path: `/migration/jobs/${JOB}/monitoring`, body: {} },
      { method: "post", path: `/migration/jobs/${JOB}/monitoring`, body: {} },
      { method: "post", path: `/migration/jobs/${JOB}/monitoring`, body: { kinds: ["artists", "subscriptions"] } },
      { method: "post", path: `/migration/jobs/${JOB}/quality-analysis`, body: {} },
      { method: "post", path: `/migration/jobs/${JOB}/quality-analysis`, body: { batch: 50 } },
      { method: "post", path: `/migration/plans/${PLAN}/template`, body: { content: { format: "sonara-migration-plan" } } },
      {
        method: "post",
        path: `/migration/plans/${PLAN}/template`,
        body: { content: { format: "sonara-migration-plan" }, ref: "io.github.open-sonara.plan.plex-to-sonara@1.0.0" },
      },
    ]);
  });

  it("keeps its query keys under the job's, so the real-time refresh reaches them", () => {
    const job = migrationKeys.job(JOB);
    expect(migrationAutomationKeys.followup(JOB).slice(0, job.length)).toEqual([...job]);
    expect(migrationAutomationKeys.monitoring(JOB).slice(0, job.length)).toEqual([...job]);
  });
});

describe("which jobs have a follow-up", () => {
  const job = { kind: "import" as const, approved_at: "2026-12-06T10:00:00Z", state: "completed" as const, followup_reviewed_at: null };

  it("approved imports and syncs only", () => {
    expect(hasFollowup(job)).toBe(true);
    expect(hasFollowup({ ...job, kind: "sync" })).toBe(true);
    expect(hasFollowup({ ...job, kind: "rollback" })).toBe(false);
    expect(hasFollowup({ ...job, kind: "export_bundle" })).toBe(false);
    expect(hasFollowup({ ...job, approved_at: null })).toBe(false);
  });

  it("is due once the job stopped and nobody reviewed it", () => {
    expect(followupDue(job)).toBe(true);
    expect(followupDue({ ...job, state: "completed_with_errors" })).toBe(true);
    expect(followupDue({ ...job, state: "cancelled" })).toBe(true);
    expect(followupDue({ ...job, state: "running" })).toBe(false);
    expect(followupDue({ ...job, state: "ready" })).toBe(false);
    expect(followupDue({ ...job, followup_reviewed_at: "2026-12-06T11:00:00Z" })).toBe(false);
    expect(monitoringReviewable({ ...job, state: "failed" })).toBe(true);
    expect(monitoringReviewable({ ...job, state: "paused" })).toBe(false);
  });
});

describe("follow-up text", () => {
  it("says what was held back", () => {
    expect(heldBackText(preview())).toBe("7 events held for review.");
    expect(heldBackText({ policy: "suppress", events: { ...preview().events, deferred: {}, suppressed: { "track.liked": 1 } } })).toBe("1 event not passed on.");
    expect(heldBackText({ policy: "defer", events: { ...preview().events, not_kept: 1200 } })).toBe(
      "7 events held for review, 1,200 more events counted but not kept (past the limit per migration).",
    );
    expect(heldBackText({ policy: "allow_all", events: { ...preview().events, deferred: {}, suppressed: {} } })).toBe("Nothing was held back.");
  });

  it("labels what a workflow does", () => {
    expect(effectLabels(workflow({}))).toEqual([]);
    expect(effectLabels(workflow({ destructive: true, acquires: true, notifies: true })).map((e) => [e.label, e.tone])).toEqual([
      ["Replaces or deletes", "bad"],
      ["Downloads music", "warning"],
      ["Sends notifications", "neutral"],
    ]);
  });

  it("checks only the workflows the person may approve, and counts each event once", () => {
    const p = preview();
    expect(defaultWorkflowIds(p.workflows)).toEqual([W1, W2]);
    expect(chosenEvents(p, [W1])).toBe(5);
    expect(chosenEvents(p, [W1, W2])).toBe(7);
    // two workflows on the same type: the events still replay once
    expect(chosenEvents(p, [W1, W3])).toBe(7);
    expect(chosenEvents(p, [])).toBe(0);
  });

  it("says what the approval did", () => {
    expect(followupResultText({ replayed: 5, remaining: 0, discarded: 0 })).toBe("Ran the chosen automations on 5 events.");
    expect(followupResultText({ replayed: 0, remaining: 0, discarded: 2 })).toBe("Reviewed without running any automation; 2 events discarded.");
    expect(followupResultText({ replayed: 500, remaining: 1, discarded: 0 })).toBe("Ran the chosen automations on 500 events; 1 event left for the next batch.");
  });
});

describe("imported monitoring text", () => {
  it("lists the kinds with something in them", () => {
    expect(monitoringItemsText({ artists: 3, releases: 0, subscriptions: 1 })).toBe("3 monitored artists, 1 playlist subscription");
    expect(monitoringItemsText({})).toBe("nothing");
    expect(waitingKinds({ artists: 3, profiles: 2, targets: 0, collections: 1 })).toEqual(["artists", "collections"]);
  });

  it("writes the stagger window in days and hours", () => {
    expect(windowText(84)).toBe("3 days 12 hours");
    expect(windowText(48)).toBe("2 days");
    expect(windowText(1)).toBe("1 hour");
    expect(windowText(0)).toBe("0 hours");
    expect(windowText(-3)).toBe("0 hours");
  });

  it("says the request cost as an estimate against the server's budget", () => {
    const requests = { first_checks: 1240, per_week: 350, per_day: 50, daily_budget: 5000, used_today: 12, estimate: true };
    expect(requestsText({ requests, stagger: { window_hours: 84, per_call: 200, refresh_interval_hours: 168 } })).toBe(
      "About 1,240 catalog requests for the first checks, spread over 3 days 12 hours, then about 350 a week (50 a day). The server allows 5,000 a day and has used 12 today.",
    );
    expect(requestsText({ requests: { ...requests, first_checks: 1, per_week: 0 }, stagger: { window_hours: 6, per_call: 200, refresh_interval_hours: 168 } })).toBe(
      "About 1 catalog request for the first checks, spread over 6 hours. The server allows 5,000 a day and has used 12 today.",
    );
  });

  it("says what activation did", () => {
    const none = { artists: 0, releases: 0, targets: 0, subscriptions: 0, collections: 0 };
    expect(activationText({ activated: { ...none, artists: 2, subscriptions: 1 }, limited: 0, failed: [], remaining: 0 })).toBe("Started 2 monitored artists, 1 playlist subscription.");
    expect(activationText({ activated: none, limited: 3, failed: [{ kind: "targets", id: JOB, reason: "gone" }], remaining: 4 })).toBe(
      "Nothing was started; 3 items over a limit stayed paused; 1 item couldn’t start; 4 items left: start the next batch.",
    );
  });

  it("says what the quality analysis request did", () => {
    expect(qualityAnalysisText({ job_id: JOB, requested: 2, analysis: { files: 5 } })).toBe("Asked Sonara Quality to analyze 2 files of the 5 imported files.");
    expect(qualityAnalysisText({ job_id: JOB, requested: 1, analysis: {} })).toBe("Asked Sonara Quality to analyze 1 file.");
    expect(qualityAnalysisText({ job_id: JOB, requested: 0, analysis: { files: 5 } })).toBe("All 5 imported files were already asked for or analyzed.");
    expect(qualityAnalysisText({ job_id: JOB, requested: 0, analysis: {} })).toBe("This migration brought in no audio files to analyze.");
  });
});

describe("plan presets", () => {
  const good = { format: "sonara-migration-plan", format_version: 1, name: "Plex to Sonara", plan: { categories: {} } };

  it("reads a preset file or says why it isn't one", () => {
    expect(parsePlanPreset(JSON.stringify(good))).toEqual({ preset: good });
    expect(parsePlanPreset("{not json")).toEqual({ error: "This file isn’t JSON." });
    expect(parsePlanPreset("[1]")).toEqual({ error: "This file isn’t a migration plan." });
    expect(parsePlanPreset("null")).toEqual({ error: "This file isn’t a migration plan." });
    expect(parsePlanPreset(JSON.stringify({ ...good, format: "sonara-flow-workflow" }))).toEqual({
      error: "This isn’t a Sonara migration plan (its format isn’t “sonara-migration-plan”).",
    });
    expect(parsePlanPreset(JSON.stringify({ ...good, name: "  " }))).toEqual({ error: "The plan has no name." });
    expect(parsePlanPreset(JSON.stringify({ ...good, plan: [] }))).toEqual({ error: "The file has no plan settings." });
  });

  it("splits a template reference", () => {
    expect(parseTemplateRef("io.github.open-sonara.plan.plex-to-sonara@1.0.0")).toEqual({ id: "io.github.open-sonara.plan.plex-to-sonara", version: "1.0.0" });
    expect(parseTemplateRef("io.github.open-sonara.plan.plex-to-sonara")).toEqual({ id: "io.github.open-sonara.plan.plex-to-sonara", version: null });
    expect(parseTemplateRef("plan@")).toEqual({ id: "plan", version: null });
    expect(parseTemplateRef(null)).toBeNull();
  });

  it("turns a 422's fields into lines", () => {
    expect(presetProblemLines({ "content.plan.matching.api_key": ["plan templates never hold credentials"], "content.min_sonara": ["needs 99.0.0", "too new"] })).toEqual([
      "plan.matching.api_key: plan templates never hold credentials",
      "min_sonara: needs 99.0.0",
      "min_sonara: too new",
    ]);
    expect(presetProblemLines({})).toEqual([]);
  });
});
