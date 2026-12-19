import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BIN_IDS, binEntry, conflict } from "@/components/vault/recovery/recycle-fixtures";
import {
  bulkConfirmCount,
  childrenText,
  confirmMatches,
  deletedByText,
  entryActions,
  expiryText,
  mediaStateLabel,
  purgeRefusal,
  recycleApi,
  recycleKeys,
  restoreRefusal,
  resultSummary,
  subjectText,
  type BinViewer,
} from "./recycle";
import { vaultKeys } from "./realtime";

const owner: BinViewer = { id: BIN_IDS.me, use: true, restore: false, manage: false };
const restorer: BinViewer = { id: BIN_IDS.other, use: true, restore: true, manage: false };
const manager: BinViewer = { id: BIN_IDS.other, use: true, restore: true, manage: true };

describe("recycle bin client", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ items: [], next_cursor: null }), { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  afterEach(() => vi.unstubAllGlobals());

  it("keeps every key under the bin's realtime key", () => {
    for (const key of [recycleKeys.list({}), recycleKeys.entry("x"), recycleKeys.preview("x"), recycleKeys.retention, recycleKeys.records(null), recycleKeys.privacy(null)]) {
      expect(key.slice(0, 2)).toEqual([...vaultKeys.bin]);
    }
  });

  it("leaves the default state out of the list's query and passes the cursor", async () => {
    await recycleApi.list({ state: "open", entity_type: "album", q: "road" }, "c1");
    const url = String(vi.mocked(fetch).mock.calls[0]?.[0]);
    expect(url).toContain("/api/v1/vault/recycle-bin?");
    expect(url).toContain("entity_type=album");
    expect(url).toContain("q=road");
    expect(url).toContain("cursor=c1");
    expect(url).not.toContain("state=");
  });

  it("reads the retention route, not an entry called retention", async () => {
    await recycleApi.retention();
    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe("/api/v1/vault/recycle-bin/retention");
  });
});

describe("what an entry offers", () => {
  it("lets owners restore and delete their own things", () => {
    expect(entryActions(binEntry(), owner)).toEqual({ restore: true, restoreCopy: false, purge: true });
  });

  it("lets restorers bring library items back but not delete them", () => {
    const track = binEntry({ entity_type: "track", owner_id: null, personal: false });
    expect(entryActions(track, restorer)).toEqual({ restore: true, restoreCopy: false, purge: false });
    expect(entryActions(track, manager).purge).toBe(true);
  });

  it("offers nothing once it left the bin, and no restore when it can't come back", () => {
    expect(entryActions(binEntry({ state: "restored" }), manager)).toEqual({ restore: false, restoreCopy: false, purge: false });
    expect(entryActions(binEntry({ restorable: false, copy_possible: true }), owner)).toEqual({ restore: false, restoreCopy: true, purge: true });
    expect(entryActions(binEntry({ state: "expired", entity_type: "album", owner_id: null }), manager)).toEqual({ restore: true, restoreCopy: false, purge: true });
  });
});

describe("refusals", () => {
  it("explains a name conflict and whether a copy works", () => {
    const refusal = restoreRefusal(conflict("A playlist with that name exists.", { reason: "conflict", copy_possible: true }), "playlist");
    expect(refusal?.copyPossible).toBe(true);
    expect(refusal?.title).toBe("Something else took the playlist’s place");
    expect(refusal?.text).toContain("restore it as a copy");
    expect(restoreRefusal(conflict("x", { reason: "conflict", copy_possible: false }))?.text).toContain("Rename or remove that one first");
  });

  it("explains the other restore reasons with the server's message", () => {
    expect(restoreRefusal(conflict("Its folder is gone.", { reason: "missing_reference" }))?.text).toMatch(/^Its folder is gone\. Restore what it belonged to first/);
    expect(restoreRefusal(conflict("The library is offline.", { reason: "library_unavailable" }))?.title).toBe("Its library isn’t available");
    expect(restoreRefusal(conflict("Permission denied.", { reason: "move_failed" }))?.text).toContain("still in the recycle bin folder");
    expect(restoreRefusal(conflict("No snapshot.", { reason: "not_restorable" }))).toEqual({ title: "It can’t be restored", text: "No snapshot.", copyPossible: false });
    expect(restoreRefusal(new ApiError({ status: 409, code: "conflict", message: "It isn't in the recycle bin any more.", details: { state: "restored" } }))?.text).toBe("It isn't in the recycle bin any more.");
    expect(restoreRefusal(new ApiError({ status: 404, code: "not_found", message: "gone" }))).toBeNull();
  });

  it("explains compilation parts and a stale confirmation count", () => {
    expect(purgeRefusal(conflict("x", { reason: "compilation_parts" }))?.title).toBe("Compilation parts are cut from these recordings");
    expect(purgeRefusal(conflict("Type 3 to confirm.", { reason: "confirm", count: 3 }))).toMatchObject({ count: 3, text: expect.stringContaining("It now deletes 3") });
    expect(purgeRefusal(new ApiError({ status: 409, code: "protection_pending", message: "x" }))).toBeNull();
  });
});

describe("confirmation counts", () => {
  it("adds the previews' counts for a bulk purge", () => {
    expect(bulkConfirmCount([{ count: 3 }, { count: 1 }, { count: 12 }])).toBe(16);
    expect(bulkConfirmCount([])).toBe(0);
  });

  it("accepts the number with separators and nothing else", () => {
    expect(confirmMatches("1,204", 1204)).toBe(true);
    expect(confirmMatches(" 12 ", 12)).toBe(true);
    expect(confirmMatches("12a", 12)).toBe(false);
    expect(confirmMatches("", 0)).toBe(false);
    expect(confirmMatches("11", 12)).toBe(false);
  });
});

describe("words", () => {
  const now = new Date("2026-12-01T10:00:00Z");

  it("says when entries leave the bin", () => {
    expect(expiryText(binEntry({ expires_at: "2026-12-11T10:00:00Z" }), now)).toBe("Deleted permanently in 10 days (2026-12-11)");
    expect(expiryText(binEntry({ entity_type: "track", expires_at: "2026-12-02T09:00:00Z" }), now)).toBe("Expires within a day (2026-12-02)");
    expect(expiryText(binEntry({ entity_type: "album", expires_at: "2026-11-30T10:00:00Z" }), now)).toBe("Expires at the next daily cleanup (due 2026-11-30)");
    expect(expiryText(binEntry({ entity_type: "track", state: "expired" }), now)).toContain("still restorable");
    expect(expiryText(binEntry({ state: "restored" }), now)).toBeNull();
  });

  it("names who deleted it", () => {
    expect(deletedByText(binEntry(), BIN_IDS.me)).toBe("Deleted by you");
    expect(deletedByText(binEntry({ deleted_by_id: BIN_IDS.other, deleted_by: "Sam" }), BIN_IDS.me)).toBe("Deleted by Sam");
    expect(deletedByText(binEntry({ deleted_by_id: null, deleted_by: null }), BIN_IDS.me)).toBe("Deleted");
  });

  it("counts an album's recordings by state", () => {
    expect(childrenText({ trashed: 12, restored: 2 })).toBe("12 recordings in the bin, 2 restored");
    expect(childrenText({ expired: 1 })).toBe("1 recording expired");
    expect(childrenText({})).toBeNull();
  });

  it("describes deletion records with ids, scopes and relative paths only", () => {
    expect(subjectText({ kind: "user", subject: { user_id: "0193a2b4-0000" } })).toBe("Account 0193a2b4");
    expect(subjectText({ kind: "listening_history", subject: { user_id: "0193a2b4-0000", since: "2026-11-01T00:00:00Z" } })).toBe("Account 0193a2b4, plays since 2026-11-01");
    expect(subjectText({ kind: "watch_data", subject: { user_id: "0193a2b4-0000", scope: "history" } })).toBe("Account 0193a2b4, monitoring history");
    expect(subjectText({ kind: "timemachine_data", subject: { user_id: "0193a2b4-0000" } })).toBe("Account 0193a2b4");
    // who left a Blend or changed what they share isn't said
    expect(subjectText({ kind: "blend_membership", subject: { blend_id: "0193a2b4-0000", before: "2026-11-01T00:00:00Z" } })).toBe("Blend 0193a2b4");
    expect(subjectText({ kind: "blend_data", subject: { blend_id: "0193a2b4-0000" } })).toBe("Blend 0193a2b4");
    // nor which plays somebody chose
    expect(subjectText({ kind: "listening_selection", subject: { user_id: "0193a2b4-0000", tracks: ["abcdef123456"], since: "2026-11-01T00:00:00Z" } })).toBe("Account 0193a2b4, chosen plays");
    expect(subjectText({ kind: "insights_data", subject: { user_id: "0193a2b4-0000", dashboards: false } })).toBe("Account 0193a2b4");
    expect(subjectText({ kind: "insights_data", subject: { user_id: "0193a2b4-0000", dashboards: true } })).toBe("Account 0193a2b4, dashboards and reports too");
    expect(subjectText({ kind: "entity_purge", subject: { entity_type: "playlist", entity_id: "abcdef123456" } })).toBe("playlist abcdef12");
    expect(subjectText({ kind: "entity_purge", subject: { entity_type: "insights_report", entity_id: "abcdef123456" } })).toBe("report abcdef12");
    expect(subjectText({ kind: "track_purge", subject: { track_id: "abcdef123456", files: [{}, {}] } })).toBe("Recording abcdef12, 2 files");
    expect(subjectText({ kind: "file_purge", subject: { relative_path: "Artist/Album/01.flac", audio_file_id: "x" } })).toBe("Artist/Album/01.flac");
  });

  it("labels file states and bulk results", () => {
    expect(mediaStateLabel("held")).toBe("Held in the recycle bin folder");
    expect(mediaStateLabel("something_new")).toBe("something new");
    expect(mediaStateLabel(null)).toBe("Unknown");
    expect(resultSummary(3, 0, "restored")).toBe("3 restored");
    expect(resultSummary(3, 1, "restored")).toBe("3 restored, 1 couldn’t be");
  });
});
