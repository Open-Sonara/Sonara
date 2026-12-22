"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the layers. The list shows the top layer first; drag a row, or press Alt with
 * the arrow keys, to move it. "Whole picture" holds what belongs to all layers. The inspector beside it is generated
 * from the catalog.
 */
import { Eye, EyeOff, GripVertical, Plus } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { addLayer, canAddLayer, duplicateLayer, moveLayer, removeLayer, resetLayer, updateLayer } from "@/lib/viz-app/editor/edit";
import { layerName } from "@/lib/viz-app/editor/targets";
import { useEditor } from "./context";
import { LayerInspector, SceneInspector } from "./inspector";
import { LayerPicker } from "./layer-picker";
import { WiderScreen } from "./parts";

export function LayersTab({ webgl }: { webgl: boolean }) {
  const { doc, change, selected, select, refused, wide } = useEditor();
  const [picking, setPicking] = useState(false);
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<number | null>(null);
  const list = useRef<HTMLOListElement>(null);
  const layers = doc.scene.layers;
  const shown = [...layers].reverse();
  const current = selected === "scene" ? null : (layers.find((l) => l.id === selected) ?? null);
  const index = current ? layers.indexOf(current) : -1;
  const bad = new Set((refused ?? []).filter((p) => p.tab === "layers" && p.layer).map((p) => p.layer));

  if (!wide) {
    return (
      <WiderScreen what="layers">
        <ol className="grid gap-1 text-sm">
          {shown.map((l) => (
            <li key={l.id} className="flex justify-between gap-2 border-b border-border py-1.5 last:border-0">
              <span>{layerName(l)}</span>
              <span className="text-muted-foreground">{l.visible ? CATALOG.layer(l.type)?.spec.label : "Hidden"}</span>
            </li>
          ))}
        </ol>
      </WiderScreen>
    );
  }

  const focusRow = (id: string) => requestAnimationFrame(() => list.current?.querySelector<HTMLElement>(`[data-layer="${id}"]`)?.focus());
  const move = (id: string, to: number) => {
    change((d) => moveLayer(d, id, to));
    focusRow(id);
  };

  return (
    <div className="@container" data-testid="viz-edit-layers">
      <div className="grid gap-6 @3xl:grid-cols-[15rem_minmax(0,1fr)]">
        <div className="grid content-start gap-2 @3xl:sticky @3xl:top-0 @3xl:self-start">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold" id="viz-layer-list-title">
              Layers <span className="font-normal text-muted-foreground">({layers.length} of {LIMITS.layers})</span>
            </h3>
            <Button type="button" size="sm" variant="outline" onClick={() => setPicking(true)} disabled={!canAddLayer(doc)} data-testid="viz-add-layer">
              <Plus className="size-4" aria-hidden />
              Add
            </Button>
          </div>
          <button
            type="button"
            onClick={() => select("scene")}
            aria-pressed={selected === "scene"}
            className={cn("flex items-center gap-2 rounded-md border border-border px-2.5 py-2 text-left text-sm outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring", selected === "scene" && "border-brand bg-brand/10", bad.has("scene") && "border-destructive")}
          >
            Whole picture
          </button>
          <ol ref={list} className="grid gap-1" aria-labelledby="viz-layer-list-title" aria-describedby="viz-layer-list-keys">
            {shown.map((layer) => {
              const at = layers.indexOf(layer);
              const name = layerName(layer);
              const kind = CATALOG.layer(layer.type)?.spec.label ?? layer.type;
              return (
                <li
                  key={layer.id}
                  draggable
                  onDragStart={(e) => {
                    setDragging(layer.id);
                    e.dataTransfer.effectAllowed = "move";
                    e.dataTransfer.setData("text/plain", layer.id);
                  }}
                  onDragOver={(e) => {
                    if (!dragging) return;
                    e.preventDefault();
                    setOver(at);
                  }}
                  onDragLeave={() => setOver((o) => (o === at ? null : o))}
                  onDrop={(e) => {
                    e.preventDefault();
                    if (dragging && dragging !== layer.id) change((d) => moveLayer(d, dragging, at));
                    setDragging(null);
                    setOver(null);
                  }}
                  onDragEnd={() => {
                    setDragging(null);
                    setOver(null);
                  }}
                  className={cn("flex items-center gap-1 rounded-md border border-transparent", over === at && dragging !== layer.id && "border-brand", dragging === layer.id && "opacity-50")}
                >
                  <GripVertical className="size-4 shrink-0 cursor-grab text-muted-foreground" aria-hidden />
                  <button
                    type="button"
                    data-layer={layer.id}
                    onClick={() => select(layer.id)}
                    aria-pressed={selected === layer.id}
                    onKeyDown={(e) => {
                      if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
                      e.preventDefault();
                      move(layer.id, e.key === "ArrowUp" ? at + 1 : at - 1);
                    }}
                    className={cn(
                      "flex min-w-0 flex-1 items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
                      selected === layer.id && "bg-brand/10 font-medium",
                      bad.has(layer.id) && "text-destructive",
                      !layer.visible && "text-muted-foreground",
                    )}
                  >
                    <span className="truncate">{name}</span>
                    {kind !== name && <span className="shrink-0 text-xs font-normal text-muted-foreground">{kind}</span>}
                  </button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-7"
                    aria-label={layer.visible ? `Hide ${name}` : `Show ${name}`}
                    aria-pressed={!layer.visible}
                    onClick={() => change((d) => updateLayer(d, layer.id, { visible: !layer.visible }))}
                  >
                    {layer.visible ? <Eye className="size-4" aria-hidden /> : <EyeOff className="size-4" aria-hidden />}
                  </Button>
                </li>
              );
            })}
          </ol>
          {layers.length === 0 && <p className="text-sm text-muted-foreground">No layers yet: add one to see something.</p>}
          <p id="viz-layer-list-keys" className="text-xs text-muted-foreground">
            The top layer is drawn last, over the others. Drag to reorder, or press Alt with the up and down arrows.
          </p>
        </div>

        <div className="min-w-0">
          {current ? (
            <LayerInspector
              key={current.id}
              layer={current}
              index={index}
              count={layers.length}
              onMove={(to) => change((d) => moveLayer(d, current.id, to))}
              onDuplicate={() => {
                const made = duplicateLayer(doc, current.id);
                if (!made) return;
                change(() => made.doc);
                select(made.id);
              }}
              onReset={() => change((d) => resetLayer(d, current.id))}
              onDelete={() => {
                const below = layers[index - 1] ?? layers[index + 1] ?? null;
                change((d) => removeLayer(d, current.id));
                select(below ? below.id : "scene");
              }}
            />
          ) : (
            <SceneInspector />
          )}
        </div>

        <LayerPicker
          open={picking}
          onOpenChange={setPicking}
          full={!canAddLayer(doc)}
          webgl={webgl}
          onPick={(type) => {
            const made = addLayer(doc, type);
            setPicking(false);
            if (!made) return;
            change(() => made.doc);
            select(made.id);
          }}
        />
      </div>
    </div>
  );
}
