import { describe, expect, it } from "vitest";
import type { AppNotification } from "@/lib/api/types";
import { countLabel, insightsTarget, notificationTarget, withNotification, withRead, without } from "./notifications";

const PID = "01a21e5e-def3-7021-9082-06f69c010059";
const n = (id: string, overrides: Partial<AppNotification> = {}): AppNotification => ({
  id,
  category: "playlists",
  title: `Notification ${id}`,
  body: "",
  data: {},
  count: 1,
  read: false,
  created_at: "2026-11-28T10:00:00Z",
  updated_at: "2026-11-28T10:00:00Z",
  ...overrides,
});
const pages = (items: AppNotification[], unread = 0) => ({ pages: [{ items, next_cursor: null, unread_count: unread }], pageParams: [null] });

describe("notifications", () => {
  it("navigates by data", () => {
    expect(notificationTarget({ data: { playlist_id: PID } })).toBe(`/playlists/${PID}`);
    expect(notificationTarget({ data: { subscription_id: PID } })).toBe(`/subscriptions/${PID}`);
    expect(notificationTarget({ data: { playlist_id: "../../admin" } })).toBeNull();
    expect(notificationTarget({ data: {} })).toBeNull();
    expect(notificationTarget({ data: { kind: "recognition" } })).toBe("/library/recognition");
    expect(notificationTarget({ data: { kind: "duplicates" } })).toBe("/library/duplicates");
    expect(notificationTarget({ data: { kind: "other" } })).toBeNull();
    expect(notificationTarget({ data: { kind: "inbox", run_id: PID } })).toBe(`/library/inbox/runs/${PID}`);
    expect(notificationTarget({ data: { kind: "inbox" } })).toBe("/library/inbox");
    expect(notificationTarget({ data: { kind: "rewind", period: "2026" } })).toBe("/rewind/2026");
    expect(notificationTarget({ data: { kind: "rewind", period: "2026-11" } })).toBe("/rewind/2026-11");
    expect(notificationTarget({ data: { kind: "rewind", period: "../admin" } })).toBe("/rewind");
  });

  it("opens the compilation import, not the playlist imports, for splits (Phase 35)", () => {
    expect(notificationTarget({ category: "imports", data: { kind: "compilation", import_id: PID } })).toBe(`/compilations/${PID}`);
    expect(notificationTarget({ data: { kind: "compilation", import_id: "../admin" } })).toBe("/compilations");
    expect(notificationTarget({ category: "imports", data: { import_id: PID } })).toBe(`/imports/${PID}`);
    expect(notificationTarget({ data: { kind: "download", download_id: PID } })).toBe("/downloads");
  });

  it("opens Flow pages from flow notifications (Phase 29)", () => {
    expect(notificationTarget({ category: "flow", data: { kind: "flow_approval", approval_id: PID, execution_id: PID } })).toBe("/flow/approvals");
    expect(notificationTarget({ data: { kind: "flow_approval" } })).toBe("/flow/approvals");
    expect(notificationTarget({ category: "flow", data: { execution_id: PID, workflow_id: PID } })).toBe(`/flow/runs/${PID}`);
    expect(notificationTarget({ data: { kind: "flow", workflow_id: PID } })).toBe(`/flow/${PID}/runs`);
    expect(notificationTarget({ data: { kind: "flow", workflow_id: "../admin" } })).toBe("/flow");
    // A workflow's in-app message that mentions a playlist still opens its execution.
    expect(notificationTarget({ category: "flow", data: { playlist_id: PID, execution_id: PID } })).toBe(`/flow/runs/${PID}`);
    // Other categories are unaffected.
    expect(notificationTarget({ category: "playlists", data: { playlist_id: PID, execution_id: PID } })).toBe(`/playlists/${PID}`);
  });

  it("opens the page of a light that was paused (Phase 44)", () => {
    expect(notificationTarget({ category: "system", data: { kind: "visualizer_light", light_id: PID, code: "refused" } })).toBe(`/visualizer/lights/devices/${PID}`);
    expect(notificationTarget({ category: "system", data: { kind: "visualizer_light", light_id: "../x" } })).toBe("/visualizer/lights#devices");
  });

  it("opens the scrobbling page for an account that has to be connected again (Phase 43)", () => {
    expect(notificationTarget({ category: "scrobbling", data: { kind: "scrobbling_disconnected", account_id: PID } })).toBe("/settings/integrations/scrobbling");
  });

  it("opens what a Sonara Insights notification is about, and the overview while that page isn't built (Phase 43)", () => {
    const RUN = "01a21e5e-def3-7021-9082-06f69c010060";
    const all = () => true;
    expect(insightsTarget("report_ready", PID, RUN, all)).toBe(`/insights/reports/${PID}?run=${RUN}`);
    expect(insightsTarget("report_failed", PID, null, all)).toBe(`/insights/reports/${PID}`);
    // a run without a report: made once from a dashboard
    expect(insightsTarget("report_ready", null, RUN, all)).toBe(`/insights/reports?run=${RUN}`);
    expect(insightsTarget("export_ready", null, null, all)).toBe("/insights/exports");
    for (const event of ["achievement", "digest"]) expect(insightsTarget(event, null, null, all)).toBe("/insights/achievements");
    expect(insightsTarget("something_new", PID, RUN, all)).toBe("/insights");
    for (const event of ["report_ready", "export_ready", "digest"]) expect(insightsTarget(event, PID, RUN, () => false)).toBe("/insights");
    // ids that aren't ids lead nowhere else
    expect(notificationTarget({ category: "insights", data: { event: "report_ready", report_id: "../../admin", run_id: "x?y" } })).toMatch(/^\/insights(\/reports)?$/);
  });

  it("opens a Sonara Migration job by category, and a Sonara Storage job on its storage page (Phases 38 and 31)", () => {
    // Sonara Time Machine (Phase 41): category `timemachine` opens the center, whatever ids it carries.
    expect(notificationTarget({ category: "timemachine", data: { track_id: PID, playlist_id: PID } })).toBe("/time-machine");
    // Sonara Blend (Phase 42): the Blend, not the playlist it keeps; without one (an invitation) the list.
    expect(notificationTarget({ category: "blend", data: { blend_id: PID, playlist_id: PID } })).toBe(`/blends/${PID}`);
    expect(notificationTarget({ category: "blend", data: { kind: "invitation", playlist_id: PID } })).toBe("/blends");
    // An invitation opens among your invitations, where you decide (you aren't in that Blend yet).
    expect(notificationTarget({ category: "blend", data: { event: "invitation", blend_id: PID, invitation_id: PID } })).toBe(`/blends/invitations?blend=${PID}`);
    expect(notificationTarget({ category: "blend", data: { event: "invitation" } })).toBe("/blends/invitations");
    expect(notificationTarget({ category: "blend", data: { event: "member_joined", blend_id: PID } })).toBe(`/blends/${PID}`);
    // Phase 43: the page it's about once that page is built; `report_id` and the rest never lead anywhere else
    for (const event of ["report_ready", "report_failed", "export_ready", "achievement", "digest"]) expect(notificationTarget({ category: "insights", data: { event, report_id: PID, playlist_id: PID } })).toMatch(/^\/insights(\/|$)/);
    // Sonara Migration (services/migrate/events.notify): category `migration`, no `data.kind`.
    expect(notificationTarget({ category: "migration", data: { job_id: PID, source_id: PID, event: "completed" } })).toBe(`/migration/jobs/${PID}`);
    expect(notificationTarget({ category: "migration", data: { event: "failed" } })).toBe("/migration");
    // An export (services/migrate/exports): its own data kind, never a job page.
    expect(notificationTarget({ category: "migration", data: { kind: "migration_export", event: "export_ready", export_id: PID, format: "bundle" } })).toBe("/migration/exports");
    expect(notificationTarget({ category: "migration", data: { job_id: "../admin" } })).toBe("/migration");
    // Sonara Storage's own jobs (services/storage/jobs/common.notify_admins): category `system`, `data.kind` the job's kind.
    expect(notificationTarget({ category: "system", data: { job_id: PID, kind: "migration" } })).toBe(`/settings/storage/migrations/${PID}`);
    expect(notificationTarget({ category: "system", data: { job_id: PID, kind: "replication" } })).toBe(`/settings/storage/replications/${PID}`);
    expect(notificationTarget({ category: "system", data: { kind: "migration" } })).toBe("/settings/storage");
    expect(notificationTarget({ data: { job_id: PID, kind: "migration" } })).not.toContain("/migration/jobs/");
  });

  it("shows a count only when the title doesn't carry one", () => {
    expect(countLabel({ count: 3, title: "Sam added 5 tracks to “Road Trip”" })).toBeNull();
    expect(countLabel({ count: 3, title: "Zoey shared “Road Trip” with you" })).toBe("3 times");
    expect(countLabel({ count: 1, title: "Anything" })).toBeNull();
  });

  it("moves a live (merged) notification to the top and updates counts", () => {
    const data = pages([n("a"), n("b")], 2);
    const merged = n("b", { title: "Sam added 4 tracks", count: 2 });
    const next = withNotification(data, merged, 2, false)!;
    expect(next.pages[0].items.map((x) => x.id)).toEqual(["b", "a"]);
    expect(next.pages[0].items[0].title).toBe("Sam added 4 tracks");
    expect(next.pages[0].unread_count).toBe(2);
    expect(withNotification(undefined, merged, 1, false)).toBeUndefined();
  });

  it("marks read, drops read items from the unread list, and deletes", () => {
    const data = pages([n("a"), n("b")], 2);
    const all = withRead(data, ["a"], true, 1, false)!;
    expect(all.pages[0].items.map((x) => [x.id, x.read])).toEqual([
      ["a", true],
      ["b", false],
    ]);
    const unreadOnly = withRead(data, "all", true, 0, true)!;
    expect(unreadOnly.pages[0].items).toEqual([]);
    const cleared = without(all, (x) => !x.read, 1)!;
    expect(cleared.pages[0].items.map((x) => x.id)).toEqual(["b"]);
  });
});
