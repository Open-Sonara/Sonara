"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the node graph, for authors who want more than "React to music". The canvas and its
 * library load only when this tab is opened.
 */
import { lazy, Suspense } from "react";
import { nodeByType } from "@/lib/visualizer/scene/nodes";
import { targetLabel } from "@/lib/viz-app/editor/targets";
import { useEditor } from "./context";
import { WiderScreen } from "./parts";

const GraphEditor = lazy(() => import("./graph/graph-editor"));

export function NodesTab() {
  const { doc, wide } = useEditor();
  const nodes = doc.scene.graph?.nodes ?? [];
  if (!wide) {
    const outputs = nodes.filter((n) => nodeByType(n.type)?.group === "output");
    return (
      <WiderScreen what="the node graph">
        <p className="text-sm">
          {nodes.length - outputs.length} nodes{outputs.length ? `, moving ${outputs.map((o) => targetLabel(doc.scene, String(o.params.target ?? ""))).join(", ")}` : ""}.
        </p>
      </WiderScreen>
    );
  }
  return (
    <div className="grid gap-3" data-testid="viz-edit-nodes">
      <p className="text-[0.8rem] text-muted-foreground">
        Nodes listen to the music, count time and shape values; a wire into a layer moves what it ends at. Values on the wires are live.
      </p>
      <Suspense fallback={<p className="text-sm text-muted-foreground">Loading the graph…</p>}>
        <GraphEditor />
      </Suspense>
    </div>
  );
}
