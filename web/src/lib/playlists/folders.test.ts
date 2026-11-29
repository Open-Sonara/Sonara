import { describe, expect, it } from "vitest";
import type { PlaylistFolder } from "@/lib/api/types";
import { findFolder, folderFields, folderNameFor, orderedFolders, savedTarget, targetFor } from "./folders";

const folder = (id: string, name: string, parent_id: string | null = null, position = "a", depth = parent_id ? 1 : 0): PlaylistFolder => ({
  id,
  name,
  parent_id,
  depth,
  position,
});

describe("folderNameFor", () => {
  it.each([
    ["December 2026 Playlist", "2026 Playlist"],
    ["November 2026 Playlist", "2026 Playlist"],
    ["Nov 2026 Playlist", "2026 Playlist"],
    ["Sept. 2026 Playlist", "2026 Playlist"],
    ["october 2026 playlist", "2026 playlist"],
    ["December - 2026", "2026"],
    ["Playlist: May 2025", "Playlist: 2025"],
    ["2026 December Playlist", "2026 Playlist"],
    ["2026-12 Mix", null],
    ["Summer 2026", null],
    ["Mayday 2026", null],
    ["May I Stand Unshaken", null],
    ["Marching 2026", null],
    ["Road trip", null],
  ])("%s → %s", (name, folderName) => {
    expect(folderNameFor(name)).toBe(folderName);
  });
});

describe("folders", () => {
  const folders = [folder("b", "Moods", null, "b"), folder("n", "2026 playlist", "b", "a"), folder("y", "2026 Playlist", null, "a"), folder("c", "Chill", "b", "b")];

  it("orders folders like the sidebar, each followed by its sub-folders", () => {
    expect(orderedFolders(folders).map((f) => f.id)).toEqual(["y", "b", "n", "c"]);
  });

  it("finds a folder by name in any case, preferring the top level", () => {
    expect(findFolder(" 2026 PLAYLIST ", folders)?.id).toBe("y");
    expect(findFolder("chill", folders)?.id).toBe("c");
    expect(findFolder("Nope", folders)).toBeUndefined();
  });

  it("picks each playlist's folder for a choice", () => {
    expect(targetFor({ kind: "auto" }, "December 2026 Playlist", folders)).toEqual({ kind: "existing", id: "y" });
    expect(targetFor({ kind: "auto" }, "December 2025 Playlist", folders)).toEqual({ kind: "new", name: "2025 Playlist" });
    expect(targetFor({ kind: "auto" }, "Road trip", folders)).toEqual({ kind: "none" });
    expect(targetFor({ kind: "new", name: "moods" }, "x", folders)).toEqual({ kind: "existing", id: "b" });
    expect(targetFor({ kind: "new", name: "  " }, "x", folders)).toEqual({ kind: "none" });
    expect(targetFor({ kind: "existing", id: "gone" }, "x", folders)).toEqual({ kind: "none" });
    expect(folderFields({ kind: "existing", id: "y" })).toEqual({ folder_id: "y" });
    expect(folderFields({ kind: "new", name: "2025 Playlist" })).toEqual({ folder_name: "2025 Playlist" });
    expect(folderFields({ kind: "none" })).toEqual({});
  });

  it("reads the folder an import remembers", () => {
    expect(savedTarget({ folder_id: "y" }, folders)).toEqual({ kind: "existing", id: "y" });
    expect(savedTarget({ folder_id: "deleted" }, folders)).toEqual({ kind: "none" });
    expect(savedTarget({ folder_name: "2026 Playlist" }, folders)).toEqual({ kind: "existing", id: "y" });
    expect(savedTarget({ folder_name: "2024 Playlist" }, folders)).toEqual({ kind: "new", name: "2024 Playlist" });
    expect(savedTarget({}, folders)).toEqual({ kind: "none" });
  });
});
