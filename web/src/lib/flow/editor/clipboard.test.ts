import { describe, expect, it } from "vitest";
import { CLIPBOARD_FORMAT, copySelection, parseClipboard, pastePayload, payloadOrigin, serializeClipboard } from "./clipboard";
import { takenIds } from "./graph";
import { countingIds, graphOf, node } from "./test-catalog";

const graph = () => {
  const g = graphOf(
    [
      node("t", "trigger.manual"),
      node("a", "action.notify.in_app", { position: { x: 100, y: 50 }, config: { message: "Hi" }, group: "g1" }),
      node("b", "action.notify.in_app", { position: { x: 300, y: 50 }, group: "g1" }),
      node("c", "action.notify.in_app", { position: { x: 500, y: 50 } }),
    ],
    [
      ["t", "out", "a"],
      ["a", "out", "b"],
      ["b", "out", "c"],
    ],
  );
  g.groups = [{ id: "g1", label: "Pair", collapsed: false, position: { x: 80, y: 0 }, size: { w: 400, h: 200 } }];
  g.notes = [{ id: "a1", text: "Note", position: { x: 0, y: 300 }, size: { w: 100, h: 80 } }];
  return g;
};

describe("copy", () => {
  it("keeps only edges between copied nodes and drops groups that weren't copied", () => {
    const payload = copySelection(graph(), { nodes: ["a", "b"], edges: [], groups: [], notes: [] })!;
    expect(payload.format).toBe(CLIPBOARD_FORMAT);
    expect(payload.nodes.map((n) => n.id)).toEqual(["a", "b"]);
    expect(payload.nodes.every((n) => n.group === null)).toBe(true);
    expect(payload.edges.map((e) => e.id)).toEqual(["e2"]);
  });

  it("brings a selected group's nodes along", () => {
    const payload = copySelection(graph(), { nodes: [], edges: [], groups: ["g1"], notes: ["a1"] })!;
    expect(payload.nodes.map((n) => n.id)).toEqual(["a", "b"]);
    expect(payload.nodes.every((n) => n.group === "g1")).toBe(true);
    expect(payload.groups).toHaveLength(1);
    expect(payload.notes).toHaveLength(1);
  });

  it("returns null for an empty selection, and copies are independent of the graph", () => {
    expect(copySelection(graph(), { nodes: [], edges: ["e1"], groups: [], notes: [] })).toBeNull();
    const g = graph();
    const payload = copySelection(g, { nodes: ["a"], edges: [], groups: [], notes: [] })!;
    (payload.nodes[0].config as { message: string }).message = "changed";
    expect(g.nodes[1].config.message).toBe("Hi");
  });
});

describe("clipboard text", () => {
  it("round-trips and ignores foreign text", () => {
    const payload = copySelection(graph(), { nodes: ["a", "b"], edges: [], groups: [], notes: [] })!;
    expect(parseClipboard(serializeClipboard(payload))).toEqual(payload);
    expect(parseClipboard("hello")).toBeNull();
    expect(parseClipboard('{"format":"other"}')).toBeNull();
    expect(parseClipboard(`{"format":"${CLIPBOARD_FORMAT}","version":1,"nodes":[]}`)).toBeNull();
  });

  it("drops edges that point outside the payload", () => {
    const text = JSON.stringify({
      format: CLIPBOARD_FORMAT,
      version: 1,
      nodes: [{ id: "x", type: "action.notify.in_app", position: { x: 0, y: 0 } }],
      edges: [{ id: "e", source: "x", source_port: "out", target: "gone", target_port: "in" }],
    });
    const parsed = parseClipboard(text)!;
    expect(parsed.edges).toEqual([]);
    expect(parsed.nodes[0]).toMatchObject({ label: null, config: {}, group: null, disabled: false });
  });
});

describe("paste", () => {
  it("gives everything new ids, keeps internal edges and group membership, and selects the pasted items", () => {
    const g = graph();
    const payload = copySelection(g, { nodes: [], edges: [], groups: ["g1"], notes: ["a1"] })!;
    const { graph: out, selection } = pastePayload(g, payload, countingIds(takenIds(g)), { x: 40, y: 40 });
    expect(out.nodes).toHaveLength(6);
    const pasted = out.nodes.slice(4);
    expect(pasted.map((n) => n.id)).toEqual(["n1", "n2"]);
    expect(pasted[0].position).toEqual({ x: 140, y: 90 });
    expect(pasted.every((n) => n.group === "g2")).toBe(true);
    const newEdge = out.edges[out.edges.length - 1];
    expect(newEdge).toMatchObject({ source: "n1", target: "n2", source_port: "out", target_port: "in" });
    expect(newEdge.id).not.toBe("e2");
    expect(out.groups.map((x) => x.id)).toEqual(["g1", "g2"]);
    expect(out.notes[1].id).not.toBe("a1");
    expect(selection).toEqual({ nodes: ["n1", "n2"], edges: [newEdge.id], groups: ["g2"], notes: [out.notes[1].id] });
  });

  it("can paste the same payload twice without clashes", () => {
    const g = graph();
    const payload = copySelection(g, { nodes: ["a", "b"], edges: [], groups: [], notes: [] })!;
    const ids = countingIds(takenIds(g));
    const once = pastePayload(g, payload, ids, { x: 10, y: 10 }).graph;
    const twice = pastePayload(once, payload, ids, { x: 20, y: 20 }).graph;
    const all = [...twice.nodes.map((n) => n.id), ...twice.edges.map((e) => e.id)];
    expect(new Set(all).size).toBe(all.length);
  });

  it("finds the payload's top-left corner", () => {
    const payload = copySelection(graph(), { nodes: ["b", "c"], edges: [], groups: [], notes: ["a1"] })!;
    expect(payloadOrigin(payload)).toEqual({ x: 0, y: 50 });
  });
});
