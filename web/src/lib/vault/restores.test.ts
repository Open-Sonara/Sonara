import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { planItem, previewReady, R_IDS, restore } from "@/components/vault/recovery/restore-fixtures";
import { vaultKeys } from "./realtime";
import {
  CONFLICT_POLICIES,
  POLICY_TEXT,
  cancellable,
  cleanDecisions,
  decisionsFor,
  durationText,
  hasWorkflows,
  inProgress,
  matchText,
  restoreKeys,
  restoreStateLabel,
  restoresApi,
  resultCounts,
  selectionText,
  startRefusal,
  startable,
  stateTone,
  undecided,
  unavailableText,
  undoRefusal,
} from "./restores";

describe("restore client", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ id: R_IDS.restore }), { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  afterEach(() => vi.unstubAllGlobals());

  const call = (n = 0) => vi.mocked(fetch).mock.calls[n];

  it("previews from a point and starts with the decisions", async () => {
    await restoresApi.preview({ point_id: R_IDS.point, selection: { items: [{ type: "playlist", id: R_IDS.playlist }], options: { include_tracks: true } }, conflict_policy: "ask" });
    expect(String(call()?.[0])).toBe("/api/v1/vault/restores/preview");
    expect(JSON.parse(String((call()?.[1] as RequestInit).body))).toEqual({
      point_id: R_IDS.point,
      source: "point",
      selection: { items: [{ type: "playlist", id: R_IDS.playlist }], options: { include_tracks: true } },
      conflict_policy: "ask",
    });
    await restoresApi.start(R_IDS.restore, { [`playlist:${R_IDS.playlist}`]: "copy" });
    expect(String(call(1)?.[0])).toBe("/api/v1/vault/restores");
    expect(JSON.parse(String((call(1)?.[1] as RequestInit).body))).toEqual({ restore_id: R_IDS.restore, decisions: { [`playlist:${R_IDS.playlist}`]: "copy" } });
    await restoresApi.undo(R_IDS.restore);
    expect(String(call(2)?.[0])).toBe(`/api/v1/vault/restores/${R_IDS.restore}/undo`);
    await restoresApi.cancel(R_IDS.restore);
    expect(String(call(3)?.[0])).toBe(`/api/v1/vault/restores/${R_IDS.restore}/cancel`);
  });

  it("keeps its queries where the vault.restore events reach them", () => {
    expect(restoreKeys.list(null).slice(0, 2)).toEqual([...vaultKeys.restores]);
    expect(restoreKeys.one(R_IDS.restore)).toEqual([...vaultKeys.restore(R_IDS.restore)]);
  });
});

describe("restore logic", () => {
  it("explains all six policies, missing only first", () => {
    expect(CONFLICT_POLICIES[0]).toBe("missing_only");
    for (const policy of CONFLICT_POLICIES) expect(POLICY_TEXT[policy].description.length).toBeGreaterThan(20);
  });

  it("names a restore's state, including the preview's", () => {
    expect(restoreStateLabel(restore({ preview: { state: "preparing" } }))).toBe("Preparing the preview");
    expect(restoreStateLabel(restore())).toBe("Ready to start");
    expect(restoreStateLabel(restore({ preview: { state: "failed", error: "No index." } }))).toBe("Preview failed");
    expect(stateTone(restore({ preview: { state: "failed", error: "x" } }))).toBe("bad");
    expect(restoreStateLabel(restore({ state: "ready" }))).toBe("Starting");
    expect(restoreStateLabel(restore({ state: "partial" }))).toBe("Partly finished");
    expect(inProgress(restore({ preview: { state: "preparing" } }))).toBe(true);
    expect(inProgress(restore())).toBe(false);
    expect(inProgress(restore({ state: "ready" }))).toBe(true);
    expect(startable(restore())).toBe(true);
    expect(startable(restore({ state: "expired" }))).toBe(false);
    // a ready preview simply expires; it isn't cancelled
    expect(cancellable(restore())).toBe(false);
    expect(cancellable(restore({ state: "running" }))).toBe(true);
  });

  it("asks for a decision on each conflict with “ask”, and sends only conflicts’ decisions", () => {
    const exists = planItem({ status: "exists", action: "ask" });
    const missing = planItem({ key: "playlist:p", type: "playlist", id: "p", status: "missing" });
    const preview = previewReady({ items: [exists, missing], needs_decisions: true });
    expect(undecided(preview, {})).toEqual([exists.key]);
    expect(undecided(preview, { [exists.key]: "keep_current" })).toEqual([]);
    expect(cleanDecisions(preview, { [exists.key]: "copy", [missing.key]: "skip" })).toEqual({ [exists.key]: "copy" });
    expect(undecided(previewReady({ items: [exists] }), {})).toEqual([]);
  });

  it("never offers to copy a Blend", () => {
    expect(decisionsFor("playlist")).toContain("copy");
    expect(decisionsFor("blend")).toEqual(["missing_only", "keep_current", "merge", "use_backup", "skip"]);
  });

  it("counts outcomes the way the server does", () => {
    expect(
      resultCounts({
        entities: { a: { outcome: "restored" }, b: { outcome: "merged" }, c: { outcome: "kept_current" }, d: { outcome: "not_restored" }, e: { outcome: "failed" } },
      }),
    ).toEqual({ restored: 2, skipped: 2, failed: 1 });
    expect(resultCounts(null)).toEqual({ restored: 0, skipped: 0, failed: 0 });
  });

  it("says why files can't be restored and how something matched", () => {
    expect(unavailableText("not_in_point")).toBe("not in this recovery point");
    expect(unavailableText("not_stored:uploading")).toBe("not stored with the point (uploading)");
    expect(unavailableText("object_missing")).toBe("its stored copy is missing");
    expect(matchText(planItem({ status: "matches", match: { method: "isrc" } }))).toBe("It matches a current recording by the same ISRC.");
    expect(matchText(planItem())).toBeNull();
  });

  it("notes workflows, selections, refusals and durations", () => {
    expect(hasWorkflows(previewReady({ items: [planItem({ key: "workflow:w", type: "workflow", id: "w" })] }))).toBe(true);
    expect(hasWorkflows(previewReady())).toBe(false);
    expect(selectionText({ items: [{ type: "recording", id: "1" }, { type: "recording", id: "2" }, { type: "playlist", id: "3" }] })).toBe("2 recordings, 1 playlist");
    expect(selectionText({ items: [{ type: "settings", id: "playback" }] })).toBe("1 settings group");
    expect(startRefusal("expired")).toMatch(/expired/);
    expect(undoRefusal("nothing_to_undo")).toMatch(/nothing to put back/);
    expect(undoRefusal("other")).toBeNull();
    expect(durationText(42)).toBe("42 s");
    expect(durationText(185)).toBe("3 min 5 s");
    expect(durationText(3840)).toBe("1 h 4 min");
    expect(durationText(null)).toBeNull();
  });
});
