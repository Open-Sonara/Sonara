import { describe, expect, it } from "vitest";
import type { InboxRule, LibraryRoot } from "@/lib/api/types";
import {
  canRollBack,
  changeRows,
  groupItems,
  inboxDestinations,
  inboxReasonLabel,
  insertPlaceholder,
  moveRule,
  newRule,
  reportGroup,
  reportGroupLabel,
  runActive,
  runCountsText,
  sortRules,
  templateProblem,
} from "./inbox";

const rule = (name: string, priority: number): InboxRule => ({ name, priority, field: "codec", operator: "equals", value: "flac", root_id: "r".repeat(36) });

describe("inbox wording", () => {
  it("labels every quarantine reason", () => {
    for (const reason of ["unknown_recording", "corrupt", "unsupported", "uncertain_metadata", "duplicate", "conflict", "permissions", "no_library"]) {
      expect(inboxReasonLabel(reason)).not.toBe(reason);
    }
    expect(inboxReasonLabel("duplicate")).toBe("Already in your library");
    expect(inboxReasonLabel(null)).toBe("");
    expect(inboxReasonLabel("brand_new")).toBe("brand new");
  });

  it("groups report items, treating a preview's planned item with a reason as quarantined", () => {
    expect(reportGroup({ status: "imported", reason: null })).toBe("imported");
    expect(reportGroup({ status: "planned", reason: null })).toBe("imported");
    expect(reportGroup({ status: "planned", reason: "duplicate" })).toBe("quarantined");
    expect(reportGroup({ status: "quarantined", reason: "corrupt" })).toBe("quarantined");
    expect(reportGroup({ status: "skipped", reason: null })).toBe("skipped");
    expect(reportGroup({ status: "rolled_back", reason: null })).toBe("other");
    const groups = groupItems([
      { status: "imported", reason: null },
      { status: "failed", reason: null },
      { status: "planned", reason: "conflict" },
    ]);
    expect([groups.imported.length, groups.quarantined.length, groups.failed.length]).toEqual([1, 1, 1]);
    expect(reportGroupLabel("imported", true)).toBe("Would be imported");
    expect(reportGroupLabel("imported", false)).toBe("Imported");
  });

  it("summarizes runs and knows when they can be rolled back", () => {
    expect(runCountsText({ dry_run: false, counts: { imported: 3, quarantined: 1, skipped: 0 } })).toBe("3 imported · 1 quarantined");
    expect(runCountsText({ dry_run: true, counts: { planned: 2, quarantined: 1 } })).toBe("2 planned · 1 to quarantine");
    expect(runCountsText({ dry_run: false, counts: {} })).toBe("Nothing to do");
    expect(runActive({ status: "running" })).toBe(true);
    expect(runActive({ status: "completed" })).toBe(false);
    expect(canRollBack({ dry_run: false, status: "completed" })).toBe(true);
    expect(canRollBack({ dry_run: true, status: "completed" })).toBe(false);
    expect(canRollBack({ dry_run: false, status: "running" })).toBe(false);
    expect(canRollBack({ dry_run: false, status: "rolled_back" })).toBe(false);
  });

  it("shows metadata changes as before → after rows", () => {
    expect(changeRows({ title: ["track01", "Neon Rain"], artists: [[], ["Nova Lines", "Ava"]], year: [null, 2021] })).toEqual([
      { field: "Title", before: "track01", after: "Neon Rain" },
      { field: "Artists", before: "—", after: "Nova Lines, Ava" },
      { field: "Year", before: "—", after: "2021" },
    ]);
    expect(changeRows(undefined)).toEqual([]);
  });

  it("offers only enabled, writable, managed libraries as destinations", () => {
    const root = (over: Partial<LibraryRoot>) => ({ id: "x", name: "x", enabled: true, managed: true, read_only: false, ...over }) as LibraryRoot;
    expect(inboxDestinations([root({ id: "a" }), root({ id: "b", read_only: true }), root({ id: "c", managed: false }), root({ id: "d", enabled: false })]).map((r) => r.id)).toEqual(["a"]);
  });
});

describe("template chips", () => {
  it("inserts at the caret, replacing a selection", () => {
    expect(insertPlaceholder("{album}/ - {title}", 8, 8, "{track}")).toEqual({ value: "{album}/{track} - {title}", caret: 15 });
    expect(insertPlaceholder("{album}/XX", 8, 10, "{title}")).toEqual({ value: "{album}/{title}", caret: 15 });
    expect(insertPlaceholder("abc", null, null, "{title}")).toEqual({ value: "abc{title}", caret: 10 });
    expect(insertPlaceholder("abc", 99, 120, "{year}")).toEqual({ value: "abc{year}", caret: 9 });
  });

  it("puts .{ext} at the end, once", () => {
    expect(insertPlaceholder("{album}/{title}", 2, 2, ".{ext}")).toEqual({ value: "{album}/{title}.{ext}", caret: 21 });
    expect(insertPlaceholder("{title}.{ext}", 0, 0, ".{ext}").value).toBe("{title}.{ext}");
  });

  it("checks templates with the server's rules", () => {
    expect(templateProblem("{album_artist}/{album}/{disc_track} - {title}")).toBeNull();
    expect(templateProblem("{album}/{title}.{ext}")).toBeNull();
    expect(templateProblem("{primary_genre}/{track_number} {title}")).toBeNull();
    expect(templateProblem("{version_type}/{original_artist}/{original_title} ({performing_artist}, {remix_artist}, {editor}) {composition_id} {title}")).toBeNull();
    expect(templateProblem("")).toBe("Enter a template.");
    expect(templateProblem("{album}")).toBe("Every template needs {title}.");
    expect(templateProblem("{album}/{nope}/{title}")).toBe("Unknown placeholder: {nope}.");
    expect(templateProblem("/{title}")).toMatch(/inside the library/);
    expect(templateProblem("C:{title}")).toMatch(/inside the library/);
    expect(templateProblem("{album}/../{title}")).toMatch(/can’t be empty/);
    expect(templateProblem("{album}//{title}")).toMatch(/can’t be empty/);
    expect(templateProblem("{title}.{ext}/x")).toMatch(/can only end/);
    expect(templateProblem("{title} }")).toMatch(/brace/);
  });
});

describe("routing rules", () => {
  it("sorts by priority, then name", () => {
    expect(sortRules([rule("b", 20), rule("a", 20), rule("c", 10)]).map((r) => r.name)).toEqual(["c", "a", "b"]);
  });

  it("moves a rule and renumbers so the order is what you see", () => {
    const moved = moveRule([rule("a", 10), rule("b", 20), rule("c", 30)], 2, -1);
    expect(moved.map((r) => [r.name, r.priority])).toEqual([
      ["a", 10],
      ["c", 20],
      ["b", 30],
    ]);
    expect(moveRule([rule("a", 10)], 0, -1).map((r) => r.name)).toEqual(["a"]);
  });

  it("adds a new rule after the last", () => {
    const r = newRule([rule("a", 10), rule("b", 990)], "root".padEnd(36, "0"));
    expect(r.priority).toBe(1000);
    expect(r.name).toBe("Rule 3");
    expect(newRule([], "x").priority).toBe(10);
  });
});
