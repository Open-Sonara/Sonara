import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { parseFilter } from "../filters";
import type { FilterNode } from "../types";
import {
  addTo,
  canNest,
  depthOf,
  type EditCondition,
  type EditGroup,
  editTree,
  firstField,
  newCondition,
  newGroup,
  opsFor,
  problemsOf,
  readLength,
  readNumber,
  refusedAt,
  removePart,
  sentence,
  sentTree,
  setMatch,
  sizeUnit,
  startOfWeek,
  updateCondition,
  valueFor,
  writeLength,
} from "./filter-tree";
import { SONGS } from "./fixtures";

const FIELDS = SONGS.fields;
const of = (key: string) => FIELDS.find((f) => f.key === key)!;
const back = (filter: FilterNode | null) => sentTree(editTree(filter, FIELDS)).filter;

describe("a filter as a tree to edit", () => {
  it.each<[string, FilterNode]>([
    ["one condition", { field: "year", op: "gte", value: 1990 }],
    ["one value of a choice", { field: "decade", op: "eq", value: "1990" }],
    ["not one value", { field: "decade", op: "ne", value: "1990" }],
    ["several", { field: "decade", op: "in", value: ["1990", "2000"] }],
    ["all of them", { all: [{ field: "year", op: "gte", value: 1990 }, { field: "title", op: "contains", value: "x" }] }],
    ["groups in groups", { any: [{ all: [{ field: "year", op: "lt", value: 1990 }, { field: "explicit", op: "eq", value: false }] }, { field: "codec", op: "not_empty" }] }],
    ["not one", { not: { field: "codec", op: "eq", value: "flac" } }],
    ["none of them", { not: { any: [{ field: "codec", op: "eq", value: "flac" }, { field: "year", op: "empty" }] } }],
    ["not all of them", { not: { all: [{ field: "codec", op: "eq", value: "flac" }, { field: "year", op: "empty" }] } }],
  ])("comes back the same: %s", (_, filter) => {
    expect(back(filter)).toEqual(filter);
  });

  it("is nothing without conditions, also with empty groups", () => {
    expect(back(null)).toBeNull();
    expect(sentTree(newGroup("all", [newGroup("any"), newGroup("none")])).filter).toBeNull();
  });

  it("leaves empty groups out and opens groups of one", () => {
    const tree = newGroup("all", [newGroup("any"), newGroup("any", [{ ...newCondition(of("year")), value: 1990 } as EditCondition])]);
    expect(sentTree(tree).filter).toEqual({ field: "year", op: "gte", value: 1990 });
  });

  it("changes, adds and takes out at any depth", () => {
    let tree = editTree({ all: [{ field: "year", op: "gte", value: 1990 }, { any: [{ field: "codec", op: "eq", value: "flac" }, { field: "codec", op: "eq", value: "mp3" }] }] }, FIELDS);
    const inner = tree.parts[1] as EditGroup;
    tree = updateCondition(tree, inner.parts[0].id, { value: ["opus"] });
    tree = setMatch(tree, inner.id, "none");
    tree = addTo(tree, inner.id, { ...newCondition(of("title")), value: "live" });
    expect(sentTree(tree).filter).toEqual({
      all: [{ field: "year", op: "gte", value: 1990 }, { not: { any: [{ field: "codec", op: "eq", value: "opus" }, { field: "codec", op: "eq", value: "mp3" }, { field: "title", op: "contains", value: "live" }] } }],
    });
    tree = removePart(tree, inner.id);
    expect(sentTree(tree).filter).toEqual({ field: "year", op: "gte", value: 1990 });
  });

  it("is never made deeper than an address can hold", () => {
    let tree = newGroup("all", [newCondition(of("year"))]);
    let at = tree.id;
    let groups = 0;
    while (canNest(tree, at)) {
      const inner = newGroup("any", [{ ...newCondition(of("year")), value: 1 } as EditCondition, { ...newCondition(of("year")), value: 2 } as EditCondition]);
      tree = addTo(tree, at, inner);
      at = inner.id;
      groups += 1;
    }
    tree = { ...tree, parts: tree.parts.map((p) => (p.type === "condition" ? { ...p, value: 3 } : p)) };
    const { filter } = sentTree(tree);
    expect(groups).toBe(3);
    expect(depthOf(filter!)).toBe(5);
    expect(parseFilter({ get: () => JSON.stringify(filter) })).toEqual(filter);
    expect(problemsOf(tree, FIELDS).size).toBe(0);
    // "None of these" takes a level more.
    const deeper = setMatch(tree, at, "none");
    expect(problemsOf(deeper, FIELDS).get(deeper.id)).toMatch(/nested too deeply/);
  });
});

it("a new condition is about music before it's about days", () => {
  expect(firstField([of("year"), of("artist")]).key).toBe("artist");
  const day = { ...of("year"), key: "day", kind: "time" };
  expect([firstField([day, of("year")]).key, firstField([day]).key]).toEqual(["year", "day"]);
});

describe("what is wrong with a condition", () => {
  const problem = (key: string, patch: Partial<EditCondition>) => {
    const c = { ...newCondition(of(key)), ...patch };
    return problemsOf(newGroup("all", [c]), FIELDS).get(c.id) ?? null;
  };
  it("is said in words", () => {
    expect(problem("artist", {})).toBe("Choose at least one.");
    expect(problem("year", {})).toBe("Enter a number.");
    expect(problem("year", { value: 4000 })).toBe("It goes from 0 to 3000.");
    expect(problem("duration", { value: -1 })).toBe("It can’t be less than 0.");
    expect(problem("year", { op: "between", value: null })).toBe("Enter both numbers.");
    expect(problem("year", { op: "between", value: [2000, 1990] })).toBe("1990 is before 2000. Turn them around.");
    expect(problem("title", { value: "  " })).toBe("Enter some text.");
    expect(problem("day", {})).toBe("Choose a day.");
    expect(problem("month", { op: "between", value: ["2026-03", "2026-01"] })).toBe("January 2026 is before March 2026. Turn them around.");
    expect(problem("artist", { value: Array.from({ length: 201 }, (_, i) => String(i)) })).toBe("At most 200 at once.");
  });
  it("is nothing when it's complete", () => {
    for (const [key, patch] of [["artist", { value: ["a"] }], ["artist", { op: "empty" }], ["explicit", {}], ["year", { op: "between", value: [1990, 1990] }], ["currency", { value: "EUR" }]] as const) expect(problem(key, patch as Partial<EditCondition>)).toBeNull();
  });
  it("is said of a field that isn't there", () => {
    const tree = editTree({ field: "gone", op: "eq", value: "x" }, FIELDS);
    expect([...problemsOf(tree, FIELDS).values()]).toEqual(["This can’t be filtered by here."]);
  });
});

describe("ways to compare", () => {
  it("offers one “is” for one or several values, and only what the field knows", () => {
    expect(opsFor(of("artist"))).toEqual(["in", "not_in", "not_empty", "empty"]);
    expect(opsFor(of("currency"))).toEqual(["eq"]);
    expect(opsFor(of("title"))[0]).toBe("contains");
    expect(opsFor(of("day"))).not.toContain("in");
    expect(opsFor(of("day"), "in")[0]).toBe("in"); // from a link
  });
  it("keeps the value that still fits", () => {
    expect(valueFor("gte", [1, 2])).toBe(1);
    expect(valueFor("between", 1)).toBeNull();
    expect(valueFor("in", "a")).toEqual(["a"]);
    expect(valueFor("empty", "a")).toBeNull();
  });
});

describe("what the server refused", () => {
  it("is put at its condition, whatever was opened or left out on the way", () => {
    const tree = newGroup("all", [newGroup("any"), { ...newCondition(of("year")), value: 1990 }, newGroup("none", [{ ...newCondition(of("codec")), value: ["flac"] }, { ...newCondition(of("artist")), value: ["x"] }])]);
    const { filter, places } = sentTree(tree);
    expect(filter).toHaveProperty("all.1.not.any.1.value", "x");
    const error = new ApiError({ status: 422, code: "validation_error", message: "No.", details: { fields: { "filters.all[1].not.any[1].value": ["Artist needs an id"], "period": ["there is no such period"] } } });
    const { at, rest } = refusedAt(error, places);
    expect(at.get((tree.parts[2] as EditGroup).parts[1].id)).toBe("Artist needs an id.");
    expect(rest).toEqual(["There is no such period."]);
  });
  it("finds it inside a widget of a dashboard too", () => {
    const tree = editTree({ field: "year", op: "gte", value: 1 }, FIELDS);
    const path = "config.sections[0].widgets[2].filters";
    const error = new ApiError({ status: 422, code: "validation_error", message: "No.", details: { fields: { [`${path}.value`]: ["too small"] } } });
    expect(refusedAt(error, sentTree(tree, path).places, path).at.get(tree.parts[0].id)).toBe("Too small.");
  });
  it("becomes a sentence", () => expect(["at most 60 conditions", "Is it? ", ""].map(sentence)).toEqual(["At most 60 conditions.", "Is it?", ""]));
});

describe("values as people write them", () => {
  it("reads lengths, sizes and numbers", () => {
    expect([readLength("4:30"), readLength("1:02:03"), readLength("90"), readLength("4:"), readLength("x")]).toEqual([270_000, 3_723_000, 90_000, null, null]);
    expect([writeLength(270_000), writeLength(3_723_000)]).toEqual(["4:30", "1:02:03"]);
    expect([readNumber("12,5"), readNumber("-3"), readNumber("1."), readNumber("")]).toEqual([12.5, -3, null, null]);
    expect([sizeUnit(50 * 1024 ** 2).id, sizeUnit(1.5 * 1024 ** 3).id, sizeUnit(1500 * 1024 ** 2).id]).toEqual(["mb", "gb", "mb"]);
  });
  it("knows the first day of a week", () => {
    expect(startOfWeek("2026-12-18", "monday")).toBe("2026-12-14");
    expect(startOfWeek("2026-12-20", "monday")).toBe("2026-12-14");
    expect(startOfWeek("2026-12-18", "sunday")).toBe("2026-12-13");
  });
});
