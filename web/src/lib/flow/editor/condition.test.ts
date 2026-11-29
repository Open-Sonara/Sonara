import { describe, expect, it } from "vitest";
import type { FlowCondition } from "../types";
import {
  addChild,
  changeField,
  changeOperator,
  countComparisons,
  describeCondition,
  formatSeconds,
  getAt,
  moveChild,
  newComparison,
  normalizeCondition,
  operatorsFor,
  removeAt,
  setGroupMode,
  toggleNot,
} from "./condition";
import { CATALOG } from "./test-catalog";

const genre = CATALOG.fields[0];
const bpm = CATALOG.fields[1];
const added = CATALOG.fields[2];
const explicit = CATALOG.fields[3];

const tree = (): FlowCondition => ({
  all: [
    { field: "track.genre", op: "contains", value: "Rock" },
    { any: [{ field: "track.bpm", op: "between", value: [120, 140] }, { not: { field: "track.explicit", op: "eq", value: true } }] },
  ],
});

describe("condition tree editing", () => {
  it("reads nodes by path, through not", () => {
    expect(getAt(tree(), [1, 1, 0])).toEqual({ field: "track.explicit", op: "eq", value: true });
    expect(getAt(tree(), [5])).toBeNull();
  });

  it("adds, removes, regroups, negates and moves without mutating the input", () => {
    const t = tree();
    const snapshot = JSON.stringify(t);
    const added2 = addChild(t, [1], { field: "track.genre", op: "eq", value: "Pop" });
    expect(countComparisons(added2)).toBe(4);
    expect(removeAt(t, [0])).toEqual({ all: [(t as { all: FlowCondition[] }).all[1]] });
    expect(setGroupMode(t, [1], "all")).toMatchObject({ all: [{}, { all: expect.any(Array) }] });
    expect(getAt(toggleNot(t, [0]), [0])).toEqual({ not: { field: "track.genre", op: "contains", value: "Rock" } });
    expect(getAt(toggleNot(t, [1, 1]), [1, 1])).toEqual({ field: "track.explicit", op: "eq", value: true });
    expect(getAt(moveChild(t, [1], -1), [0])).toMatchObject({ any: expect.any(Array) });
    expect(moveChild(t, [0], -1)).toEqual(t);
    expect(JSON.stringify(t)).toBe(snapshot);
  });

  it("removing a not's child removes the not", () => {
    expect(countComparisons(removeAt(tree(), [1, 1, 0]))).toBe(2);
    expect(getAt(removeAt(tree(), [1, 1, 0]), [1, 1])).toBeNull();
  });

  it("normalises untrusted values into a rooted tree", () => {
    expect(normalizeCondition(null)).toEqual({ all: [] });
    expect(normalizeCondition({ field: "x", op: "eq", value: 1 })).toEqual({ all: [{ field: "x", op: "eq", value: 1 }] });
    expect(normalizeCondition({ any: [{ bogus: true }, { field: "x", op: "exists" }] })).toEqual({ any: [{ field: "x", op: "exists" }] });
  });
});

describe("fields and operators", () => {
  it("limits operators to the field's, then the type's", () => {
    expect(operatorsFor(bpm, CATALOG)).toEqual(["eq", "gt", "lt", "between"]);
    expect(operatorsFor(added, CATALOG)).toEqual(["in_last", "not_in_last"]);
    expect(operatorsFor(undefined, CATALOG, "expr:trigger.x")).toContain("matches");
  });

  it("creates comparisons with values fitting the type", () => {
    expect(newComparison(genre, CATALOG)).toEqual({ field: "track.genre", op: "eq", value: "" });
    expect(newComparison(added, CATALOG)).toEqual({ field: "track.added", op: "in_last", value: 86400 });
    expect(newComparison(explicit, CATALOG)).toEqual({ field: "track.explicit", op: "eq", value: true });
  });

  it("keeps the operator when the new field allows it", () => {
    expect(changeField({ field: "track.genre", op: "eq", value: "x" }, "track.bpm", bpm, CATALOG)).toEqual({ field: "track.bpm", op: "eq", value: null });
    expect(changeField({ field: "track.genre", op: "contains", value: "x" }, "track.bpm", bpm, CATALOG).op).toBe("eq");
  });

  it("reshapes values for between, periods and value-less operators", () => {
    expect(changeOperator({ field: "track.bpm", op: "gt", value: 120 }, "between", "number")).toEqual({ field: "track.bpm", op: "between", value: [120, null] });
    expect(changeOperator({ field: "track.added", op: "gt", value: "2024" }, "in_last", "date")).toEqual({ field: "track.added", op: "in_last", value: 86400 });
    expect(changeOperator({ field: "track.genre", op: "eq", value: "x" }, "empty", "text")).toEqual({ field: "track.genre", op: "empty" });
    expect(changeOperator({ field: "track.genre", op: "eq", value: "x" }, "contains", "text")).toEqual({ field: "track.genre", op: "contains", value: "x" });
  });

  it("describes trees in words", () => {
    expect(describeCondition(tree(), CATALOG.fields)).toBe("Genre contains Rock (+2 more)");
    expect(describeCondition({ all: [] }, CATALOG.fields)).toBe("No conditions");
    expect(describeCondition({ all: [{ field: "expr:trigger.count", op: "gt", value: 3 }] }, CATALOG.fields)).toBe("trigger.count is more than 3");
    expect(formatSeconds(90)).toBe("1 min 30 s");
    expect(formatSeconds(86400)).toBe("1 day");
  });
});
