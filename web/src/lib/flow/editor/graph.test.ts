import { describe, expect, it } from "vitest";
import {
  checkConnection,
  connectableTargets,
  createIdFactory,
  createNode,
  deleteSelection,
  graphFingerprint,
  hasCycle,
  indexCatalog,
  inputPorts,
  outputPorts,
  regroupAfterMove,
  takenIds,
  unavailableReason,
  ungroup,
  upstreamOf,
  wouldCreateCycle,
  wrapInGroup,
} from "./graph";
import { CATALOG, countingIds, graphOf, node, nodeType } from "./test-catalog";

const index = indexCatalog(CATALOG);
const size = () => ({ w: 100, h: 50 });

describe("ports", () => {
  it("gives triggers no input and other nodes `in`", () => {
    const t = node("t", "trigger.track.imported");
    const a = node("a", "action.playlist.add_track");
    expect(inputPorts(t, index.get(t.type))).toEqual([]);
    expect(inputPorts(a, index.get(a.type))).toEqual(["in"]);
    expect(outputPorts(a, index.get(a.type)).map((p) => p.id)).toEqual(["out", "error"]);
  });

  it("adds a switch's configured cases before `default`", () => {
    const s = node("s", "logic.switch", { config: { cases: ["rock", { key: "pop" }, "rock", ""] } });
    expect(outputPorts(s, index.get("logic.switch")).map((p) => p.id)).toEqual(["case:rock", "case:pop", "default"]);
    const mapped = node("s", "logic.switch", { config: { cases: { jazz: "Jazz" } } });
    expect(outputPorts(mapped, index.get("logic.switch")).map((p) => p.id)).toEqual(["case:jazz", "default"]);
  });

  it("keeps the ports existing edges use for unknown (missing module) types", () => {
    const g = graphOf([node("t", "trigger.manual"), node("m", "module.x.y"), node("a", "action.notify.in_app")], [
      ["t", "out", "m"],
      ["m", "done", "a"],
    ]);
    const m = g.nodes[1];
    expect(inputPorts(m, undefined, g)).toEqual(["in"]);
    expect(outputPorts(m, undefined, g).map((p) => p.id)).toEqual(["done"]);
  });
});

describe("cycle prevention", () => {
  const g = graphOf([node("t", "trigger.manual"), node("a", "action.notify.in_app"), node("b", "action.notify.in_app"), node("c", "action.notify.in_app")], [
    ["t", "out", "a"],
    ["a", "out", "b"],
    ["b", "out", "c"],
  ]);

  it("detects edges that would close a loop", () => {
    expect(wouldCreateCycle(g, "c", "a")).toBe(true);
    expect(wouldCreateCycle(g, "b", "b")).toBe(true);
    expect(wouldCreateCycle(g, "a", "c")).toBe(false);
  });

  it("finds existing cycles", () => {
    expect(hasCycle(g)).toBe(false);
    expect(hasCycle({ ...g, edges: [...g.edges, { id: "x", source: "c", source_port: "out", target: "a", target_port: "in" }] })).toBe(true);
  });

  it("lists ancestors nearest first", () => {
    expect(upstreamOf(g, "c")).toEqual(["b", "a", "t"]);
    expect(upstreamOf(g, "t")).toEqual([]);
  });
});

describe("checkConnection", () => {
  const g = graphOf([node("t", "trigger.manual"), node("a", "action.playlist.add_track"), node("b", "action.notify.in_app")], [["t", "out", "a"]]);

  it("accepts output → input", () => {
    expect(checkConnection(g, index, { source: "a", sourcePort: "out", target: "b", targetPort: "in" })).toEqual({ ok: true });
    expect(checkConnection(g, index, { source: "a", sourcePort: "error", target: "b", targetPort: "in" })).toEqual({ ok: true });
  });

  it("refuses self-loops, triggers as targets, unknown ports, duplicates and cycles", () => {
    const reason = (c: Parameters<typeof checkConnection>[2]) => {
      const r = checkConnection(g, index, c);
      return r.ok ? null : r.reason;
    };
    expect(reason({ source: "a", sourcePort: "out", target: "a", targetPort: "in" })).toMatch(/itself/);
    expect(reason({ source: "a", sourcePort: "out", target: "t", targetPort: "in" })).toMatch(/Triggers/);
    expect(reason({ source: "a", sourcePort: "nope", target: "b", targetPort: "in" })).toMatch(/output/);
    expect(reason({ source: "a", sourcePort: "out", target: "b", targetPort: "out" })).toMatch(/input/);
    expect(reason({ source: "t", sourcePort: "out", target: "a", targetPort: "in" })).toMatch(/already/);
    const chained = graphOf(g.nodes, [
      ["t", "out", "a"],
      ["a", "out", "b"],
    ]);
    expect(checkConnection(chained, index, { source: "b", sourcePort: "out", target: "a", targetPort: "in" })).toMatchObject({ ok: false, reason: expect.stringMatching(/loop/) });
  });

  it("lists valid targets for the keyboard connect menu", () => {
    expect(connectableTargets(g, index, "a", "out").map((t) => t.node.id)).toEqual(["b"]);
    expect(connectableTargets(g, index, "t", "out").map((t) => t.node.id)).toEqual(["b"]);
  });
});

describe("nodes, deletion and groups", () => {
  it("creates nodes with defaults and fresh ids", () => {
    const ids = createIdFactory(new Set(["nabcde"]), () => 0);
    const n = createNode(index.get("action.playlist.add_track")!, { x: 10.4, y: 20.6 }, ids);
    expect(n.id).toMatch(/^n[a-z2-9]+$/);
    expect(n.id).not.toBe("nabcde");
    expect(n.position).toEqual({ x: 10, y: 21 });
    expect(n.config).toEqual({ skip_duplicates: true });
  });

  it("never repeats an id, even with a stuck random source", () => {
    const ids = createIdFactory(new Set(), () => 0.5);
    const made = new Set(Array.from({ length: 30 }, () => ids("n")));
    expect(made.size).toBe(30);
  });

  it("explains unavailable types and scope limits", () => {
    expect(unavailableReason(nodeType("x", "action", { available: false, unavailable_reason: "Module disabled" }), "personal")).toBe("Module disabled");
    expect(unavailableReason(nodeType("x", "action", { scopes: ["system"] }), "personal")).toMatch(/system workflows/);
    expect(unavailableReason(nodeType("x", "action"), "personal")).toBeNull();
  });

  it("deletes selected items with their edges, and a group's nodes with the group", () => {
    const g = graphOf([node("t", "trigger.manual"), node("a", "action.notify.in_app", { group: "g1" }), node("b", "action.notify.in_app")], [
      ["t", "out", "a"],
      ["a", "out", "b"],
    ]);
    g.groups = [{ id: "g1", label: "G", collapsed: false, position: { x: 0, y: 0 }, size: { w: 10, h: 10 } }];
    g.notes = [{ id: "a1", text: "hi", position: { x: 0, y: 0 }, size: { w: 1, h: 1 } }];
    const out = deleteSelection(g, { nodes: [], edges: [], groups: ["g1"], notes: ["a1"] });
    expect(out.nodes.map((n) => n.id)).toEqual(["t", "b"]);
    expect(out.edges).toEqual([]);
    expect(out.groups).toEqual([]);
    expect(out.notes).toEqual([]);
    const edgeOnly = deleteSelection(g, { nodes: [], edges: ["e1"], groups: [], notes: [] });
    expect(edgeOnly.edges.map((e) => e.id)).toEqual(["e2"]);
  });

  it("wraps nodes in a group around them, and ungroups", () => {
    const g = graphOf([node("a", "action.notify.in_app", { position: { x: 100, y: 100 } }), node("b", "action.notify.in_app", { position: { x: 300, y: 200 } })]);
    const { graph, groupId } = wrapInGroup(g, ["a", "b"], "Tidy", countingIds(takenIds(g)), size);
    expect(groupId).toBe("g1");
    expect(graph.nodes.every((n) => n.group === "g1")).toBe(true);
    const group = graph.groups[0];
    expect(group.position.x).toBeLessThan(100);
    expect(group.position.x + group.size.w).toBeGreaterThan(400);
    expect(group.position.y + group.size.h).toBeGreaterThan(250);
    const back = ungroup(graph, "g1");
    expect(back.groups).toEqual([]);
    expect(back.nodes.every((n) => n.group === null)).toBe(true);
  });

  it("moves dragged nodes into or out of groups by where their centre lands", () => {
    const g = graphOf([node("a", "action.notify.in_app", { position: { x: 50, y: 50 } }), node("b", "action.notify.in_app", { position: { x: 900, y: 900 }, group: "g1" })]);
    g.groups = [{ id: "g1", label: "G", collapsed: false, position: { x: 0, y: 0 }, size: { w: 400, h: 300 } }];
    const out = regroupAfterMove(g, ["a", "b"], size);
    expect(out.nodes.find((n) => n.id === "a")?.group).toBe("g1");
    expect(out.nodes.find((n) => n.id === "b")?.group).toBeNull();
  });

  it("fingerprints graphs regardless of key order", () => {
    const a = graphOf([node("a", "x", { config: { p: 1, q: 2 } })]);
    const b = graphOf([node("a", "x", { config: { q: 2, p: 1 } })]);
    expect(graphFingerprint(a)).toBe(graphFingerprint(b));
  });
});
