import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { binFake } from "@/components/vault/recovery/recycle-fixtures";
import {
  conflictText,
  detailsText,
  entryTitle,
  formatMetadataValue,
  formatRevisionValue,
  isDraftUnpublished,
  isEntityDeleted,
  isLockOnly,
  isOwnerGone,
  isRestoreConflict,
  looksSecret,
  metadataHistoryApi,
  modeText,
  restoreConflicts,
  restoreModes,
  restoreSummary,
  revisionKeys,
  revisionsApi,
  revisionsHref,
  showChange,
  showConfigChange,
  sourceLabel,
  unavailableLabel,
  type Revision,
  type RevisionRestoreResult,
} from "./revisions";

vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("@/components/vault/recovery/recycle-fixtures");
  return { ...actual, ...binClient() };
});

function revision(over: Partial<Revision> = {}): Revision {
  return {
    id: "r1", entity_type: "playlist", entity_id: "p1", number: 3, name: "Road trip", summary: "Before it was renamed", source: "user", actor_id: "me",
    owner_id: "me", operation_id: null, significant: false, created_at: "2026-12-01T10:00:00Z", details: { entries: 12, visibility: "private" },
    ...over,
  };
}

function conflict(reason: string, details: Record<string, unknown> = {}) {
  return new ApiError({ status: 409, code: "conflict", message: "No.", details: { reason, ...details } });
}

describe("restore modes", () => {
  it("offers the server's modes per kind, the default first", () => {
    expect(restoreModes("playlist")).toEqual(["entries", "replace", "duplicate"]);
    expect(restoreModes("smart_playlist")).toEqual(["replace", "duplicate"]);
    for (const type of ["playlist_folder", "flow_workflow", "settings", "collection_profile", "quality_profile", "storage_rule", "module_config", "theme"]) {
      expect(restoreModes(type)).toEqual(["replace"]);
    }
  });

  it("explains each mode in plain words", () => {
    expect(modeText("playlist", "entries").label).toBe("Put back missing tracks");
    expect(modeText("playlist", "replace").description).toMatch(/tracks added since are removed/);
    expect(modeText("playlist", "duplicate").description).toMatch(/even after the playlist was deleted/);
    expect(modeText("flow_workflow", "replace").description).toMatch(/never turns it on/);
    expect(modeText("storage_rule", "replace").description).toMatch(/comes back turned off/);
    expect(modeText("module_config", "replace").description).toMatch(/Secret settings stay as they are/);
  });
});

describe("showing changes", () => {
  it("never shows redacted, secret-sounding or secret-looking values", () => {
    expect(showChange({ field: "api_password", before: "a", after: "b" })).toMatchObject({ hidden: true, before: "", after: "" });
    expect(showChange({ field: "endpoint", before: "x", after: "y" }, ["endpoint"])).toMatchObject({ hidden: true });
    expect(showChange({ field: "remote", before: "https://u:p@example.com", after: "https://example.com" })).toMatchObject({ hidden: true });
    expect(showChange({ field: "key", before: "enc:v1:abc", after: null })).toMatchObject({ hidden: true });
    // booleans and numbers under a secret-sounding key are fine (as on the server)
    expect(showChange({ field: "include_secret_key", before: false, after: true })).toMatchObject({ hidden: false, before: "No", after: "Yes" });
    expect(showChange({ field: "token_ttl", before: 30, after: 60 })).toMatchObject({ hidden: false, before: "30", after: "60" });
  });

  it("puts values in plain words", () => {
    expect(showChange({ field: "visibility", before: "private", after: "authenticated" })).toMatchObject({ label: "Who can open it", before: "Only the owner", after: "Everyone signed in" });
    expect(showChange({ field: "folder_id", before: null, after: "f1" })).toMatchObject({ label: "Folder", hidden: false, before: "None", after: "Set" });
    expect(showChange({ field: "artwork_id", before: "a1", after: "a2" })).toMatchObject({ label: "Cover", hidden: true });
    expect(showChange({ field: "max_bitrate", before: 320, after: 1411 })).toMatchObject({ label: "Max bitrate", before: "320", after: "1,411" });
    expect(formatRevisionValue("tiers", [{ a: 1 }, { b: 2 }])).toBe("2 items");
    expect(formatRevisionValue("codecs", ["flac", "alac"])).toBe("flac, alac");
    expect(formatRevisionValue("rules", { match: "all", rules: Array.from({ length: 20 }, (_, i) => ({ field: "genre", value: `g${i}` })) })).toBe("2 settings");
  });

  it("hides Flow fields the server marks secret", () => {
    expect(showConfigChange({ key: "url", secret: true })).toMatchObject({ hidden: true });
    expect(showConfigChange({ key: "playlist_name", before: "A", after: "B" })).toMatchObject({ hidden: false, before: "A", after: "B" });
    expect(looksSecret({ nested: { token: "abc" } })).toBe(true);
    expect(looksSecret({ token: 3 })).toBe(false);
  });

  it("summarises details and sources", () => {
    expect(detailsText(revision())).toBe("12 tracks · Only the owner");
    expect(detailsText(revision({ entity_type: "flow_workflow", details: { enabled: false, version: 3 } }))).toBe("Off · published version 3");
    expect(detailsText(revision({ entity_type: "settings", details: { redacted: ["password"] } }))).toBe("1 secret-looking value not kept");
    expect(detailsText(revision({ entity_type: "quality_profile", details: { scope: "system" } }))).toBe("For everyone");
    expect(sourceLabel("migration")).toBe("A migration");
    expect(sourceLabel("something_new")).toBe("something new");
  });
});

describe("refusals", () => {
  it("recognises the 409 reasons", () => {
    expect(isEntityDeleted(conflict("entity_deleted"))).toBe(true);
    expect(isOwnerGone(conflict("owner_gone"))).toBe(true);
    expect(isDraftUnpublished(conflict("draft_unpublished"))).toBe(true);
    expect(isRestoreConflict(conflict("restore_conflict"))).toBe(true);
    expect(isEntityDeleted(conflict("owner_gone"))).toBe(false);
    expect(isEntityDeleted(new ApiError({ status: 404, code: "not_found", message: "No." }))).toBe(false);
  });

  it("lists a restore conflict's later changes in plain words", () => {
    const later = { entry_id: "e1", entity_type: "track", entity_id: "t1", field: "title", change_set_id: "c2", history_id: "h2", actor_id: "sam", action: "edit", summary: "Edit: title", created_at: "2026-12-01T10:00:00Z" };
    const error = conflict("restore_conflict", { conflicts: [later] });
    expect(restoreConflicts(error)).toEqual([later]);
    expect(restoreConflicts(conflict("entity_deleted"))).toEqual([]);
    expect(conflictText(later, "3 hours ago", "me")).toBe("Title was changed again by someone 3 hours ago (Edit: title)");
    expect(conflictText({ ...later, field: "lyrics" }, "now", "sam")).toBe("Lyrics was changed again by you now (Edit: title)");
  });
});

describe("restore results", () => {
  const base: RevisionRestoreResult = { revision: revision(), mode: "entries", undo_revision_id: "u1", entity_type: "playlist", entity_id: "p1", notes: [] };

  it("says what a playlist restore did", () => {
    expect(restoreSummary({ ...base, restored: 2, already_present: 1 })).toEqual(["Revision 3 of this playlist was restored.", "2 tracks were put back.", "1 track was already there."]);
    expect(restoreSummary({ ...base, mode: "replace", restored: 0, removed: 3, kept: 9 })).toEqual([
      "Revision 3 of this playlist was restored.",
      "No tracks needed putting back.",
      "3 tracks added since were removed.",
      "9 tracks stayed.",
    ]);
    expect(restoreSummary({ ...base, mode: "duplicate", undo_revision_id: null, restored: 12 })).toEqual(["A new private playlist was made from revision 3.", "The copy holds 12 tracks."]);
    expect(restoreSummary({ ...base, entity_type: "storage_rule", mode: "replace" })).toEqual(["Revision 3 of this storage rule was restored."]);
  });

  it("names unavailable entries and their reasons", () => {
    expect(unavailableLabel("missing")).toBe("The recording was deleted");
    expect(unavailableLabel("not_matched")).toMatch(/empty slot/);
    expect(entryTitle({ title: "Alpha", artist: "A" })).toBe("Alpha — A");
    expect(entryTitle({ title: null, artist: null })).toBe("Untitled track");
  });
});

describe("metadata values", () => {
  it("summarises lyrics, tags, credits and links", () => {
    expect(formatMetadataValue("lyrics", { status: "found", synced: true, plain: "la", language: "en" })).toBe("Synced lyrics (en)");
    expect(formatMetadataValue("lyrics", { status: "instrumental" })).toBe("Instrumental");
    expect(formatMetadataValue("lyrics", { status: "none", synced: null, plain: null })).toBe("No lyrics");
    expect(formatMetadataValue("tags", { ids: ["a", "b"], names: ["Chill", "Night"] })).toBe("Chill, Night");
    expect(formatMetadataValue("credits", [{ name: "A", role: "producer" }, { name: "B" }, { name: "C" }, { name: "D" }])).toBe("A (producer), B, C and 1 more");
    expect(formatMetadataValue("relationships", [{}, {}])).toBe("2 links");
    expect(formatMetadataValue("lyrics_offset", 250)).toBe("+250 ms");
    expect(formatMetadataValue("title", "Song")).toBe("Song");
    expect(formatMetadataValue("title", null)).toBe("—");
    expect(isLockOnly({ old_value: "A", new_value: "A" })).toBe(true);
    expect(isLockOnly({ old_value: "A", new_value: "B" })).toBe(false);
  });
});

describe("the client", () => {
  beforeEach(() => binFake.reset());

  it("sends the documented requests", async () => {
    binFake.on("GET", "/vault/revisions", { items: [], next_cursor: null });
    binFake.on("POST", "/vault/revisions/r1/restore", { ok: true });
    binFake.on("GET", "/vault/revisions/compare", { ok: true });
    binFake.on("GET", "/vault/revisions/flow/w1/versions/compare", { ok: true });
    binFake.on("POST", "/vault/revisions/flow/w1/versions/2/restore", { ok: true });
    binFake.on("GET", "/metadata/history", { items: [], next_cursor: null });
    binFake.on("POST", "/metadata/history/e1/restore", { ok: true });
    binFake.on("POST", "/metadata/changes/c1/restore", { ok: true });

    await revisionsApi.list({ entity_type: "playlist", entity_id: "p1", mine: true, limit: 50 }, "next");
    expect(binFake.sent("GET", "/vault/revisions")[0].query).toEqual({ entity_type: "playlist", entity_id: "p1", mine: true, limit: 50, cursor: "next" });
    await revisionsApi.restore("r1");
    expect(binFake.sent("POST", "/vault/revisions/r1/restore")[0].body).toEqual({ mode: null, entry_ids: [] });
    await revisionsApi.restore("r1", { mode: "entries", entry_ids: ["x"] });
    expect(binFake.sent("POST", "/vault/revisions/r1/restore")[1].body).toEqual({ mode: "entries", entry_ids: ["x"] });
    await revisionsApi.compare("r1");
    expect(binFake.sent("GET", "/vault/revisions/compare")[0].query).toEqual({ a: "r1", b: undefined });
    await revisionsApi.flowCompare("w1", 1, 2);
    expect(binFake.sent("GET", "/vault/revisions/flow/w1/versions/compare")[0].query).toEqual({ a: 1, b: 2 });
    await revisionsApi.flowRestore("w1", 2, { discard_draft: true });
    expect(binFake.sent("POST", "/vault/revisions/flow/w1/versions/2/restore")[0].body).toEqual({ discard_draft: true });
    await metadataHistoryApi.list({ entity_type: "track", entity_id: "t1", limit: 20 });
    expect(binFake.sent("GET", "/metadata/history")[0].query).toMatchObject({ entity_type: "track", entity_id: "t1", limit: 20 });
    await metadataHistoryApi.restoreField("e1", { value: "old" });
    expect(binFake.sent("POST", "/metadata/history/e1/restore")[0].body).toEqual({ value: "old", on_conflict: "refuse" });
    await metadataHistoryApi.restoreChange("c1", { value: "new", on_conflict: "skip", entry_ids: ["e1"] });
    expect(binFake.sent("POST", "/metadata/changes/c1/restore")[0].body).toEqual({ value: "new", on_conflict: "skip", entry_ids: ["e1"] });
  });

  it("keeps query keys under the Vault root and links to one item's history", () => {
    expect(revisionKeys.list({ entity_type: "playlist" })[0]).toBe("vault");
    expect(revisionKeys.compare("a", null)).toEqual(["vault", "revisions", "compare", "a", "now"]);
    expect(revisionsHref("quality_profile", "q 1")).toBe("/vault/revisions?entity_type=quality_profile&entity_id=q%201");
  });
});
