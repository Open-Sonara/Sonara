import { describe, expect, it } from "vitest";
import { checkGraph } from "@/lib/visualizer/scene/graph";
import type { Graph, PresetDocument } from "@/lib/visualizer/scene/types";
import { arrange } from "./arrange";
import { blankPreset } from "./blank";
import { addLayer, putMapping, setGraph } from "./edit";
import { addNode, connectPorts, copyNodes, disconnect, graphView, nodeKey, pasteNodes, readClip, removeNodes, targetKey } from "./graph-view";

function withBars(): PresetDocument {
  return addLayer(blankPreset("Test"), "spectrum")!.doc;
}

/** A sound node and a smoothing node, not yet connected. */
function twoNodes(doc: PresetDocument): { doc: PresetDocument; sound: string; smooth: string } {
  const a = addNode(doc.scene.graph, "source", 0, 0)!;
  const b = addNode(a.graph, "smooth", 260, 0)!;
  return { doc: setGraph(doc, b.graph), sound: a.id, smooth: b.id };
}

describe("the node graph on the canvas", () => {
  it("shows every layer as a node with the inputs a person usually wants", () => {
    const view = graphView(withBars().scene);
    const bars = view.nodes.find((n) => n.key === targetKey("spectrum"))!;
    expect(bars.kind).toBe("target");
    expect(bars.inputs.length).toBeGreaterThan(0);
    expect(bars.inputs.length).toBeLessThanOrEqual(10);
    expect(bars.total).toBeGreaterThanOrEqual(bars.inputs.length);
    expect(view.nodes.some((n) => n.key === targetKey("scene"))).toBe(true);
    const unfolded = graphView(withBars().scene, undefined, new Set(["spectrum"])).nodes.find((n) => n.key === targetKey("spectrum"))!;
    expect(unfolded.inputs.length).toBe(unfolded.total);
  });

  it("connects matching ports and refuses others with a reason", () => {
    const { doc, sound, smooth } = twoNodes(withBars());
    const view = graphView(doc.scene);
    const ok = connectPorts(doc.scene, view, { node: nodeKey(sound), port: "value" }, { node: nodeKey(smooth), port: "value" });
    expect("graph" in ok && ok.graph.edges).toEqual([{ from: `${sound}.value`, to: `${smooth}.value` }]);
    const nowhere = connectPorts(doc.scene, view, { node: nodeKey(sound), port: "value" }, { node: nodeKey("gone"), port: "value" });
    expect(nowhere).toEqual({ problem: "That connection leads nowhere." });

    // A wire into a layer becomes an output node in the document.
    const next = setGraph(doc, "graph" in ok ? ok.graph : null);
    const into = connectPorts(next.scene, graphView(next.scene), { node: nodeKey(smooth), port: "value" }, { node: targetKey("spectrum"), port: "layers.spectrum.params.height" });
    if (!("graph" in into)) throw new Error(into.problem);
    const output = into.graph.nodes.find((n) => n.type === "output")!;
    expect(output.params).toMatchObject({ target: "layers.spectrum.params.height", mode: "set" });
    expect(checkGraph(into.graph).problems).toEqual([]);
    const shown = graphView(setGraph(next, into.graph).scene);
    expect(shown.edges.find((e) => e.output === output.id)?.to).toEqual({ node: targetKey("spectrum"), port: "layers.spectrum.params.height" });
    // Taking that wire away takes the output node with it.
    expect(disconnect(setGraph(next, into.graph).scene, `o:${output.id}`).nodes.some((n) => n.id === output.id)).toBe(false);
  });

  it("won't let two things move one value", () => {
    const { doc, sound } = twoNodes(putMapping(withBars(), { id: "m1", enabled: true, source: "bass", target: "layers.spectrum.params.height", mode: "set", min: 0, max: 1, sensitivity: 1, threshold: 0, invert: false, curve: "linear", attack: 50, release: 300 }));
    const refused = connectPorts(doc.scene, graphView(doc.scene), { node: nodeKey(sound), port: "value" }, { node: targetKey("spectrum"), port: "layers.spectrum.params.height" });
    expect("problem" in refused && refused.problem).toMatch(/already reacts to the music/);
    // The layer's node says so before anyone tries.
    const inputs = graphView(doc.scene).nodes.find((n) => n.key === targetKey("spectrum"))!.inputs;
    expect(inputs.find((p) => p.id === "layers.spectrum.params.height")?.reacts).toBe(true);
    expect(inputs.filter((p) => p.reacts)).toHaveLength(1);
  });

  it("removes nodes with their wires and the outputs they fed", () => {
    const { doc, sound } = twoNodes(withBars());
    const into = connectPorts(doc.scene, graphView(doc.scene), { node: nodeKey(sound), port: "value" }, { node: targetKey("spectrum"), port: "layers.spectrum.params.height" });
    if (!("graph" in into)) throw new Error(into.problem);
    const left = removeNodes(into.graph, [sound]);
    expect(left.nodes.map((n) => n.type)).toEqual(["smooth"]);
    expect(left.edges).toEqual([]);
  });

  it("copies and pastes nodes with new ids and the wires between them", () => {
    const { doc, sound, smooth } = twoNodes(withBars());
    const wired = connectPorts(doc.scene, graphView(doc.scene), { node: nodeKey(sound), port: "value" }, { node: nodeKey(smooth), port: "value" });
    if (!("graph" in wired)) throw new Error(wired.problem);
    const scene = setGraph(doc, wired.graph).scene;
    const clip = copyNodes(scene.graph, [sound, smooth])!;
    expect(readClip(JSON.stringify(clip))).toEqual(clip);
    expect(readClip("not json")).toBeNull();
    expect(readClip(JSON.stringify({ format: "other", nodes: [], edges: [] }))).toBeNull();
    const pasted = pasteNodes(scene, clip, 40, 40);
    expect(pasted.ids).toHaveLength(2);
    expect(pasted.ids.some((id) => id === sound || id === smooth)).toBe(false);
    expect(pasted.graph.nodes).toHaveLength(4);
    expect(pasted.graph.edges).toHaveLength(2);
  });

  it("arranges boxes left to right and keeps their corner", () => {
    const boxes = [
      { id: "a", x: 100, y: 50, width: 200, height: 80 },
      { id: "b", x: 100, y: 50, width: 200, height: 80 },
    ];
    const placed = arrange(boxes, [{ from: "a", to: "b" }]);
    expect(placed.a.x).toBeLessThan(placed.b.x);
    expect(Math.min(placed.a.x, placed.b.x)).toBe(100);
    expect(Math.min(placed.a.y, placed.b.y)).toBe(50);
    expect(arrange([], [])).toEqual({});
  });

  it("keeps a node the editor added within the limits", () => {
    const graph: Graph = { nodes: Array.from({ length: 64 }, (_, i) => ({ id: `n${i}`, type: "time", x: 0, y: 0, params: {} })), edges: [] };
    expect(addNode(graph, "time", 0, 0)).toBeNull();
    expect(addNode(undefined, "output", 0, 0)).toBeNull();
    expect(addNode(undefined, "nothing", 0, 0)).toBeNull();
  });
});
