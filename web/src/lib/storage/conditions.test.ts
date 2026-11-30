import { describe, expect, it } from "vitest";
import {
  addChild,
  canAddGroup,
  changeLeafField,
  changeLeafOp,
  countLeaves,
  describeConditions,
  describeLeaf,
  getAt,
  groupDepth,
  leafProblem,
  moveChild,
  newLeaf,
  normalizeConditions,
  removeAt,
  serializeConditions,
  setGroupMode,
  toggleNot,
  validateConditions,
} from "./conditions";
import type { ConditionNode, RuleField } from "./types";

const FIELDS: RuleField[] = [
  { id: "format", label: "Format", type: "enum", ops: ["eq", "ne", "in"], options: [{ value: "flac", label: "FLAC" }, { value: "mp3", label: "MP3" }] },
  { id: "size_bytes", label: "Size", type: "bytes", ops: ["gt", "lt", "between"] },
  { id: "play_count", label: "Plays", type: "number", ops: ["lt", "gte"] },
  { id: "last_played_at", label: "Last played", type: "date", ops: ["in_last", "not_in_last", "before"] },
  { id: "favorite", label: "Favorite", type: "boolean", ops: ["eq"] },
  { id: "genre", label: "Genre", type: "text", ops: ["contains", "empty"] },
];
const field = (id: string) => FIELDS.find((f) => f.id === id)!;

describe("editing a condition tree", () => {
  const tree: ConditionNode = {
    all: [
      { field: "format", op: "eq", value: "flac" },
      { any: [{ field: "play_count", op: "lt", value: 3 }, { not: { field: "favorite", op: "eq", value: true } }] },
    ],
  };

  it("reads nodes by path, through groups and nots", () => {
    expect(getAt(tree, [0])).toEqual({ field: "format", op: "eq", value: "flac" });
    expect(getAt(tree, [1, 1, 0])).toEqual({ field: "favorite", op: "eq", value: true });
    expect(getAt(tree, [5])).toBeNull();
  });

  it("adds, removes, moves, negates and switches groups without touching the original", () => {
    const added = addChild(tree, [1], newLeaf(field("genre")));
    expect(getAt(added, [1, 2])).toEqual({ field: "genre", op: "contains", value: "" });
    expect(countLeaves(added)).toBe(4);
    expect(countLeaves(tree)).toBe(3);
    expect(getAt(removeAt(tree, [0]), [0])).toMatchObject({ any: expect.any(Array) });
    expect(getAt(moveChild(tree, [1], -1), [0])).toMatchObject({ any: expect.any(Array) });
    expect(moveChild(tree, [0], -1)).toEqual(tree);
    expect(getAt(toggleNot(tree, [0]), [0])).toEqual({ not: { field: "format", op: "eq", value: "flac" } });
    expect(getAt(toggleNot(tree, [1, 1]), [1, 1])).toEqual({ field: "favorite", op: "eq", value: true });
    expect(setGroupMode(tree, [], "any")).toMatchObject({ any: expect.any(Array) });
    expect(removeAt(tree, [])).toEqual({ all: [] });
  });

  it("limits nesting", () => {
    let t: ConditionNode = { all: [] };
    t = addChild(t, [], { any: [] });
    t = addChild(t, [0], { all: [] });
    t = addChild(t, [0, 0], { any: [] });
    expect(groupDepth(t, [0, 0, 0])).toBe(4);
    expect(canAddGroup(t, [0, 0])).toBe(true);
    expect(canAddGroup(t, [0, 0, 0])).toBe(false);
  });

  it("normalizes stored trees so the root is a group", () => {
    expect(normalizeConditions(null)).toEqual({ all: [] });
    expect(normalizeConditions({ field: "genre", op: "contains", value: "Jazz" })).toEqual({ all: [{ field: "genre", op: "contains", value: "Jazz" }] });
    expect(normalizeConditions({ any: [{ bogus: 1 }, { field: "favorite", op: "eq", value: true }] })).toEqual({ any: [{ field: "favorite", op: "eq", value: true }] });
  });
});

describe("leaves", () => {
  it("start with values that fit the field and operator", () => {
    expect(newLeaf(field("format"))).toEqual({ field: "format", op: "eq", value: "flac" });
    expect(newLeaf(field("last_played_at"))).toEqual({ field: "last_played_at", op: "in_last", value: 30 * 86_400 });
    expect(newLeaf(field("favorite")).value).toBe(true);
    expect(newLeaf(field("size_bytes")).value).toBeNull();
  });

  it("keep the operator and reshape the value when the field or operator changes", () => {
    const leaf = { field: "size_bytes", op: "gt", value: 1024 };
    expect(changeLeafField(leaf, field("play_count"))).toEqual({ field: "play_count", op: "lt", value: null });
    expect(changeLeafOp(leaf, "lt", field("size_bytes"))).toEqual({ field: "size_bytes", op: "lt", value: 1024 });
    expect(changeLeafOp(leaf, "between", field("size_bytes"))).toEqual({ field: "size_bytes", op: "between", value: [null, null] });
    expect(changeLeafOp({ field: "format", op: "eq", value: "mp3" }, "in", field("format")).value).toEqual([]);
    expect(changeLeafOp({ field: "genre", op: "contains", value: "x" }, "empty", field("genre"))).toEqual({ field: "genre", op: "empty", value: null });
  });

  it("say what's missing", () => {
    expect(leafProblem({ field: "", op: "eq", value: null }, undefined)).toBe("Choose a field.");
    expect(leafProblem({ field: "gone", op: "eq", value: 1 }, undefined)).toMatch(/isn’t offered/);
    expect(leafProblem({ field: "size_bytes", op: "gt", value: null }, field("size_bytes"))).toBe("Enter a number.");
    expect(leafProblem({ field: "size_bytes", op: "between", value: [10, 5] }, field("size_bytes"))).toMatch(/smaller/);
    expect(leafProblem({ field: "last_played_at", op: "in_last", value: 0 }, field("last_played_at"))).toMatch(/longer than zero/);
    expect(leafProblem({ field: "last_played_at", op: "before", value: "2026-01-01" }, field("last_played_at"))).toBeNull();
    expect(leafProblem({ field: "format", op: "eq", value: "ogg" }, field("format"))).toBe("Choose a value.");
    expect(leafProblem({ field: "format", op: "in", value: [] }, field("format"))).toMatch(/at least one/);
    expect(leafProblem({ field: "genre", op: "contains", value: "  " }, field("genre"))).toBe("Enter a value.");
    expect(leafProblem({ field: "genre", op: "empty", value: null }, field("genre"))).toBeNull();
  });

  it("map problems to node paths", () => {
    const t: ConditionNode = { all: [{ field: "genre", op: "contains", value: "Jazz" }, { not: { field: "play_count", op: "lt", value: null } }] };
    expect(validateConditions(t, FIELDS)).toEqual({ "1.0": "Enter a number." });
  });
});

describe("serializing", () => {
  it("drops empty groups and nots, trims text and leaves out values operators don't take", () => {
    const t: ConditionNode = {
      all: [
        { field: "genre", op: "contains", value: "  Jazz " },
        { any: [] },
        { not: { all: [] } },
        { field: "genre", op: "empty", value: "leftover" },
      ],
    };
    expect(serializeConditions(t)).toEqual({ all: [{ field: "genre", op: "contains", value: "Jazz" }, { field: "genre", op: "empty", value: null }] });
  });

  it("sends null when nothing is left (everything matches)", () => {
    expect(serializeConditions({ all: [{ any: [] }] })).toBeNull();
    expect(serializeConditions(null)).toBeNull();
  });
});

describe("describing", () => {
  it("puts a leaf in words with units", () => {
    expect(describeLeaf({ field: "size_bytes", op: "gt", value: 100 * 1024 ** 2 }, FIELDS)).toBe("Size is more than 100 MB");
    expect(describeLeaf({ field: "last_played_at", op: "not_in_last", value: 365 * 86_400 }, FIELDS)).toBe("Last played isn’t within the last 365 days");
    expect(describeLeaf({ field: "format", op: "in", value: ["flac", "mp3"] }, FIELDS)).toBe("Format is one of FLAC, MP3");
    expect(describeLeaf({ field: "favorite", op: "eq", value: false }, FIELDS)).toBe("Favorite is no");
  });

  it("summarizes a tree by its first leaf", () => {
    expect(describeConditions(null, FIELDS)).toBe("Everything of this type");
    expect(describeConditions({ all: [{ not: { field: "favorite", op: "eq", value: true } }, { field: "play_count", op: "lt", value: 3 }] }, FIELDS)).toBe(
      "Not: Favorite is yes (and 1 more)",
    );
  });
});
