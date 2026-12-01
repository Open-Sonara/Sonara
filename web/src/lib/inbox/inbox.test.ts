import { describe, expect, it } from "vitest";
import type { InboxRule, InboxUsageDestination, LibraryRoot } from "@/lib/api/types";
import {
  canRollBack,
  candidateLabel,
  changeRows,
  folderPathProblem,
  groupItems,
  inboxDestinations,
  inboxReasonLabel,
  insertPlaceholder,
  MODES,
  moveRule,
  newRule,
  OPERATIONS,
  pickableCandidates,
  QUARANTINE_REASONS,
  reportGroup,
  reportGroupLabel,
  RULE_FIELDS,
  runActive,
  runCountsText,
  sortRules,
  TEMPLATE_KINDS,
  templateProblem,
  usageNote,
  usageWarnings,
  watchLabel,
  relatedVersionText,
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

describe("phase 27: the inbox, completed", () => {
  it("doesn’t offer “no library” as a quarantine reason (those files wait in the inbox)", () => {
    expect(QUARANTINE_REASONS).toContain("uncertain_metadata");
    expect(QUARANTINE_REASONS).toContain("unsupported");
    expect(QUARANTINE_REASONS).not.toContain("no_library");
  });

  it("describes reflinks and continuous watching truthfully", () => {
    const reflink = OPERATIONS.find((o) => o.value === "reflink")!.description;
    expect(reflink).not.toMatch(/APFS/);
    expect(reflink).toMatch(/Linux only/);
    expect(MODES.find((m) => m.value === "continuous")!.description).toMatch(/filesystem events/);
    expect(RULE_FIELDS.find((f) => f.value === "album_type")!.hint).toMatch(/release type/);
  });

  it("has an album template kind", () => {
    expect(TEMPLATE_KINDS.map((t) => t.kind)).toContain("album");
  });

  it("labels how folders are watched", () => {
    expect(watchLabel({ state: "events" })).toBe("Watching for changes");
    expect(watchLabel({ state: "polling" })).toBe("Checked every minute");
    expect(watchLabel({ state: "off" })).toBe("");
    expect(watchLabel(null)).toBe("");
  });

  it("checks watched folder paths while typing", () => {
    expect(folderPathProblem("")).toBe("Enter the folder’s path.");
    expect(folderPathProblem("downloads/music")).toMatch(/absolute/);
    expect(folderPathProblem("/data/../etc")).toMatch(/\.\./);
    expect(folderPathProblem("/data/downloads/music")).toBeNull();
    expect(folderPathProblem("D:\\Music\\Drop")).toBeNull();
  });

  it("offers recognition candidates with a key for unknown or uncertain files", () => {
    const details = { candidates: [{ key: "song:a|b", title: "A", artist: "B", album: "C", score: 0.7 }, { title: "No key" }] };
    expect(pickableCandidates({ reason: "uncertain_metadata", details }).map((c) => c.key)).toEqual(["song:a|b"]);
    expect(pickableCandidates({ reason: "duplicate", details })).toEqual([]);
    expect(candidateLabel(details.candidates[0])).toBe("A · B · C");
    expect(candidateLabel({})).toBe("Unknown title");
  });

  it("warns when a destination lacks the space a run needs", () => {
    const dest = (over: Partial<InboxUsageDestination>): InboxUsageDestination => ({
      key: "k",
      kind: "library",
      root_id: "k",
      name: "Main",
      files: 1,
      bytes: 2048,
      additional_bytes: 0,
      maybe_bytes: 0,
      free_bytes: 10_000_000,
      same_device: true,
      fits: "yes",
      ...over,
    });
    expect(usageWarnings({ destinations: [dest({})] })).toEqual([]);
    const [no] = usageWarnings({ destinations: [dest({ additional_bytes: 2048, free_bytes: 1024, fits: "no", same_device: false })] });
    expect(no.level).toBe("no");
    expect(no.text).toMatch(/^Not enough space for Main/);
    const [maybe] = usageWarnings({ destinations: [dest({ maybe_bytes: 2048, free_bytes: 1024, fits: "maybe" })] });
    expect(maybe.level).toBe("maybe");
    expect(maybe.text).toMatch(/reflinks/);
    expect(usageWarnings(undefined)).toEqual([]);
    expect(usageNote(dest({}))).toMatch(/Same disk/);
    expect(usageNote(dest({ additional_bytes: 2048, same_device: false }))).toMatch(/another disk/);
  });
});

describe("phase 33: other versions in the inbox", () => {
  it("says why a file that sounds like a library track wasn't a duplicate", () => {
    expect(relatedVersionText({ versions: ["remastered"], library_versions: [] })).toBe(
      "It sounds like a track in your library but is another version of it (Remastered here, the original in the library), so it isn’t treated as a duplicate.",
    );
    expect(relatedVersionText({ versions: [], library_versions: ["radio_edit", "clean"] })).toMatch(/\(the original here, Radio edit, Clean in the library\)/);
  });
});
