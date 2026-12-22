"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the inspector, generated from the catalog's ParamSpecs. For a layer: its name,
 * visibility, opacity and blending, ready-made connections, its parameters by group (the advanced ones folded), its code,
 * its place, its mask and its effects. For the whole picture: effects over everything, the camera (with 3D layers) and the
 * transition into the preset.
 */
import { ArrowDown, ArrowUp, Copy, Plus, RotateCcw, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { EFFECTS } from "@/lib/visualizer/effects/index";
import { COLOR_SLOTS, fromSlot, IMAGE_SLOTS, NUMBER_SLOTS, toSlot, type DeclaredParam } from "@/lib/visualizer/layers/shader/declare";
import type { ShaderPlan } from "@/lib/visualizer/layers/shader/plan";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { BLENDS, CAMERA_PARAMS, LAYER_PARAMS, MASKS, TRANSFORM_PARAMS } from "@/lib/visualizer/scene/common";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { linkOn, linksOf, withLink } from "@/lib/visualizer/scene/links";
import type { CodeParam, ParamList, ParamSpec, ParamValue } from "@/lib/visualizer/scene/schema";
import type { Layer, Mask } from "@/lib/visualizer/scene/types";
import { TRANSITIONS } from "@/lib/visualizer/transitions/index";
import { addEffect, effectLimit, effectsAt, moveEffect, removeEffect, setEffectEnabled, setTransition, setValue, setValues, updateLayer, type EffectPlace } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { newlyDeclared, planOf, referenceFor } from "@/lib/viz-app/editor/shader";
import { effectName, layerName, shownWith, usesCamera } from "@/lib/viz-app/editor/targets";
import { CodeEditor } from "./code-editor";
import { useEditor } from "./context";
import { NumberField } from "./fields/number-field";
import { ParamField } from "./fields/param-field";
import { Folded, Refused, Section } from "./parts";

const LAYER_GROUP = "Settings";

/** Parameters in the order of their groups' first appearance, without code; advanced ones apart. */
export function grouped(list: ParamList, values: Record<string, unknown> | undefined): { title: string; main: ParamSpec[]; advanced: ParamSpec[] }[] {
  const out: { title: string; main: ParamSpec[]; advanced: ParamSpec[] }[] = [];
  for (const spec of list) {
    if (spec.type === "code" || !shownWith(spec, list, values as never)) continue;
    const title = spec.group ?? LAYER_GROUP;
    let group = out.find((g) => g.title === title);
    if (!group) out.push((group = { title, main: [], advanced: [] }));
    (spec.advanced ? group.advanced : group.main).push(spec);
  }
  return out;
}

function Params({ list, values, base, idPrefix, hidden }: { list: ParamList; values: Record<string, unknown>; base: string; idPrefix: string; hidden?: ReadonlySet<string> }) {
  const groups = grouped(hidden ? list.filter((p) => !hidden.has(p.key)) : list, values);
  const advanced = groups.flatMap((g) => g.advanced.map((spec) => ({ spec, group: g.title })));
  return (
    <>
      {groups
        .filter((g) => g.main.length)
        .map((group) => (
          <Section key={group.title} title={group.title} id={`${idPrefix}-${group.title}`}>
            <div className="grid gap-4">
              {group.main.map((spec) => (
                <ParamField key={spec.key} spec={spec} path={`${base}.${spec.key}`} value={values[spec.key] as never} />
              ))}
            </div>
          </Section>
        ))}
      {advanced.length > 0 && (
        <Folded title="More settings" count={advanced.length}>
          {advanced.map(({ spec }) => (
            <ParamField key={spec.key} spec={spec} path={`${base}.${spec.key}`} value={values[spec.key] as never} />
          ))}
        </Folded>
      )}
    </>
  );
}


/** Where a code layer keeps what its code declares; shown only through the declarations. */
const SLOT_KEYS: ReadonlySet<string> = new Set([...Array.from({ length: NUMBER_SLOTS }, (_, i) => `p${i + 1}`), ...COLOR_SLOTS, ...IMAGE_SLOTS, "colors"]);

/** A value the shader code declares, in the code's own units; the document keeps 0–1 in a slot. */
function DeclaredField({ param, layer, spec }: { param: DeclaredParam; layer: Layer; spec: ParamList }) {
  const base = `layers.${layer.id}.params`;
  const slotSpec = (slot: string) => spec.find((p) => p.key === slot);
  const raw = (slot: string) => layer.params[slot];
  if (param.type === "color" || param.type === "gradient" || param.type === "image") {
    const s = slotSpec(param.slots[0]);
    if (!s) return null;
    return <ParamField spec={{ ...s, label: param.label } as ParamSpec} path={`${base}.${param.slots[0]}`} value={raw(param.slots[0]) as ParamValue} />;
  }
  if (param.type === "bool") {
    return <ParamField spec={{ key: param.slots[0], label: param.label, type: "boolean", default: false }} path={`${base}.${param.slots[0]}`} value={Number(raw(param.slots[0]) ?? 0) >= 0.5} plain toStored={(v) => (v ? 1 : 0)} />;
  }
  if (param.type === "choice" && param.choices) {
    const now = fromSlot(param, Number(raw(param.slots[0]) ?? 0));
    return (
      <ParamField
        spec={{ key: param.slots[0], label: param.label, type: "choice", default: String(param.choices[0]?.value ?? 0), choices: param.choices.map((c) => ({ value: String(c.value), label: c.label })) }}
        path={`${base}.${param.slots[0]}`}
        value={String(now)}
        plain
        toStored={(v) => toSlot(param, Number(v))}
      />
    );
  }
  return (
    <>
      {param.slots.map((slot, part) => {
        const least = param.min[part] ?? 0;
        const most = param.max[part] ?? 1;
        const span = most - least;
        const step = param.type === "int" ? 1 : span <= 2 ? 0.01 : span <= 20 ? 0.1 : 1;
        const label = param.slots.length > 1 ? `${param.label} ${part === 0 ? "x" : "y"}` : param.label;
        return (
          <ParamField
            key={slot}
            spec={{ key: slot, label, type: param.type === "int" ? "integer" : "number", default: least, min: least, max: most, step, animatable: true }}
            path={`${base}.${slot}`}
            value={fromSlot(param, Number(raw(slot) ?? 0), part)}
            toStored={(v) => toSlot(param, Number(v), part)}
          />
        );
      })}
    </>
  );
}

function DeclaredFields({ plan, layer, spec }: { plan: ShaderPlan; layer: Layer; spec: ParamList }) {
  if (!plan.params.length) return null;
  return (
    <Section title="Values from the code" description="What the code declares, in its own units. They can react to music and be controls.">
      <div className="grid gap-4">
        {plan.params.map((param) => (
          <DeclaredField key={`${param.name}-${param.slots.join(",")}`} param={param} layer={layer} spec={spec} />
        ))}
      </div>
    </Section>
  );
}

function EffectList({ place, title, description }: { place: EffectPlace; title: string; description: string }) {
  const { doc, change, refused } = useEditor();
  const list = effectsAt(doc, place);
  const limit = effectLimit(place);
  const [adding, setAdding] = useState("");
  const base = place === "scene" ? "effects" : `layers.${place.layer}.effects`;
  const options = EFFECTS.map((e) => ({ value: e.spec.type, label: e.spec.label, description: e.spec.help }));
  return (
    <Section title={title} description={description}>
      {list.length === 0 && <p className="text-sm text-muted-foreground">None.</p>}
      <ol className="grid gap-3">
        {list.map((effect, i) => {
          const spec = CATALOG.effect(effect.type)?.spec;
          const name = effectName(effect);
          return (
            <li key={`${effect.type}-${i}`} className="grid gap-3 rounded-md border border-border p-3">
              <div className="flex items-center justify-between gap-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <Switch checked={effect.enabled} onCheckedChange={(on) => change((d) => setEffectEnabled(d, place, i, on))} aria-label={`${name} on`} />
                  {name}
                </label>
                <div className="flex items-center">
                  <Button type="button" variant="ghost" size="icon" aria-label={`Move ${name} earlier`} disabled={i === 0} onClick={() => change((d) => moveEffect(d, place, i, i - 1))}>
                    <ArrowUp className="size-4" aria-hidden />
                  </Button>
                  <Button type="button" variant="ghost" size="icon" aria-label={`Move ${name} later`} disabled={i === list.length - 1} onClick={() => change((d) => moveEffect(d, place, i, i + 1))}>
                    <ArrowDown className="size-4" aria-hidden />
                  </Button>
                  <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${name}`} onClick={() => change((d) => removeEffect(d, place, i))}>
                    <Trash2 className="size-4" aria-hidden />
                  </Button>
                </div>
              </div>
              {spec ? (
                effect.enabled && (
                  <div className="grid gap-4">
                    {grouped(spec.params, effect.params).flatMap((g) => [...g.main, ...g.advanced]).map((p) => (
                      <ParamField key={p.key} spec={p} path={`${base}.${i}.${p.key}`} value={effect.params[p.key]} />
                    ))}
                  </div>
                )
              ) : (
                <p className="text-sm text-muted-foreground">This version of Sonara doesn&apos;t know this effect.</p>
              )}
              <Refused messages={problemsAt(refused, place === "scene" ? `effects.${i}` : `layers.${place.layer}.effects.${i}`)} />
            </li>
          );
        })}
      </ol>
      {list.length < limit ? (
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-48 flex-1">
            <SelectField value={adding} onValueChange={setAdding} options={options} placeholder="Choose an effect" aria-label={`Effect to add to ${title.toLowerCase()}`} />
          </div>
          <Button
            type="button"
            variant="outline"
            disabled={!adding}
            onClick={() => {
              change((d) => addEffect(d, place, adding) ?? d);
              setAdding("");
            }}
          >
            <Plus className="size-4" aria-hidden />
            Add
          </Button>
        </div>
      ) : (
        <p className="text-[0.8rem] text-muted-foreground">At most {limit} here.</p>
      )}
    </Section>
  );
}

function MaskFields({ layer }: { layer: Layer }) {
  const { doc, change, refused } = useEditor();
  const mask = layer.mask;
  const others = doc.scene.layers.filter((l) => l.id !== layer.id);
  const set = (next: Partial<Mask> | null, key?: string) =>
    change((d) => {
      if (next === null) return updateLayer(d, layer.id, { mask: null });
      const current = d.scene.layers.find((l) => l.id === layer.id)?.mask ?? { type: "circle", size: 0.8, feather: 0.05, invert: false };
      const merged = { ...current, ...next } as Mask;
      if (merged.type === "layer" && !merged.layer) merged.layer = others[0]?.id;
      if (merged.type !== "layer") delete merged.layer;
      return updateLayer(d, layer.id, { mask: merged });
    }, key);
  const options = [{ value: "none", label: "None" }, ...MASKS.filter((m) => m.id !== "layer" || others.length > 0).map((m) => ({ value: m.id, label: m.label }))];
  return (
    <Section title="Mask" description="Shows the layer only inside a shape.">
      <div className="grid gap-1.5">
        <label htmlFor={`viz-mask-${layer.id}`} className="text-sm font-medium">
          Shape
        </label>
        <SelectField id={`viz-mask-${layer.id}`} value={mask?.type ?? "none"} onValueChange={(v) => set(v === "none" ? null : { type: v as Mask["type"] })} options={options} />
      </div>
      {mask?.type === "layer" && (
        <div className="grid gap-1.5">
          <label htmlFor={`viz-mask-layer-${layer.id}`} className="text-sm font-medium">
            The shape of
          </label>
          <SelectField id={`viz-mask-layer-${layer.id}`} value={mask.layer ?? ""} onValueChange={(v) => set({ layer: v })} options={others.map((l) => ({ value: l.id, label: layerName(l) }))} />
        </div>
      )}
      {mask && (
        <div className="grid gap-4">
          <NumberField spec={{ label: "Size", min: 0, max: 2, step: 0.01, type: "number", unit: "×" }} value={mask.size} onChange={(size) => set({ size }, `mask.${layer.id}.size`)} />
          <NumberField spec={{ label: "Soft edge", min: 0, max: 1, step: 0.01, type: "number" }} value={mask.feather} onChange={(feather) => set({ feather }, `mask.${layer.id}.feather`)} />
          <label className="flex items-center justify-between gap-3 text-sm font-medium">
            Outside instead of inside
            <Switch checked={mask.invert} onCheckedChange={(invert) => set({ invert })} />
          </label>
        </div>
      )}
      <Refused messages={problemsAt(refused, `layers.${layer.id}.mask`)} />
    </Section>
  );
}

function Links({ layer }: { layer: Layer }) {
  const { doc, change } = useEditor();
  const links = linksOf(layer.type, CATALOG);
  if (!links.length) return null;
  return (
    <Section title="Ready-made connections" description="Each switch connects something in the music to this layer.">
      <div className="grid gap-2">
        {links.map((link) => {
          const on = linkOn(doc.scene, layer.id, link);
          const full = !on && doc.scene.mappings.length + link.mappings.length > LIMITS.mappings;
          return (
            <label key={link.id} className="flex items-center justify-between gap-3 text-sm">
              {link.label}
              <Switch checked={on} disabled={full} onCheckedChange={(next) => change((d) => ({ ...d, scene: withLink(d.scene, layer.id, link, next) }))} />
            </label>
          );
        })}
      </div>
    </Section>
  );
}

export function LayerInspector({ layer, index, count, onDuplicate, onDelete, onReset, onMove }: { layer: Layer; index: number; count: number; onDuplicate(): void; onDelete(): void; onReset(): void; onMove(to: number): void }) {
  const { change, refused, problems, codeWaits, runCode } = useEditor();
  const spec = CATALOG.layer(layer.type)?.spec;
  const name = layerName(layer);
  const base = `layers.${layer.id}`;
  const codes = (spec?.params ?? []).filter((p): p is CodeParam => p.type === "code");
  const stageProblem = problems.find((p) => p.path === base);
  const glsl = codes.find((p) => p.language === "glsl");
  const codeText = glsl ? String(layer.params[glsl.key] ?? glsl.default) : null;
  const plan = useMemo(() => (codeText === null ? null : planOf(codeText)), [codeText]);
  const reference = useMemo(() => referenceFor(layer.type, plan), [layer.type, plan]);
  const [nameText, setNameText] = useState<string | null>(null);

  return (
    <div className="grid gap-7" data-testid="viz-inspector">
      <div className="grid gap-3">
        <div className="flex flex-wrap items-end gap-2">
          <div className="grid min-w-0 flex-1 gap-1.5">
            <label htmlFor="viz-layer-name" className="text-sm font-medium">
              Name
            </label>
            <Input
              id="viz-layer-name"
              value={nameText ?? layer.name ?? ""}
              placeholder={spec?.label ?? layer.type}
              maxLength={LIMITS.label}
              onChange={(e) => setNameText(e.target.value)}
              onBlur={() => {
                if (nameText !== null) change((d) => updateLayer(d, layer.id, { name: nameText.trim() }));
                setNameText(null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
              }}
            />
          </div>
          <div className="flex items-center">
            <Button type="button" variant="ghost" size="icon" aria-label={`Move ${name} up`} title="Move up" disabled={index === count - 1} onClick={() => onMove(index + 1)}>
              <ArrowUp className="size-4" aria-hidden />
            </Button>
            <Button type="button" variant="ghost" size="icon" aria-label={`Move ${name} down`} title="Move down" disabled={index === 0} onClick={() => onMove(index - 1)}>
              <ArrowDown className="size-4" aria-hidden />
            </Button>
            <Button type="button" variant="ghost" size="icon" aria-label={`Duplicate ${name}`} title="Duplicate" onClick={onDuplicate}>
              <Copy className="size-4" aria-hidden />
            </Button>
            <Button type="button" variant="ghost" size="icon" aria-label={`Reset ${name} to its defaults`} title="Reset to defaults" onClick={onReset}>
              <RotateCcw className="size-4" aria-hidden />
            </Button>
            <Button type="button" variant="ghost" size="icon" aria-label={`Delete ${name}`} title="Delete" onClick={onDelete}>
              <Trash2 className="size-4" aria-hidden />
            </Button>
          </div>
        </div>
        <p className="text-[0.8rem] text-muted-foreground">
          {spec ? `${spec.label}: ${spec.help}.` : "This version of Sonara doesn't know this kind of layer; it is kept as it is."}
        </p>
        {stageProblem && stageProblem.code !== "shader" && <p className="text-[0.8rem] text-destructive">{stageProblem.message}</p>}
        <Refused messages={problemsAt(refused, base)} />
      </div>

      <div className="grid gap-4">
        {LAYER_PARAMS.map((p) => (
          <ParamField key={p.key} spec={p} path={`${base}.${p.key}`} value={layer[p.key]} />
        ))}
        <div className="grid gap-1.5">
          <label htmlFor="viz-layer-blend" className="text-sm font-medium">
            Blending
          </label>
          <SelectField id="viz-layer-blend" value={layer.blend} onValueChange={(blend) => change((d) => updateLayer(d, layer.id, { blend }))} options={BLENDS.map((b) => ({ value: b.id, label: b.label }))} />
        </div>
      </div>

      {spec && <Links layer={layer} />}

      {codes.map((p) => (
        <CodeEditor
          key={p.key}
          label={p.label}
          language={p.language}
          value={typeof layer.params[p.key] === "string" ? String(layer.params[p.key]) : p.default}
          onCommit={(text) =>
            change((d) => {
              const next = setValue(d, `${base}.params.${p.key}`, text);
              if (p.language !== "glsl") return next;
              const starts = newlyDeclared(plan, planOf(text));
              return setValues(next, Object.entries(starts).map(([key, value]) => ({ path: `${base}.params.${key}`, value })));
            }, `${base}.params.${p.key}`)
          }
          lines={[...(p.language === "glsl" && plan ? plan.issues.map((i) => ({ line: i.line, message: i.message })) : []), ...(stageProblem?.code === "shader" ? (stageProblem.lines ?? []) : [])]}
          notes={p.language === "glsl" && plan ? plan.notes : []}
          message={stageProblem?.code === "shader" && !stageProblem.lines?.length ? stageProblem.message : null}
          waiting={codeWaits}
          onRun={runCode}
          reference={reference}
          problems={problemsAt(refused, `${base}.params.${p.key}`)}
        />
      ))}

      {spec && plan && <DeclaredFields plan={plan} layer={layer} spec={spec.params} />}
      {spec && <Params list={spec.params} values={layer.params} base={`${base}.params`} idPrefix={`viz-${layer.id}`} hidden={plan ? SLOT_KEYS : undefined} />}

      <Section title="Place" description="Also with the handles on the preview.">
        <div className="grid gap-4">
          {TRANSFORM_PARAMS.filter((p) => !p.advanced).map((p) => (
            <ParamField key={p.key} spec={p} path={`${base}.transform.${p.key}`} value={layer.transform[p.key]} />
          ))}
          <Folded title="More">
            {TRANSFORM_PARAMS.filter((p) => p.advanced).map((p) => (
              <ParamField key={p.key} spec={p} path={`${base}.transform.${p.key}`} value={layer.transform[p.key]} />
            ))}
          </Folded>
        </div>
      </Section>

      <MaskFields layer={layer} />
      <EffectList place={{ layer: layer.id }} title="Effects on this layer" description={`At most ${LIMITS.layer_effects}.`} />
    </div>
  );
}

export function SceneInspector() {
  const { doc, change, refused } = useEditor();
  const transition = doc.scene.transition;
  const camera = usesCamera(doc.scene) || doc.scene.camera !== undefined;
  return (
    <div className="grid gap-7" data-testid="viz-scene-inspector">
      <p className="text-[0.8rem] text-muted-foreground">Settings for the whole picture. Colors, background and speed are under Simple.</p>
      <EffectList place="scene" title="Effects over everything" description={`Applied to the whole picture, in this order; at most ${LIMITS.effects}.`} />
      {camera && (
        <Section title="Camera" description="For the 3D layers of this preset.">
          <div className="grid gap-4">
            {CAMERA_PARAMS.map((p) => (
              <ParamField key={p.key} spec={p} path={`camera.${p.key}`} value={doc.scene.camera?.[p.key]} />
            ))}
          </div>
        </Section>
      )}
      <Section title="Coming in" description="How the preset replaces the one before it.">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <label htmlFor="viz-transition" className="text-sm font-medium">
              Transition
            </label>
            <SelectField
              id="viz-transition"
              value={transition?.type ?? "usual"}
              onValueChange={(type) => change((d) => setTransition(d, type === "usual" ? null : { type, duration: d.scene.transition?.duration ?? 1.5 }))}
              options={[{ value: "usual", label: "The usual one" }, ...TRANSITIONS.map((t) => ({ value: t.spec.id, label: t.spec.label }))]}
            />
          </div>
          {transition && transition.type !== "cut" && (
            <NumberField spec={{ label: "How long", min: 0, max: 10, step: 0.1, unit: "s", type: "number" }} value={transition.duration} onChange={(duration) => change((d) => setTransition(d, { type: transition.type, duration }), "transition.duration")} />
          )}
        </div>
        <Refused messages={problemsAt(refused, "transition")} />
      </Section>
    </div>
  );
}
