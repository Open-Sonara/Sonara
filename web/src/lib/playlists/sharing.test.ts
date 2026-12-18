import { describe, expect, it } from "vitest";
import type { PlaylistAccess } from "@/lib/api/types";
import { activitySentence } from "./activity";
import { addablePlaylists, canDeleteMergedSources, canRemoveEntry, generalAccessNote, groupPlaylists, initials, playlistAffordances, playlistBadges, removableIds, roleOptions } from "./sharing";

const access = (overrides: Partial<PlaylistAccess>): PlaylistAccess => ({
  role: "public",
  can_edit: false,
  can_share: false,
  can_add: false,
  can_remove: false,
  can_remove_own: false,
  can_reorder: false,
  ...overrides,
});

const OWNER = access({ role: "owner", can_edit: true, can_share: true, can_add: true, can_remove: true, can_remove_own: true, can_reorder: true });
const COLLAB = access({ role: "collaborator", can_add: true, can_remove_own: true });
const COLLAB_FULL = access({ role: "collaborator", can_add: true, can_remove: true, can_remove_own: true, can_reorder: true });
const VIEWER = access({ role: "viewer" });
const PUBLIC = access({ role: "public" });

describe("access → affordances", () => {
  it("gives the owner everything", () => {
    const a = playlistAffordances(OWNER);
    expect(a).toMatchObject({ canAdd: true, canReorder: true, canRemoveAny: true, canEdit: true, canShare: true, canSeeMembers: true, canLeave: false, canChangeEntries: true });
  });

  it("lets the owner of a playlist a Blend keeps rename and delete it, nothing else (Phase 42)", () => {
    const a = playlistAffordances(access({ role: "owner", can_edit: true }));
    expect(a).toMatchObject({ canEdit: true, canShare: false, canSeeMembers: false, canAdd: false, canChangeEntries: false, canLeave: false });
  });

  it("lets a plain collaborator add and remove only their own entries", () => {
    const a = playlistAffordances(COLLAB);
    expect(a).toMatchObject({ canAdd: true, canReorder: false, canRemoveAny: false, canRemoveOwn: true, canEdit: false, canShare: false, canSeeMembers: true, canLeave: true });
    expect(canRemoveEntry(a, { added_by: "me" }, "me")).toBe(true);
    expect(canRemoveEntry(a, { added_by: "owner" }, "me")).toBe(false);
    expect(canRemoveEntry(a, { added_by: null }, "me")).toBe(false);
    const entries = [
      { id: "1", added_by: "me" },
      { id: "2", added_by: "owner" },
    ];
    expect(removableIds(a, entries, ["1", "2"], "me")).toEqual(["1"]);
  });

  it("lets a collaborator with both permissions remove anything and reorder", () => {
    const a = playlistAffordances(COLLAB_FULL);
    expect(a.canReorder).toBe(true);
    expect(canRemoveEntry(a, { added_by: "owner" }, "me")).toBe(true);
    expect(a.canEdit || a.canShare).toBe(false);
  });

  it("gives viewers and the public nothing to change; only viewers see members and can leave", () => {
    const viewer = playlistAffordances(VIEWER);
    expect(viewer).toMatchObject({ canAdd: false, canChangeEntries: false, canSeeMembers: true, canLeave: true });
    const pub = playlistAffordances(PUBLIC);
    expect(pub).toMatchObject({ canAdd: false, canChangeEntries: false, canSeeMembers: false, canLeave: false });
    expect(playlistAffordances(undefined).canAdd).toBe(false);
  });

  it("groups playlists and lists the ones you can add to", () => {
    const list = [
      { id: "a", is_owner: true, access: OWNER, kind: "custom" },
      { id: "b", is_owner: false, access: COLLAB, kind: "custom" },
      { id: "c", is_owner: false, access: VIEWER, kind: "custom" },
      { id: "d", is_owner: false, access: PUBLIC, kind: "custom" },
      { id: "e", is_owner: true, access: { ...OWNER, can_add: false }, kind: "smart" },
    ];
    const groups = groupPlaylists(list);
    expect(groups.own.map((p) => p.id)).toEqual(["a", "e"]);
    expect(groups.shared.map((p) => p.id)).toEqual(["b", "c"]);
    expect(groups.others.map((p) => p.id)).toEqual(["d"]);
    expect(addablePlaylists(list).map((p) => p.id)).toEqual(["a", "b"]);
    expect(addablePlaylists(list, "a").map((p) => p.id)).toEqual(["b"]);
  });
});

describe("sharing helpers", () => {
  it("builds badges", () => {
    const owner = { id: "o", username: "zoey", display_name: "Zoey" };
    expect(playlistBadges({ collaborative: true, visibility: "shared", is_owner: true, owner })).toEqual(["Collaborative", "Shared"]);
    expect(playlistBadges({ collaborative: false, visibility: "authenticated", is_owner: false, owner })).toEqual(["Everyone", "Shared by Zoey"]);
    expect(playlistBadges({ collaborative: false, visibility: "private", is_owner: true, owner })).toEqual([]);
  });

  it("offers only Can view for playlists that fill themselves", () => {
    expect(roleOptions("smart").map((o) => o.value)).toEqual(["viewer"]);
    expect(roleOptions("source_managed").map((o) => o.value)).toEqual(["viewer"]);
    expect(roleOptions("custom").map((o) => o.value)).toEqual(["viewer", "collaborator"]);
  });

  it("explains that members keep their place when the playlist goes private", () => {
    expect(generalAccessNote("private", 2)).toMatch(/2 people you added stay on the list/);
    expect(generalAccessNote("private", 1)).toMatch(/person you added/);
    expect(generalAccessNote("private", 0)).toBeNull();
    expect(generalAccessNote("authenticated", 3)).toBeNull();
  });

  it("offers deleting merged playlists only when you own them all and none is synchronized", () => {
    expect(canDeleteMergedSources([])).toBe(false);
    expect(canDeleteMergedSources([{ is_owner: true, kind: "custom" }, { is_owner: true, kind: "smart" }])).toBe(true);
    expect(canDeleteMergedSources([{ is_owner: true, kind: "custom" }, { is_owner: false, kind: "custom" }])).toBe(false);
    expect(canDeleteMergedSources([{ is_owner: true, kind: "source_managed" }])).toBe(false);
    expect(canDeleteMergedSources([{ is_owner: true, kind: "blend" }])).toBe(false); // Phase 42: a Blend keeps it
  });

  it("makes initials", () => {
    expect(initials("Sam Rivera")).toBe("SR");
    expect(initials("zoey")).toBe("ZO");
    expect(initials("  ")).toBe("?");
  });
});

describe("activity sentences", () => {
  const sam = { id: "s", username: "sam", display_name: "Sam" };
  const zoey = { id: "z", username: "zoey", display_name: "Zoey" };
  const say = (action: string, details: Record<string, unknown>, actor: typeof sam | null = zoey, me?: string) => activitySentence({ action, actor, details }, me);

  it("renders every action", () => {
    expect(say("created", { name: "Road Trip" })).toBe("Zoey created the playlist");
    expect(say("duplicated", { from: "Old Mix" })).toBe("Zoey made it as a copy of “Old Mix”");
    expect(say("renamed", { from: "X", to: "Y" })).toBe("Zoey renamed it from “X” to “Y”");
    expect(say("description_changed", {})).toBe("Zoey changed the description");
    expect(say("visibility_changed", { from: "private", to: "authenticated" })).toBe("Zoey made it visible to everyone");
    expect(say("visibility_changed", { from: "shared", to: "private" })).toBe("Zoey made it private");
    expect(say("visibility_changed", { from: "private", to: "shared" })).toBe("Zoey shared it with selected people");
    expect(
      say("tracks_added", { count: 3, tracks: [{ title: "Alpha", artist: "A" }, { title: "Bravo" }, { title: "Charlie" }] }, sam),
    ).toBe("Sam added 3 tracks — Alpha, Bravo, Charlie");
    expect(say("tracks_added", { count: 7, tracks: [{ title: "Alpha" }, { title: "Bravo" }] }, sam)).toBe("Sam added 7 tracks — Alpha, Bravo and 5 more");
    expect(say("tracks_removed", { count: 1, tracks: [{ title: "Alpha" }] }, sam)).toBe("Sam removed a track — Alpha");
    expect(say("reordered", { count: 4 }, sam)).toBe("Sam moved 4 tracks");
    expect(say("reordered", { count: 1 }, sam)).toBe("Sam moved a track");
    expect(say("member_added", { user: { id: "s", name: "Sam" }, role: "collaborator", can_remove: false, can_reorder: false })).toBe("Zoey invited Sam to collaborate");
    expect(say("member_added", { user: { id: "s", name: "Sam" }, role: "viewer" })).toBe("Zoey shared it with Sam");
    expect(say("member_updated", { user: { id: "s", name: "Sam" }, role: "collaborator", can_remove: true, can_reorder: true })).toBe(
      "Zoey made Sam a collaborator (can also remove anyone’s tracks and reorder)",
    );
    expect(say("member_updated", { user: { id: "s", name: "Sam" }, role: "viewer" })).toBe("Zoey changed Sam to view only");
    expect(say("member_removed", { user: { id: "s", name: "Sam" } })).toBe("Zoey removed Sam");
    expect(say("member_left", { user: { id: "s", name: "Sam" } }, sam)).toBe("Sam left the playlist");
    expect(say("something_new", {})).toBe("Zoey changed the playlist");
    expect(say("merged", { from: ["Mix A", "Mix B"], count: 12 })).toBe("Zoey merged in “Mix A”, “Mix B” (12 tracks)");
    expect(say("merged", { from: ["A", "B", "C", "D", "E"], count: 1 })).toBe("Zoey merged in “A”, “B”, “C” and 2 more (1 track)");
    expect(say("cover_changed", {})).toBe("Zoey changed the cover");
    expect(say("cover_removed", {})).toBe("Zoey went back to the generated cover");
  });

  it("says what a revision restore did (Sonara Vault)", () => {
    expect(say("restored", { revision: 4, mode: "entries", count: 3 })).toBe("Zoey put back 3 tracks from revision 4");
    expect(say("restored", { revision: 4, mode: "entries", count: 1 })).toBe("Zoey put back a track from revision 4");
    expect(say("restored", { revision: 4, mode: "entries", count: 0 })).toBe("Zoey restored revision 4 (no tracks were missing)");
    expect(say("restored", { revision: 2, mode: "replace", count: 5 })).toBe("Zoey restored revision 2 (5 tracks put back)");
    expect(say("restored", { revision: 2, mode: "replace", count: 0 })).toBe("Zoey restored revision 2");
    expect(say("restored", { revision: 7, mode: "duplicate", count: 12 }, sam, "s")).toBe("You made it from revision 7 of the original playlist");
    expect(say("restored", {})).toBe("Zoey restored an earlier revision");
  });

  it("says when Time Machine updated a dynamic historical playlist", () => {
    expect(say("timemachine_updated", { count: 25, mix_id: "m" }, null)).toBe("Time Machine updated it (25 tracks)");
    expect(say("timemachine_updated", { count: 1 }, null)).toBe("Time Machine updated it (1 track)");
    expect(say("timemachine_updated", {}, null)).toBe("Time Machine updated it");
    expect(say("blend_updated", { count: 12, blend_id: "b" }, null)).toBe("Sonara Blend updated it (12 tracks)");
    expect(say("blend_updated", { count: 1 }, null)).toBe("Sonara Blend updated it (1 track)");
    expect(say("blend_updated", {}, null)).toBe("Sonara Blend updated it");
    expect(say("insights_updated", { count: 12 }, null)).toBe("Sonara Insights filled it again (12 tracks)");
    expect(say("insights_updated", { count: 1 }, null)).toBe("Sonara Insights filled it again (1 track)");
    expect(say("insights_updated", {}, null)).toBe("Sonara Insights filled it again");
  });

  it("handles deleted users and the signed-in user", () => {
    expect(say("description_changed", {}, null)).toBe("A former user changed the description");
    expect(say("tracks_added", { count: 1, tracks: [{ title: "Alpha" }] }, sam, "s")).toBe("You added a track — Alpha");
  });
});
