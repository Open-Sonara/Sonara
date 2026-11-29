import { describe, expect, it } from "vitest";
import type { FlowCondition } from "../types";
import { indexCatalog } from "./graph";
import { readRule, ruleToGraph, type RuleModel } from "./rule";
import { CATALOG, countingIds, graphOf, node } from "./test-catalog";

const index = indexCatalog(CATALOG);
const condition: FlowCondition = { all: [{ field: "track.genre", op: "contains", value: "Rock" }] };

const rule = (extra: Partial<RuleModel> = {}): RuleModel => ({
  trigger: { type: "trigger.track.imported", config: {} },
  condition,
  actions: [
    { type: "action.playlist.add_track", config: { playlist_id: "p1" } },
    { type: "action.notify.in_app", config: { message: "Added {{ trigger.track.title }}" } },
  ],
  ...extra,
});

describe("rule → graph", () => {
  it("builds trigger → if (true) → actions in order, arranged left to right", () => {
    const g = ruleToGraph(rule(), index, countingIds());
    expect(g.nodes.map((n) => n.type)).toEqual(["trigger.track.imported", "logic.if", "action.playlist.add_track", "action.notify.in_app"]);
    expect(g.nodes[1].config).toEqual({ condition });
    expect(g.edges.map((e) => `${e.source}.${e.source_port}->${e.target}.${e.target_port}`)).toEqual(["n1.out->n2.in", "n2.true->n3.in", "n3.out->n4.in"]);
    const xs = g.nodes.map((n) => n.position.x);
    expect([...xs].sort((a, b) => a - b)).toEqual(xs);
  });

  it("skips the if node when there are no conditions", () => {
    const g = ruleToGraph(rule({ condition: { all: [] } }), index, countingIds());
    expect(g.nodes.map((n) => n.type)).toEqual(["trigger.track.imported", "action.playlist.add_track", "action.notify.in_app"]);
    expect(g.edges[0]).toMatchObject({ source: "n1", source_port: "out", target: "n2" });
  });

  it("keeps step ids on a round trip", () => {
    const g = ruleToGraph(rule(), index, countingIds());
    const read = readRule(g, index);
    expect(read.reason).toBeNull();
    const again = ruleToGraph(read.rule!, index, countingIds(g.nodes.map((n) => n.id)));
    expect(again.nodes.map((n) => n.id)).toEqual(g.nodes.map((n) => n.id));
    expect(again.nodes.map((n) => n.config)).toEqual(g.nodes.map((n) => n.config));
  });
});

describe("is a simple rule", () => {
  it("reads a linear graph back as a rule", () => {
    const g = ruleToGraph(rule(), index, countingIds());
    const { rule: back } = readRule(g, index);
    expect(back).toMatchObject({ trigger: { type: "trigger.track.imported" }, condition, actions: [{ type: "action.playlist.add_track" }, { type: "action.notify.in_app" }] });
  });

  it("accepts a trigger alone and a trigger with only actions", () => {
    expect(readRule(graphOf([node("t", "trigger.manual")]), index).reason).toBeNull();
    expect(readRule(graphOf([node("t", "trigger.manual"), node("a", "action.notify.in_app")], [["t", "out", "a"]]), index).rule?.actions).toHaveLength(1);
  });

  const reasonFor = (g: ReturnType<typeof graphOf>) => readRule(g, index).reason;

  it("explains why other shapes aren't rules", () => {
    const t = node("t", "trigger.manual");
    const a = node("a", "action.notify.in_app");
    const b = node("b", "action.notify.in_app");
    expect(reasonFor(graphOf([a]))).toMatch(/no trigger/);
    expect(reasonFor(graphOf([t, node("t2", "trigger.manual")]))).toMatch(/more than one trigger/);
    expect(
      reasonFor(
        graphOf([t, a, b], [
          ["t", "out", "a"],
          ["t", "out", "b"],
        ]),
      ),
    ).toMatch(/branches/);
    expect(reasonFor(graphOf([t, a, b], [["t", "out", "a"]]))).toMatch(/aren’t connected/);
    expect(reasonFor(graphOf([t, node("i", "logic.if"), a], [["t", "out", "i"], ["i", "false", "a"]]))).toMatch(/false/);
    expect(reasonFor(graphOf([t, node("f", "logic.foreach")], [["t", "out", "f"]]))).toMatch(/isn’t an action/);
    expect(reasonFor(graphOf([t, node("p", "action.playlist.add_track"), b], [["t", "out", "p"], ["p", "error", "b"]]))).toMatch(/error/);
    expect(reasonFor(graphOf([t, { ...a, disabled: true }], [["t", "out", "a"]]))).toMatch(/turned off/);
    expect(reasonFor({ ...graphOf([t]), notes: [{ id: "x", text: "", position: { x: 0, y: 0 }, size: { w: 1, h: 1 } }] })).toMatch(/notes/);
  });

  it("refuses a condition that isn't right after the trigger", () => {
    const g = graphOf([node("t", "trigger.manual"), node("a", "action.notify.in_app"), node("i", "logic.if")], [
      ["t", "out", "a"],
      ["a", "out", "i"],
    ]);
    expect(reasonFor(g)).toMatch(/right after the trigger/);
  });
});
