import { describe, expect, it } from "vitest";
import { updateGroup } from "./graph";
import { GROUP_IN, GROUP_OUT, applyPositions, applyResize, fromSelection, parseRfId, rfId, toFlowEdges, toFlowNodes, toSelection } from "./mapping";
import { graphOf, node } from "./test-catalog";

const base = () => {
  const g = graphOf(
    [
      node("t", "trigger.manual", { position: { x: 0, y: 0 } }),
      node("a", "action.notify.in_app", { position: { x: 300, y: 0 }, group: "g1" }),
      node("b", "action.notify.in_app", { position: { x: 300, y: 200 }, group: "g1" }),
      node("c", "action.notify.in_app", { position: { x: 700, y: 0 } }),
    ],
    [
      ["t", "out", "a"],
      ["a", "out", "b"],
      ["b", "out", "c"],
    ],
  );
  g.groups = [{ id: "g1", label: "Tidy", collapsed: false, position: { x: 250, y: -50 }, size: { w: 400, h: 400 } }];
  g.notes = [{ id: "a1", text: "Why", position: { x: 0, y: 400 }, size: { w: 200, h: 100 } }];
  return g;
};

const opts = { selectedNodes: new Set<string>(), selectedEdges: new Set<string>(), measured: {} };

describe("graph → React Flow", () => {
  it("maps nodes, groups and notes with distinct ids and keeps node identity as data", () => {
    const g = base();
    const nodes = toFlowNodes(g, { ...opts, selectedNodes: new Set(["a", rfId("note", "a1")]), measured: { a: { width: 240, height: 90 } } });
    expect(nodes.map((n) => n.id)).toEqual(["group:g1", "t", "a", "b", "c", "note:a1"]);
    const a = nodes.find((n) => n.id === "a")!;
    expect(a.type).toBe("flowNode");
    expect(a.data).toBe(g.nodes[1]);
    expect(a.selected).toBe(true);
    expect(a.measured).toEqual({ width: 240, height: 90 });
    const group = nodes[0];
    expect(group).toMatchObject({ type: "flowGroup", width: 400, height: 400, zIndex: -1, data: { count: 2 } });
    expect(nodes[5]).toMatchObject({ type: "flowNote", width: 200, height: 100, selected: true });
  });

  it("maps ports to handles", () => {
    const edges = toFlowEdges(base(), { selectedEdges: new Set(["e2"]) });
    expect(edges[0]).toMatchObject({ id: "e1", source: "t", sourceHandle: "out", target: "a", targetHandle: "in", selected: false });
    expect(edges[1].selected).toBe(true);
  });

  it("collapses a group into one box: hides its nodes, drops inner edges and reroutes outside edges", () => {
    const g = updateGroup(base(), "g1", { collapsed: true });
    const nodes = toFlowNodes(g, opts);
    expect(nodes.find((n) => n.id === "a")?.hidden).toBe(true);
    expect(nodes.find((n) => n.id === "t")?.hidden).toBe(false);
    const group = nodes.find((n) => n.id === "group:g1")!;
    expect(group.width).toBeLessThan(400);
    const edges = toFlowEdges(g, { selectedEdges: new Set() });
    expect(edges.map((e) => e.id)).toEqual(["e1", "e3"]);
    expect(edges[0]).toMatchObject({ source: "t", target: "group:g1", targetHandle: GROUP_IN, data: { rerouted: true } });
    expect(edges[1]).toMatchObject({ source: "group:g1", sourceHandle: GROUP_OUT, target: "c", data: { sourcePort: "out" } });
  });
});

describe("React Flow → graph", () => {
  it("parses prefixed ids", () => {
    expect(parseRfId("group:g1")).toEqual({ kind: "group", id: "g1" });
    expect(parseRfId("note:a1")).toEqual({ kind: "note", id: "a1" });
    expect(parseRfId("n1")).toEqual({ kind: "node", id: "n1" });
  });

  it("converts selections both ways", () => {
    const s = toSelection(["a", "group:g1", "note:a1"], ["e1"]);
    expect(s).toEqual({ nodes: ["a"], edges: ["e1"], groups: ["g1"], notes: ["a1"] });
    expect([...fromSelection(s).nodes].sort()).toEqual(["a", "group:g1", "note:a1"]);
  });

  it("moves nodes and notes, and a group's nodes with the group", () => {
    const g = base();
    const moved = applyPositions(g, [
      { id: "group:g1", position: { x: 260, y: -40 } },
      { id: "c", position: { x: 710.4, y: 5 } },
      { id: "note:a1", position: { x: 1, y: 2 } },
    ]);
    expect(moved.groups[0].position).toEqual({ x: 260, y: -40 });
    expect(moved.nodes.find((n) => n.id === "a")?.position).toEqual({ x: 310, y: 10 });
    expect(moved.nodes.find((n) => n.id === "c")?.position).toEqual({ x: 710, y: 5 });
    expect(moved.nodes.find((n) => n.id === "t")).toBe(g.nodes[0]);
    expect(moved.notes[0].position).toEqual({ x: 1, y: 2 });
  });

  it("doesn't move a node twice when it was dragged along with its group", () => {
    const moved = applyPositions(base(), [
      { id: "group:g1", position: { x: 260, y: -50 } },
      { id: "a", position: { x: 310, y: 0 } },
    ]);
    expect(moved.nodes.find((n) => n.id === "a")?.position).toEqual({ x: 310, y: 0 });
    expect(moved.nodes.find((n) => n.id === "b")?.position).toEqual({ x: 310, y: 200 });
  });

  it("resizes groups and notes without moving nodes", () => {
    const g = applyResize(base(), "group:g1", { width: 500.2, height: 450 }, { x: 240, y: -50 });
    expect(g.groups[0]).toMatchObject({ size: { w: 500, h: 450 }, position: { x: 240, y: -50 } });
    expect(g.nodes[1].position).toEqual({ x: 300, y: 0 });
    expect(applyResize(base(), "note:a1", { width: 300, height: 150 }).notes[0].size).toEqual({ w: 300, h: 150 });
  });
});
