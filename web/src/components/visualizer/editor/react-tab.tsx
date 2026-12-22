"use client";

/**
 * Sonara Visualizer (Phase 44), editor: "React to music". Beside every number that can move there is a button that
 * opens `ReactPanel` under it; this tab lists every connection of the preset and offers ready-made ones for its layers.
 */
import { Plus, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { connect } from "@/lib/visualizer/scene/ranges";
import { sourceById } from "@/lib/visualizer/scene/sources";
import { mappingsOf, putMapping } from "@/lib/viz-app/editor/edit";
import { readyMade } from "@/lib/viz-app/editor/ready";
import { movableTargets, targetLabel } from "@/lib/viz-app/editor/targets";
import { useEditor } from "./context";
import { MappingEditor } from "./mapping-editor";
import { Section, WiderScreen } from "./parts";
import { TargetPicker } from "./target-picker";

const QUICK = ["bass", "mid", "treble", "energy", "beat", "loudness"];

/** The connections of one number, opened from its "React to music" button. */
export function ReactPanel({ path }: { path: string }) {
  const { doc, change, react } = useEditor();
  const list = mappingsOf(doc, path);
  const full = doc.scene.mappings.length >= LIMITS.mappings;
  const add = (source: string) => {
    const made = connect(doc.scene, source, path, CATALOG);
    if (made) change((d) => putMapping(d, made));
  };
  return (
    <div className="grid gap-4 rounded-lg border border-border bg-card p-3" data-testid="viz-react-panel" role="region" aria-label={`React to music: ${targetLabel(doc.scene, path)}`}>
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium">React to music</p>
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label="Close" onClick={() => react(null)}>
          <X className="size-4" aria-hidden />
        </Button>
      </div>
      {list.map((m) => (
        <MappingEditor key={m.id} mapping={m} fixedTarget />
      ))}
      <div className="grid gap-2">
        <p className="text-[0.8rem] text-muted-foreground">{list.length ? "Add another:" : "Choose what it listens to:"}</p>
        <div className="flex flex-wrap gap-1.5">
          {QUICK.map((id) => (
            <Button key={id} type="button" variant="outline" size="sm" disabled={full} onClick={() => add(id)}>
              <Plus className="size-3.5" aria-hidden />
              {sourceById(id)?.label ?? id}
            </Button>
          ))}
        </div>
        {full && <p className="text-[0.8rem] text-muted-foreground">A preset has at most {LIMITS.mappings} connections.</p>}
      </div>
    </div>
  );
}

export function ReactTab() {
  const { doc, change, wide, refused } = useEditor();
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const ready = useMemo(() => readyMade(doc.scene), [doc.scene]);
  const mappings = doc.scene.mappings;
  const bad = new Set((refused ?? []).filter((p) => p.at.startsWith("mapping:")).map((p) => p.at.slice(8)));
  const first = useMemo(() => movableTargets(doc.scene)[0]?.path ?? null, [doc.scene]);

  if (!wide) {
    return (
      <WiderScreen what="connections to the music">
        <ul className="grid gap-1 text-sm">
          {mappings.map((m) => (
            <li key={m.id} className="border-b border-border py-1.5 last:border-0">
              {sourceById(m.source)?.label ?? m.source} → {targetLabel(doc.scene, m.target)}
              {!m.enabled && <span className="text-muted-foreground"> (off)</span>}
            </li>
          ))}
          {mappings.length === 0 && <li className="text-muted-foreground">Nothing reacts to the music yet.</li>}
        </ul>
      </WiderScreen>
    );
  }

  return (
    <div className="grid gap-8" data-testid="viz-edit-react">
      <Section title="Ready-made" description="One click, and the picture reacts. Everything can be changed afterwards.">
        {ready.length ? (
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {ready.map((r) => (
              <li key={r.key}>
                <button
                  type="button"
                  onClick={() => {
                    change((d) => putMapping(d, r.mapping));
                    setOpen(r.mapping.id);
                  }}
                  className="flex w-full items-center gap-2 rounded-md border border-border px-3 py-2 text-left text-sm outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <Plus className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  {r.label}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">{mappings.length >= LIMITS.mappings ? `The preset has as many connections as it can hold (${LIMITS.mappings}).` : "Nothing more to suggest for these layers."}</p>
        )}
      </Section>

      <Section
        title={`Connections (${mappings.length})`}
        description="Every number that moves with the music. The button beside a number in Layers opens its own."
        action={
          <Button type="button" variant="outline" size="sm" disabled={mappings.length >= LIMITS.mappings || !first} onClick={() => setAdding(first)}>
            <Plus className="size-4" aria-hidden />
            New
          </Button>
        }
      >
        {adding !== null && (
          <div className="grid gap-3 rounded-lg border border-border p-3">
            <TargetPicker scene={doc.scene} value={adding} onChange={setAdding} label="What should move?" />
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                onClick={() => {
                  const made = connect(doc.scene, "bass", adding, CATALOG);
                  if (made) {
                    change((d) => putMapping(d, made));
                    setOpen(made.id);
                  }
                  setAdding(null);
                }}
              >
                Connect
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(null)}>
                Cancel
              </Button>
            </div>
          </div>
        )}
        {mappings.length === 0 && adding === null && <p className="text-sm text-muted-foreground">Nothing reacts to the music yet. Start with a ready-made one above.</p>}
        <ul className="grid gap-2">
          {mappings.map((m) => (
            <li key={m.id} className={cn("rounded-lg border border-border", bad.has(m.id) && "border-destructive")}>
              <button
                type="button"
                aria-expanded={open === m.id}
                onClick={() => setOpen(open === m.id ? null : m.id)}
                className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className={cn(!m.enabled && "text-muted-foreground")}>
                  {sourceById(m.source)?.label ?? m.source} → {targetLabel(doc.scene, m.target)}
                </span>
                <span className="text-xs text-muted-foreground">{m.enabled ? "" : "Off"}</span>
              </button>
              {open === m.id && (
                <div className="border-t border-border p-3">
                  <MappingEditor mapping={m} />
                </div>
              )}
            </li>
          ))}
        </ul>
      </Section>
    </div>
  );
}
