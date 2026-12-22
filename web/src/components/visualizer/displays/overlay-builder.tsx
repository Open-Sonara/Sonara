"use client";

/**
 * Sonara Visualizer (Phase 44): the builder of an overlay (`/visualizer/displays/overlays/[id]`, §59.31): a live preview at
 * the overlay's own size on a checkered ground (the real overlay, drawn by the same code as its page, with what isn't saved
 * yet), the parts and where they go, what may be shown, the preset and frame rate, the address with OBS's four steps, a new
 * address and deleting it. What may leave the server changes only once it's saved: the preview never shows more than that.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowLeft, ArrowUp, KeyRound, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { cn } from "@/lib/utils";
import { displaysApi, displaysKeys, overlayAddress } from "@/lib/viz-app/displays/api";
import type { ElementKind, ElementStyle, Overlay, OverlayElement, OverlayOptions, OverlayShow } from "@/lib/viz-app/displays/types";
import { overlayStateWords } from "@/lib/viz-app/displays/words";
import { ELEMENT_WORDS, MAX_ELEMENTS, newElement, placed, SIZE_PRESETS } from "@/lib/viz-app/overlay/layout";
import { tokenFromHash } from "@/lib/viz-app/overlay/public-api";
import type { OverlayView } from "@/lib/viz-app/overlay/runtime";
import type { PresetRef } from "@/lib/viz-app/types";
import { usePresets } from "@/lib/viz-app/use-visualizer";
import { OverlaySurface } from "../overlay/overlay-surface";

const BACK = "/visualizer/displays";
const PLAYER = "player";
const AUTO = "auto";
const KINDS: ElementKind[] = ["visual", "track", "artwork", "progress", "spectrum", "lyrics"];
const SHOW_WORDS: Record<keyof OverlayShow, string> = { title: "Title", artist: "Artist", album: "Album", artwork: "Cover", progress: "Progress", lyrics: "Lyrics" };

export function OverlayBuilderPage({ id }: { id: string }) {
  const overlay = useQuery({ queryKey: displaysKeys.overlay(id), queryFn: () => displaysApi.overlay(id) });
  if (overlay.isPending)
    return (
      <LoadingRegion label="Loading the overlay">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (!overlay.data)
    return (
      <div className="grid gap-4">
        <BackLink />
        <ErrorState error={overlay.error} title={isApiError(overlay.error) && overlay.error.status === 404 ? "This overlay isn’t there any more" : "Couldn’t load the overlay"} onRetry={() => void overlay.refetch()} />
      </div>
    );
  return <Builder key={`${overlay.data.id}:${overlay.data.path ?? ""}`} overlay={overlay.data} />;
}

function BackLink() {
  return (
    <Link href={BACK} className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
      <ArrowLeft aria-hidden className="size-4" />
      Displays and overlays
    </Link>
  );
}

function Builder({ overlay }: { overlay: Overlay }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<OverlayOptions>(overlay.options);
  const [name, setName] = useState(overlay.name);
  const [selected, setSelected] = useState<string | null>(overlay.options.elements[0]?.id ?? null);
  const [confirm, setConfirm] = useState<"rotate" | "delete" | null>(null);
  const [view, setView] = useState<OverlayView | null>(null);
  const dirty = name !== overlay.name || JSON.stringify(draft) !== JSON.stringify(overlay.options);
  const showChanged = JSON.stringify(draft.show) !== JSON.stringify(overlay.options.show) || draft.hide_explicit !== overlay.options.hide_explicit || draft.player !== overlay.options.player;
  const state = overlayStateWords(overlay);
  const address = typeof window === "undefined" ? null : overlayAddress(overlay, window.location.origin);
  const token = overlay.path ? tokenFromHash(overlay.path.slice(overlay.path.indexOf("#"))) : null;

  const done = (saved: Overlay) => {
    queryClient.setQueryData(displaysKeys.overlay(saved.id), saved);
    void queryClient.invalidateQueries({ queryKey: displaysKeys.overlays });
  };
  const save = useMutation({
    mutationFn: () => displaysApi.saveOverlay(overlay.id, { name: name.trim() || overlay.name, options: draft }),
    onSuccess: (saved) => {
      done(saved);
      toast.success("Saved. Pages showing it load it again by themselves.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the overlay.")),
  });
  const rotate = useMutation({
    mutationFn: () => displaysApi.rotateOverlay(overlay.id),
    onSuccess: (saved) => {
      done(saved);
      toast.success("A new address. Put it in your streaming software: the old one doesn’t work any more.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make a new address.")),
  });
  const remove = useMutation({
    mutationFn: () => displaysApi.deleteOverlay(overlay.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: displaysKeys.overlays });
      toast.success(`${overlay.name} was deleted.`);
      router.push(BACK);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the overlay.")),
  });

  const change = (next: Partial<OverlayOptions>) => setDraft((d) => ({ ...d, ...next }));
  const changeElement = (id: string, next: (e: OverlayElement) => OverlayElement) => setDraft((d) => ({ ...d, elements: d.elements.map((e) => (e.id === id ? next(e) : e)) }));
  const element = draft.elements.find((e) => e.id === selected) ?? null;

  return (
    <div className="grid min-w-0 gap-6">
      <BackLink />
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="grid gap-1">
          <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold tracking-tight">
            {overlay.name}
            <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
          </h2>
          {state.detail && <p className="text-sm text-muted-foreground">It doesn’t work now: {state.detail}.</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={!dirty || save.isPending} onClick={() => { setDraft(overlay.options); setName(overlay.name); }}>
            Undo changes
          </Button>
          <Button disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>

      <Preview draft={draft} token={token} selected={selected} onSelect={setSelected} onView={setView} />
      <p className="-mt-3 text-sm text-muted-foreground" aria-live="polite">
        {!token
          ? "Without a working address there is nothing to preview."
          : view?.phase === "gone"
            ? "The preview can’t open this overlay: it’s switched off, or its address was taken back."
            : view?.phase === "ready" && !view.state
              ? draft.when_idle === "hide"
                ? "Nothing plays that may be shown, so the overlay is empty now, as it is in your stream."
                : "Nothing plays that may be shown: only the picture goes on."
              : "The preview is the real overlay with your changes. It counts as one of the overlay’s pages while this is open."}
        {showChanged && " What may be shown and whom it follows change once you save."}
        {view?.preset.note && ` ${view.preset.note}`}
      </p>

      <div className="grid min-w-0 gap-6 xl:grid-cols-2">
        <SettingsSection id="parts" title="Parts" description={`What the overlay shows and where, at most ${MAX_ELEMENTS}. Places and sizes are percent of the page; later parts lie on top.`}>
          <Parts draft={draft} selected={selected} onSelect={setSelected} onChange={(elements) => change({ elements })} />
          {element && <ElementFields key={element.id} element={element} onChange={(next) => changeElement(element.id, next)} />}
        </SettingsSection>

        <div className="grid min-w-0 content-start gap-6">
          <SettingsSection id="page" title="The page">
            <FormField label="Name">{(p) => <Input {...p} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />}</FormField>
            <PageFields draft={draft} onChange={change} />
          </SettingsSection>
          <SettingsSection id="shown" title="What may be shown" description="Only what’s switched on leaves the server for this overlay. Nothing at all while you play in a private session, a hidden artist or playlist, or something your account may not see.">
            <ShowFields draft={draft} onChange={change} />
          </SettingsSection>
        </div>
      </div>

      <SettingsSection id="address" title="Address and streaming software" description="Whoever has this address sees the overlay. Give it only to your streaming software, and make a new one if somebody else got it.">
        {address ? (
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 max-w-full truncate rounded-md bg-muted px-2 py-1 text-sm" data-testid="overlay-address">
              {address.replace(/#viz_.+$/, "#viz_…")}
            </code>
            <CopyButton value={address} label="Copy the address" />
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">Its address was taken back. Make a new one to use it again.</p>
        )}
        <ol className="grid list-decimal gap-1.5 pl-5 text-sm">
          <li>In OBS, add a source to your scene: “Browser”.</li>
          <li>Paste the address into “URL”; don’t tick “Local file”.</li>
          <li>
            Set “Width” to {draft.width} and “Height” to {draft.height}
            {draft.fps !== 30 ? `, and tick “Use custom frame rate” with ${draft.fps}` : ""}.
          </li>
          <li>Leave “Custom CSS” as it is and choose OK. The overlay is see-through by itself.</li>
        </ol>
        <div className="flex flex-wrap gap-2 border-t pt-4">
          <Button variant="outline" onClick={() => setConfirm("rotate")}>
            <KeyRound aria-hidden />
            New address
          </Button>
          <Button variant="destructive" onClick={() => setConfirm("delete")}>
            <Trash2 aria-hidden />
            Delete overlay
          </Button>
        </div>
      </SettingsSection>

      <ConfirmDialog
        open={confirm === "rotate"}
        onOpenChange={(open) => !open && setConfirm(null)}
        title="Make a new address?"
        description="The old address stops at once, also where it’s in use: put the new one in your streaming software."
        confirmLabel="New address"
        onConfirm={() => rotate.mutateAsync().then(() => setConfirm(null))}
      />
      <ConfirmDialog
        open={confirm === "delete"}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={`Delete ${overlay.name}?`}
        description="Its address stops at once and the overlay is gone for good."
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </div>
  );
}

// --- the preview ------------------------------------------------------------------------------------------------------------

function Preview({ draft, token, selected, onSelect, onView }: { draft: OverlayOptions; token: string | null; selected: string | null; onSelect(id: string): void; onView(view: OverlayView): void }) {
  const frame = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(0);
  useEffect(() => {
    const node = frame.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setScale(entry.contentRect.width / draft.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, [draft.width]);
  const preview = useMemo(() => draft, [draft]);
  return (
    <div
      ref={frame}
      className="relative w-full overflow-hidden rounded-xl border bg-[repeating-conic-gradient(var(--muted)_0%_25%,transparent_0%_50%)] bg-[length:24px_24px]"
      style={{ aspectRatio: `${draft.width} / ${draft.height}`, maxHeight: "70vh" }}
      data-testid="overlay-preview"
    >
      <div className="absolute top-0 left-0 origin-top-left" style={{ width: draft.width, height: draft.height, transform: `scale(${scale})` }} aria-hidden>
        {token && <OverlaySurface token={token} preview={preview} onView={onView} />}
      </div>
      {/* Where the parts are: a click chooses one (the fields are below, for the keyboard too). */}
      <div className="absolute inset-0">
        {draft.elements.map((e) => (
          <button
            key={e.id}
            type="button"
            onClick={() => onSelect(e.id)}
            aria-label={`Choose ${ELEMENT_WORDS[e.kind].label}`}
            aria-pressed={selected === e.id}
            tabIndex={-1}
            className={cn("absolute rounded-sm border border-dashed outline-none", selected === e.id ? "border-brand bg-brand/10" : "border-white/40 hover:border-white/80", !e.visible && "opacity-40")}
            style={{ left: `${e.x}%`, top: `${e.y}%`, width: `${e.width}%`, height: `${e.height}%` }}
          />
        ))}
      </div>
      <span className="absolute right-2 bottom-2 rounded bg-black/60 px-2 py-0.5 text-xs text-white">
        {draft.width} × {draft.height}
      </span>
    </div>
  );
}

// --- parts ------------------------------------------------------------------------------------------------------------------

function Parts({ draft, selected, onSelect, onChange }: { draft: OverlayOptions; selected: string | null; onSelect(id: string): void; onChange(elements: OverlayElement[]): void }) {
  const [adding, setAdding] = useState<ElementKind>("spectrum");
  const list = draft.elements;
  const move = (index: number, by: number) => {
    const next = [...list];
    const [item] = next.splice(index, 1);
    next.splice(index + by, 0, item);
    onChange(next);
  };
  return (
    <div className="grid gap-3">
      <ul className="grid gap-1.5" aria-label="Parts">
        {list.map((e, i) => (
          <li key={e.id} className={cn("flex items-center gap-2 rounded-lg border px-2 py-1.5", selected === e.id && "border-brand bg-brand/5")}>
            <Switch checked={e.visible} onCheckedChange={(v) => onChange(list.map((x) => (x.id === e.id ? { ...x, visible: v } : x)))} aria-label={`Show ${ELEMENT_WORDS[e.kind].label}`} />
            <button type="button" className="min-w-0 flex-1 truncate rounded-sm text-left text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" onClick={() => onSelect(e.id)} aria-pressed={selected === e.id}>
              {ELEMENT_WORDS[e.kind].label}
              {list.filter((x) => x.kind === e.kind).length > 1 ? ` (${e.id})` : ""}
            </button>
            <Button variant="ghost" size="icon-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move ${ELEMENT_WORDS[e.kind].label} down a layer`}>
              <ArrowDown aria-hidden />
            </Button>
            <Button variant="ghost" size="icon-sm" disabled={i === list.length - 1} onClick={() => move(i, 1)} aria-label={`Move ${ELEMENT_WORDS[e.kind].label} up a layer`}>
              <ArrowUp aria-hidden />
            </Button>
            <Button variant="ghost" size="icon-sm" onClick={() => onChange(list.filter((x) => x.id !== e.id))} aria-label={`Remove ${ELEMENT_WORDS[e.kind].label}`}>
              <Trash2 aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
      {list.length === 0 && <p className="text-sm text-muted-foreground">No parts: the overlay shows nothing.</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Select value={adding} onValueChange={(v) => setAdding(v as ElementKind)}>
          <SelectTrigger className="w-48" aria-label="Part to add">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {KINDS.map((k) => (
              <SelectItem key={k} value={k}>
                {ELEMENT_WORDS[k].label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          variant="outline"
          disabled={list.length >= MAX_ELEMENTS}
          onClick={() => {
            const made = newElement(adding, list);
            onChange([...list, made]);
            onSelect(made.id);
          }}
        >
          <Plus aria-hidden />
          Add
        </Button>
      </div>
    </div>
  );
}

function NumberField({ label, value, min, max, step = 0.5, suffix, onChange }: { label: string; value: number; min: number; max: number; step?: number; suffix?: string; onChange(value: number): void }) {
  const id = useId();
  return (
    <div className="grid gap-1">
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
        {suffix ? ` (${suffix})` : ""}
      </label>
      <Input
        id={id}
        type="number"
        inputMode="decimal"
        min={min}
        max={max}
        step={step}
        value={Number.isFinite(value) ? value : ""}
        onChange={(e) => {
          const v = Number.parseFloat(e.target.value);
          if (Number.isFinite(v)) onChange(v);
        }}
      />
    </div>
  );
}

function ElementFields({ element, onChange }: { element: OverlayElement; onChange(next: (e: OverlayElement) => OverlayElement): void }) {
  const style = element.style;
  const setStyle = (next: Partial<ElementStyle>) => onChange((e) => ({ ...e, style: { ...e.style, ...next } }));
  const text = element.kind === "track" || element.kind === "lyrics";
  return (
    <fieldset className="grid gap-4 rounded-xl border p-3">
      <legend className="px-1 text-sm font-medium">{ELEMENT_WORDS[element.kind].label}</legend>
      <p className="text-xs text-muted-foreground">{ELEMENT_WORDS[element.kind].help}</p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <NumberField label="From the left" suffix="%" value={element.x} min={0} max={99} onChange={(x) => onChange((e) => placed(e, { x }))} />
        <NumberField label="From the top" suffix="%" value={element.y} min={0} max={99} onChange={(y) => onChange((e) => placed(e, { y }))} />
        <NumberField label="Width" suffix="%" value={element.width} min={1} max={100} onChange={(width) => onChange((e) => placed(e, { width }))} />
        <NumberField label="Height" suffix="%" value={element.height} min={1} max={100} onChange={(height) => onChange((e) => placed(e, { height }))} />
      </div>
      <FormField label="Opacity" hint={`${Math.round(element.opacity * 100)} %`}>
        {(p) => (
          <Slider id={p.id} min={0} max={1} step={0.05} value={[element.opacity]} onValueChange={([v]) => onChange((e) => ({ ...e, opacity: v }))} thumbProps={{ "aria-label": "Opacity", "aria-valuetext": `${Math.round(element.opacity * 100)} %`, "aria-describedby": p["aria-describedby"] }} />
        )}
      </FormField>
      {element.kind !== "visual" && (
        <>
          {text && (
            <div className="grid grid-cols-2 gap-3">
              <FormField label="Align">
                {(p) => (
                  <Select value={style.align} onValueChange={(v) => setStyle({ align: v as ElementStyle["align"] })}>
                    <SelectTrigger {...p} className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="left">Left</SelectItem>
                      <SelectItem value="center">Center</SelectItem>
                      <SelectItem value="right">Right</SelectItem>
                    </SelectContent>
                  </Select>
                )}
              </FormField>
              <NumberField label="Text size" suffix="×" value={style.size} min={0.25} max={6} step={0.05} onChange={(size) => setStyle({ size: Math.min(6, Math.max(0.25, size)) })} />
            </div>
          )}
          <div className="grid grid-cols-2 gap-3">
            <ColorField label={element.kind === "progress" || element.kind === "spectrum" ? "Color" : "Text color"} value={style.color} empty="From the colors" onChange={(color) => setStyle({ color })} />
            <ColorField label="Ground" value={style.background} empty="None" onChange={(background) => setStyle({ background, background_opacity: background && style.background_opacity === 0 ? 0.6 : style.background_opacity })} />
          </div>
          {style.background && (
            <FormField label="Ground’s opacity" hint={`${Math.round(style.background_opacity * 100)} %`}>
              {(p) => (
                <Slider id={p.id} min={0} max={1} step={0.05} value={[style.background_opacity]} onValueChange={([v]) => setStyle({ background_opacity: v })} thumbProps={{ "aria-label": "Ground’s opacity", "aria-valuetext": `${Math.round(style.background_opacity * 100)} %`, "aria-describedby": p["aria-describedby"] }} />
              )}
            </FormField>
          )}
        </>
      )}
      <div className="grid grid-cols-2 gap-3">
        <NumberField label="Rounded corners" suffix="%" value={style.radius} min={0} max={50} step={1} onChange={(radius) => setStyle({ radius: Math.round(Math.min(50, Math.max(0, radius))) })} />
        {element.kind !== "visual" && element.kind !== "spectrum" && element.kind !== "progress" && (
          <FormField label="When the song changes">
            {(p) => (
              <Select value={style.animation} onValueChange={(v) => setStyle({ animation: v as ElementStyle["animation"] })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Nothing moves</SelectItem>
                  <SelectItem value="fade">Fades in</SelectItem>
                  <SelectItem value="slide">Slides in</SelectItem>
                </SelectContent>
              </Select>
            )}
          </FormField>
        )}
      </div>
      {element.kind === "lyrics" && (
        <FormField label="Lyrics" hint="Only lyrics with times follow the song; others aren’t shown.">
          {(p) => (
            <Select value={style.lyrics} onValueChange={(v) => setStyle({ lyrics: v as ElementStyle["lyrics"] })}>
              <SelectTrigger {...p} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="line">The line being sung</SelectItem>
                <SelectItem value="words">The line, word by word</SelectItem>
                <SelectItem value="scroll">The line with the ones around it</SelectItem>
              </SelectContent>
            </Select>
          )}
        </FormField>
      )}
    </fieldset>
  );
}

function ColorField({ label, value, empty, onChange }: { label: string; value: string | null; empty: string; onChange(value: string | null): void }) {
  const id = useId();
  return (
    <div className="grid gap-1">
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </label>
      <div className="flex items-center gap-2">
        <input id={id} type="color" value={value ?? "#ffffff"} onChange={(e) => onChange(e.target.value)} className="h-8 w-10 cursor-pointer rounded border bg-transparent" />
        {value ? (
          <Button variant="ghost" size="sm" onClick={() => onChange(null)}>
            {empty}
          </Button>
        ) : (
          <span className="text-xs text-muted-foreground">{empty}</span>
        )}
      </div>
    </div>
  );
}

// --- the page and what may be shown -----------------------------------------------------------------------------------------

function PageFields({ draft, onChange }: { draft: OverlayOptions; onChange(next: Partial<OverlayOptions>): void }) {
  const presets = usePresets({ flashing: "mild", limit: 100 });
  const list = presets.data?.pages.flatMap((p) => p.items) ?? [];
  const sized = SIZE_PRESETS.find((s) => s.width === draft.width && s.height === draft.height);
  return (
    <>
      <FormField label="Size" hint="The size you give the browser source in your streaming software.">
        {(p) => (
          <Select
            value={sized ? `${sized.width}x${sized.height}` : "own"}
            onValueChange={(v) => {
              const found = SIZE_PRESETS.find((s) => `${s.width}x${s.height}` === v);
              if (found) onChange({ width: found.width, height: found.height });
            }}
          >
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SIZE_PRESETS.map((s) => (
                <SelectItem key={s.label} value={`${s.width}x${s.height}`}>
                  {s.label}
                </SelectItem>
              ))}
              {!sized && <SelectItem value="own">{`${draft.width} × ${draft.height}`}</SelectItem>}
            </SelectContent>
          </Select>
        )}
      </FormField>
      <div className="grid grid-cols-2 gap-3">
        <NumberField label="Width" suffix="px" value={draft.width} min={160} max={3840} step={1} onChange={(v) => onChange({ width: Math.round(Math.min(3840, Math.max(160, v))) })} />
        <NumberField label="Height" suffix="px" value={draft.height} min={90} max={2160} step={1} onChange={(v) => onChange({ height: Math.round(Math.min(2160, Math.max(90, v))) })} />
      </div>
      <FormField label="Frames a second" hint={`${draft.fps}. More is smoother and costs your computer more while streaming.`}>
        {(p) => <Slider id={p.id} min={10} max={60} step={5} value={[draft.fps]} onValueChange={([v]) => onChange({ fps: v })} thumbProps={{ "aria-label": "Frames a second", "aria-valuetext": `${draft.fps}`, "aria-describedby": p["aria-describedby"] }} />}
      </FormField>
      <FormField label="Quality">
        {(p) => (
          <Select value={draft.quality} onValueChange={(v) => onChange({ quality: v as OverlayOptions["quality"] })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="low">Low: few effects</SelectItem>
              <SelectItem value="balanced">Balanced</SelectItem>
              <SelectItem value="high">High: full detail</SelectItem>
            </SelectContent>
          </Select>
        )}
      </FormField>
      <FormField label="Preset" hint="Presets that flash strongly aren’t offered: your viewers see it.">
        {(p) => (
          <Select value={draft.preset ?? PLAYER} onValueChange={(v) => onChange({ preset: v === PLAYER ? null : (v as PresetRef), controls: {} })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={PLAYER}>What the player shows</SelectItem>
              {list.map((preset) => (
                <SelectItem key={preset.ref} value={preset.ref}>
                  {preset.name}
                </SelectItem>
              ))}
              {draft.preset && !list.some((x) => x.ref === draft.preset) && <SelectItem value={draft.preset}>The chosen preset</SelectItem>}
            </SelectContent>
          </Select>
        )}
      </FormField>
      <FormField label="Colors">
        {(p) => (
          <Select value={draft.palette} onValueChange={(v) => onChange({ palette: v as OverlayOptions["palette"], colors: v === "custom" && draft.colors.length < 2 ? ["#59c9a5", "#1f7a6d"] : draft.colors })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="player">The player’s (the song’s cover, your palette)</SelectItem>
              <SelectItem value="preset">The preset’s own</SelectItem>
              <SelectItem value="custom">My own colors</SelectItem>
            </SelectContent>
          </Select>
        )}
      </FormField>
      {draft.palette === "custom" && (
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="My own colors">
          {draft.colors.map((c, i) => (
            <span key={i} className="flex items-center gap-1">
              <input type="color" aria-label={`Color ${i + 1}`} value={c} onChange={(e) => onChange({ colors: draft.colors.map((x, j) => (j === i ? e.target.value : x)) })} className="h-8 w-10 cursor-pointer rounded border bg-transparent" />
              {draft.colors.length > 2 && (
                <Button variant="ghost" size="icon-sm" aria-label={`Remove color ${i + 1}`} onClick={() => onChange({ colors: draft.colors.filter((_, j) => j !== i) })}>
                  <Trash2 aria-hidden />
                </Button>
              )}
            </span>
          ))}
          {draft.colors.length < 6 && (
            <Button variant="outline" size="sm" onClick={() => onChange({ colors: [...draft.colors, "#ffffff"] })}>
              <Plus aria-hidden />
              Color
            </Button>
          )}
        </div>
      )}
      <FormField label="Font">
        {(p) => (
          <Select value={draft.font} onValueChange={(v) => onChange({ font: v as OverlayOptions["font"] })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="system">The system’s</SelectItem>
              <SelectItem value="serif">With serifs</SelectItem>
              <SelectItem value="rounded">Rounded</SelectItem>
              <SelectItem value="mono">Monospaced</SelectItem>
            </SelectContent>
          </Select>
        )}
      </FormField>
      <SwitchRow
        className="py-0"
        title="See-through"
        description="Your stream shows through where nothing is drawn."
        control={(p) => <Switch {...p} checked={draft.transparent} onCheckedChange={(v) => onChange({ transparent: v })} />}
      />
      {!draft.transparent && (
        <div className="flex items-center gap-2">
          <label htmlFor="overlay-ground" className="text-sm">
            Background
          </label>
          <input id="overlay-ground" type="color" value={draft.background} onChange={(e) => onChange({ background: e.target.value })} className="h-8 w-10 cursor-pointer rounded border bg-transparent" />
        </div>
      )}
    </>
  );
}

function ShowFields({ draft, onChange }: { draft: OverlayOptions; onChange(next: Partial<OverlayOptions>): void }) {
  const players = useQuery({ queryKey: displaysKeys.sessions, queryFn: ({ signal }) => displaysApi.sessions(signal) });
  const known = players.data?.players ?? [];
  return (
    <>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        {(Object.keys(SHOW_WORDS) as (keyof OverlayShow)[]).map((key) => (
          <label key={key} className="flex items-center gap-2 text-sm">
            <Switch checked={draft.show[key]} onCheckedChange={(v) => onChange({ show: { ...draft.show, [key]: v } })} />
            {SHOW_WORDS[key]}
          </label>
        ))}
      </div>
      <SwitchRow
        className="py-0"
        title="Hold back explicit songs"
        description="While one plays, the overlay gets nothing about it."
        control={(p) => <Switch {...p} checked={draft.hide_explicit} onCheckedChange={(v) => onChange({ hide_explicit: v })} />}
      />
      <FormField label="When nothing may be shown">
        {(p) => (
          <Select value={draft.when_idle} onValueChange={(v) => onChange({ when_idle: v as OverlayOptions["when_idle"] })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="hide">Show nothing at all</SelectItem>
              <SelectItem value="visual">Go on with the picture only</SelectItem>
            </SelectContent>
          </Select>
        )}
      </FormField>
      <FormField label="Follows" hint="Whatever plays: the device Sonara Connect calls active, else the one heard last.">
        {(p) => (
          <Select value={draft.player ?? AUTO} onValueChange={(v) => onChange({ player: v === AUTO ? null : v })}>
            <SelectTrigger {...p} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={AUTO}>Whatever plays</SelectItem>
              {known.map((player) => (
                <SelectItem key={player.session} value={player.session}>
                  {player.name}
                </SelectItem>
              ))}
              {draft.player && !known.some((x) => x.session === draft.player) && <SelectItem value={draft.player}>The chosen player (not on now)</SelectItem>}
            </SelectContent>
          </Select>
        )}
      </FormField>
    </>
  );
}
