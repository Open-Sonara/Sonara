import { describe, expect, it } from "vitest";
import type { RuleGroup, SmartField } from "@/lib/api/types";
import { formatValue, fromDisplay, keyLabel, opLabel, orderSummary, parseDuration, ruleSummary, toDisplay } from "./format";
import {
  canAddCondition,
  canAddGroup,
  changeField,
  changeOp,
  countConditions,
  fromApi,
  mapRuleErrors,
  newCondition,
  nodeIdForPath,
  rulesReducer,
  toApi,
  type EditorGroup,
} from "./rules";

const f = (name: string, kind: string, ops: string[], extra: Partial<SmartField> = {}): SmartField => ({
  name,
  label: name[0].toUpperCase() + name.slice(1),
  kind,
  ops,
  personal: false,
  unit: null,
  minimum: null,
  maximum: null,
  ...extra,
});

const FIELDS = [
  f("genre", "genre", ["eq", "ne", "empty", "not_empty"], { label: "Genre" }),
  f("year", "number", ["eq", "ne", "gt", "lt", "between", "empty", "not_empty"], { label: "Release year" }),
  f("energy", "number", ["gt", "lt", "between"], { label: "Energy", unit: "0-1" }),
  f("duration", "number", ["gt", "lt", "between"], { label: "Duration", unit: "seconds" }),
  f("rating", "number", ["gt", "lt", "eq"], { label: "Rating", unit: "1-5", personal: true }),
  f("added", "date", ["in_last", "not_in_last", "before", "after"], { label: "Date added" }),
  f("last_played", "date", ["in_last", "empty", "not_empty"], { label: "Last played", personal: true }),
  f("favorite", "bool", ["eq"], { label: "Liked" }),
  f("title", "text", ["eq", "contains"], { label: "Title" }),
  f("key", "key", ["eq", "ne", "empty"], { label: "Musical key" }),
  f("plays_in_period", "number", ["eq", "gt", "lt"], { label: "Plays in a period", personal: true, period: "needed" }),
  f("skip_rate", "number", ["gt", "lt", "empty", "not_empty"], { label: "Skip rate", personal: true, unit: "%", period: "possible" }),
];

const TREE: RuleGroup = {
  match: "all",
  rules: [
    { field: "genre", op: "eq", value: "g-rock" },
    { match: "any", rules: [{ field: "year", op: "between", value: 1990, value2: 2000 }, { field: "rating", op: "gt", value: 3 }] },
  ],
};

describe("rule tree conversion", () => {
  it("round-trips and drops values the operator doesn't use", () => {
    const editor = fromApi(TREE);
    expect(toApi(editor)).toEqual(TREE);
    const withEmpty = fromApi({ match: "any", rules: [{ field: "genre", op: "empty", value: "x" }, { field: "year", op: "gt", value: 1, value2: 9 }] });
    expect(toApi(withEmpty)).toEqual({ match: "any", rules: [{ field: "genre", op: "empty" }, { field: "year", op: "gt", value: 1 }] });
    expect(countConditions(editor)).toBe(3);
  });
});

describe("the period of a condition", () => {
  const [plays, skips] = FIELDS.slice(-2);

  it("is sent as it was chosen, and only where there is one", () => {
    const tree: RuleGroup = {
      match: "all",
      rules: [
        { field: "plays_in_period", op: "gt", value: 0, period: { preset: "last_30" } },
        { field: "skip_rate", op: "empty", period: { from: "2026-01-01", to: "2026-03-31" } },
        { field: "skip_rate", op: "gt", value: 50 },
      ],
    };
    expect(toApi(fromApi(tree))).toEqual(tree);
  });

  it("starts with this year where one is needed, and goes with a field that has none", () => {
    expect(newCondition(plays).period).toEqual({ preset: "year" });
    expect(newCondition(skips).period).toBeNull();
    const month = { ...newCondition(plays), op: "gt", value: 3, period: { preset: "month" } };
    expect(changeField(month, skips)).toMatchObject({ field: "skip_rate", period: { preset: "month" } });
    expect(changeField(month, FIELDS[1]).period).toBeNull();
    expect(changeField(newCondition(skips), plays).period).toEqual({ preset: "year" });
  });

  it("is told in the summary", () => {
    const said = (rule: RuleGroup["rules"][number]) => ruleSummary({ match: "all", rules: [rule] }, FIELDS);
    expect(said({ field: "plays_in_period", op: "gt", value: 3, period: { preset: "year" } })).toBe("Plays greater than 3 (this year)");
    expect(said({ field: "skip_rate", op: "gt", value: 50 })).toBe("Skip rate greater than 50%");
    expect(said({ field: "skip_rate", op: "empty", period: { preset: "last_90" } })).toBe("Skip rate is unknown (last 90 days)");
    expect(said({ field: "plays_in_period", op: "eq", value: 0, period: { from: "2026-06-01", to: "2026-08-31" } })).toMatch(/^Plays is 0 \(.*2026 to .*2026\)$/);
    expect(orderSummary({ sort: "plays_in_period", sort_direction: "desc", limit_tracks: 100 })).toBe("By plays in the rules’ period, descending, up to 100 tracks");
  });
});

describe("rule reducer", () => {
  const reduce = rulesReducer({ maxDepth: 3, maxConditions: 4 });

  it("adds, updates, moves and removes conditions and groups", () => {
    let s: EditorGroup = fromApi({ match: "all", rules: [] });
    s = reduce(s, { type: "add_condition", groupId: s.id, field: FIELDS[1] });
    expect(s.rules).toHaveLength(1);
    expect(s.rules[0]).toMatchObject({ field: "year", op: "eq", value: null });
    s = reduce(s, { type: "add_group", groupId: s.id, field: FIELDS[0] });
    expect(s.rules[1]).toMatchObject({ type: "group", match: "any" });
    const group = s.rules[1] as EditorGroup;
    s = reduce(s, { type: "update", id: group.rules[0].id, patch: { value: "g-jazz" } });
    expect(((s.rules[1] as EditorGroup).rules[0] as { value: unknown }).value).toBe("g-jazz");
    s = reduce(s, { type: "move", id: group.id, delta: -1 });
    expect(s.rules[0].type).toBe("group");
    s = reduce(s, { type: "set_match", groupId: s.id, match: "any" });
    expect(s.match).toBe("any");
    s = reduce(s, { type: "remove", id: s.rules[0].id });
    expect(countConditions(s)).toBe(1);
    expect(reduce(s, { type: "remove", id: s.id })).toBe(s);
  });

  it("enforces the depth and condition limits", () => {
    let s: EditorGroup = fromApi({ match: "all", rules: [] });
    s = reduce(s, { type: "add_group", groupId: s.id });
    const level2 = s.rules[0] as EditorGroup;
    s = reduce(s, { type: "add_group", groupId: level2.id });
    const level3 = (s.rules[0] as EditorGroup).rules[1] as EditorGroup;
    expect(canAddGroup(s, level3.id, { maxDepth: 3, maxConditions: 4 })).toBe(false);
    expect(reduce(s, { type: "add_group", groupId: level3.id })).toBe(s);
    s = reduce(s, { type: "add_condition", groupId: s.id });
    s = reduce(s, { type: "add_condition", groupId: s.id });
    expect(countConditions(s)).toBe(4);
    expect(canAddCondition(s, { maxDepth: 3, maxConditions: 4 })).toBe(false);
    expect(reduce(s, { type: "add_condition", groupId: s.id })).toBe(s);
  });

  it("keeps or resets operators and values when the field or operator changes", () => {
    const c = { ...newCondition(FIELDS[1]), op: "gt", value: 1999 };
    expect(changeField(c, FIELDS[2])).toEqual({ field: "energy", op: "gt", value: null, value2: null, period: null });
    expect(changeField(c, FIELDS[0])).toMatchObject({ op: "eq" });
    const date = { ...newCondition(FIELDS[5]), value: 30 };
    expect(changeOp(date, FIELDS[5], "before")).toMatchObject({ op: "before", value: "" });
    expect(changeOp(date, FIELDS[5], "not_in_last")).toMatchObject({ value: 30 });
  });
});

describe("error paths", () => {
  it("maps API paths onto rows", () => {
    const editor = fromApi(TREE);
    const nested = editor.rules[1] as EditorGroup;
    expect(nodeIdForPath(editor, "rules")).toBe(editor.id);
    expect(nodeIdForPath(editor, "rules.rules[0]")).toBe(editor.rules[0].id);
    expect(nodeIdForPath(editor, "rules.rules[1].rules[1]")).toBe(nested.rules[1].id);
    expect(nodeIdForPath(editor, "rules.rules[1].rules[1].value")).toBe(nested.rules[1].id);
    expect(nodeIdForPath(editor, "name")).toBeNull();
    const mapped = mapRuleErrors(editor, { "rules.rules[1].rules[0]": "Release year: enter a number", name: "required" });
    expect(mapped.byNode[nested.rules[0].id]).toBe("Release year: enter a number");
    expect(mapped.other).toEqual({ name: "required" });
  });
});

describe("labels, values and summaries", () => {
  it("labels operators in plain words", () => {
    expect(opLabel("eq")).toBe("is");
    expect(opLabel("ne")).toBe("is not");
    expect(opLabel("gt")).toBe("greater than");
    expect(opLabel("in_last")).toBe("in the last … days");
    expect(opLabel("not_empty", { name: "collection", kind: "collection" })).toBe("is any of yours");
    expect(opLabel("empty")).toBe("is empty");
    expect(opLabel("empty", { name: "last_played", kind: "date" })).toBe("never");
    expect(opLabel("empty", { name: "genre", kind: "genre" })).toBe("has none");
    expect(opLabel("empty", { name: "version_type", kind: "version" })).toBe("is none (originals)");
    expect(formatValue({ name: "version_type", label: "Version type", kind: "version" } as never, { op: "eq", value: "nightcore" }, (k, v) => (k === "version" && v === "nightcore" ? "Nightcore" : undefined))).toBe("Nightcore");
  });

  it("converts display units", () => {
    expect(toDisplay(FIELDS[2], 0.7)).toBe("70");
    expect(fromDisplay(FIELDS[2], "70")).toBe(0.7);
    expect(toDisplay(FIELDS[3], 245)).toBe("4:05");
    expect(fromDisplay(FIELDS[3], "4:05")).toBe(245);
    expect(fromDisplay(FIELDS[3], "1:02:03")).toBe(3723);
    expect(parseDuration("4:75")).toBeNull();
    expect(fromDisplay(FIELDS[1], "abc")).toBeNull();
    expect(keyLabel("8A")).toBe("8A — A minor");
  });

  it("formats values", () => {
    const lookup = (kind: string, id: string) => (kind === "genre" && id === "g-rock" ? "Rock" : undefined);
    expect(formatValue(FIELDS[0], { op: "eq", value: "g-rock" }, lookup)).toBe("Rock");
    expect(formatValue(FIELDS[0], { op: "eq", value: "unknown" }, lookup)).toBe("a genre");
    expect(formatValue(FIELDS[2], { op: "gt", value: 0.7 })).toBe("70%");
    expect(formatValue(FIELDS[4], { op: "gt", value: 3 })).toBe("3 stars");
    expect(formatValue(FIELDS[5], { op: "in_last", value: 30 })).toBe("30 days");
    expect(formatValue(FIELDS[9], { op: "eq", value: "8A" })).toBe("8A — A minor");
  });

  it("summarises the rule tree", () => {
    const lookup = (kind: string, id: string) => (id === "g-rock" ? "Rock" : undefined);
    expect(ruleSummary(TREE, FIELDS, lookup)).toBe("Genre is Rock and (Release year between 1990 and 2000 or Rating greater than 3 stars)");
    expect(ruleSummary({ match: "all", rules: [] }, FIELDS)).toBe("Every track");
    expect(
      ruleSummary(
        { match: "any", rules: [{ field: "favorite", op: "eq", value: true }, { field: "last_played", op: "empty" }, { field: "added", op: "in_last", value: 7 }] },
        FIELDS,
      ),
    ).toBe("Liked or Last played never or Date added in the last 7 days");
    expect(orderSummary({ sort: "added", sort_direction: "desc", limit_tracks: 100 })).toBe("By date added, descending, up to 100 tracks");
    expect(orderSummary({ sort: "random" })).toBe("In random order");
  });
});
