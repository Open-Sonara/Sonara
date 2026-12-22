"use client";

/**
 * Sonara Visualizer (Phase 44), U2: one preset up close. A larger live preview, its few controls ("Adjust": saved for this
 * person only, the preset stays as it is) and everything about it ("About": versions, license, where it comes from, what it
 * needs, how much it moves and flashes), with an update of an installed one and putting it back as it came.
 */
import { Pause, Play, RefreshCw, RotateCcw } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Slider } from "@/components/ui/slider";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { formatDate } from "@/lib/utils/format";
import { type Adjustable, type AdjustControl, adjustable, percent, valueOf } from "@/lib/viz-app/center/controls";
import { formatLabel } from "@/lib/viz-app/center/formats";
import { FLASHING_SENTENCES, MOTION_SENTENCES, needsWebgl, presetByline, presetMarks, shows, SHOWS, SHOWS_LABELS, WEIGHT_SENTENCES, weightOf } from "@/lib/viz-app/center/gallery";
import { usePresetDetail, useResetPreset, useStartPreset, useUpdatePreset } from "@/lib/viz-app/center/hooks";
import type { GalleryPreset, PresetDetail, PresetUpdate } from "@/lib/viz-app/center/types";
import type { VizPreset } from "@/lib/viz-app/types";
import { useMarkPreset } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";
import { type DialogPart, useGalleryContext } from "./gallery-context";
import { previewsByItself } from "./preset-card";
import { editHref } from "./preset-menu";
import { previewLabel, usePreview } from "./use-preview";

export function PresetDialog({ preset, part, onClose }: { preset: GalleryPreset | null; part: DialogPart; onClose: () => void }) {
  return (
    <Dialog open={preset !== null} onOpenChange={(open) => !open && onClose()}>
      {preset && (
        <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl" data-testid="viz-preset-dialog">
          <Body key={preset.ref} preset={preset} part={part} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Body({ preset, part }: { preset: GalleryPreset; part: DialogPart }) {
  const gallery = useGalleryContext();
  const detail = usePresetDetail(preset.ref);
  const reduced = useReducedMotion() || gallery.settings?.safety.motion === "reduced";
  const { container, state, active, start, stop, setControl } = usePreview({ ref: preset.ref, controls: preset.marks.controls }, gallery.settings?.safety);
  const startWith = useStartPreset();
  const isDefault = gallery.settings?.start_preset === preset.ref;
  const [tab, setTab] = useState<DialogPart>(part);
  const auto = previewsByItself(preset, reduced);
  // Opening it is asking to see it, unless it may flash strongly or brings code nobody has looked at here yet.
  useEffect(() => {
    if (auto) start(false);
  }, [auto, start]);
  const label = previewLabel(state);
  const category = gallery.categoryLabel(preset.category);
  return (
    <>
      <DialogHeader className="pr-8">
        <DialogTitle className="text-lg">{preset.name}</DialogTitle>
        <DialogDescription>{[presetByline(preset), category].join(" · ")}</DialogDescription>
      </DialogHeader>
      <div className="grid gap-2">
        <div className="relative overflow-hidden rounded-lg">
          <PresetPicture url={preset.preview_url} sizes="(min-width: 640px) 640px, 100vw" className={state?.phase === "running" ? "opacity-0" : undefined} />
          <div ref={container} className="absolute inset-0" aria-hidden data-testid="viz-dialog-preview" />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground" role="status">
            {label ?? (auto ? "" : preset.flashing === "strong" ? "It may flash strongly: the preview starts when you ask." : "The preview starts when you ask.")}
          </p>
          <Button variant="outline" size="sm" onClick={() => (active ? stop() : start(true))} data-testid="viz-dialog-preview-toggle">
            {active ? <Pause aria-hidden /> : <Play aria-hidden />}
            {active ? "Stop the preview" : "Preview"}
          </Button>
        </div>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as DialogPart)} className="gap-3">
        <TabsList aria-label={`About ${preset.name}`}>
          <TabsTrigger value="adjust">Adjust</TabsTrigger>
          <TabsTrigger value="details">About</TabsTrigger>
        </TabsList>
        <TabsContent value="adjust">
          <AdjustPart preset={preset} detail={detail.data ?? null} pending={detail.isPending} error={detail.error} onRetry={() => void detail.refetch()} onChange={setControl} />
        </TabsContent>
        <TabsContent value="details">
          {detail.isPending ? (
            <LoadingRegion label="Loading what it is">
              <ListSkeleton rows={3} />
            </LoadingRegion>
          ) : detail.data ? (
            <AboutPart preset={preset} detail={detail.data} />
          ) : (
            <ErrorState error={detail.error} title="Couldn’t load the preset" onRetry={() => void detail.refetch()} />
          )}
        </TabsContent>
      </Tabs>
      <DialogFooter>
        <Button variant="outline" onClick={() => startWith.mutate(isDefault ? null : preset.ref)} disabled={startWith.isPending} data-testid="viz-dialog-default">
          {isDefault ? "Stop using as default" : "Use as default"}
        </Button>
        {gallery.canStart && (
          <Button onClick={() => gallery.start(preset)} data-testid="viz-dialog-start">
            <Play aria-hidden />
            Start
          </Button>
        )}
      </DialogFooter>
    </>
  );
}

// --- Adjust ----------------------------------------------------------------------------------------------------------------

function AdjustPart({
  preset,
  detail,
  pending,
  error,
  onRetry,
  onChange,
}: {
  preset: GalleryPreset;
  detail: PresetDetail | null;
  pending: boolean;
  error: unknown;
  onRetry: () => void;
  onChange: (id: string, value: unknown) => void;
}) {
  const [found, setFound] = useState<Adjustable | null>(null);
  const [failed, setFailed] = useState(false);
  const document = detail?.document;
  useEffect(() => {
    if (!document) return;
    let live = true;
    adjustable(document).then(
      (answer) => live && setFound(answer),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [document]);
  if (pending || (document && !found && !failed)) {
    return (
      <LoadingRegion label="Loading its controls">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (!detail) return <ErrorState error={error} title="Couldn’t load its controls" onRetry={onRetry} />;
  if (failed || !found) return <p className="text-sm text-muted-foreground">Its controls couldn’t be read here. Reload the page to try again.</p>;
  const edit = preset.mine ? editHref(preset.ref) : null;
  if (!found.controls.length) {
    return (
      <p className="text-sm text-muted-foreground">
        {found.elsewhere ? "What it has to change is in the editor." : "It has nothing to adjust."}{" "}
        {edit && (
          <Link href={edit} className="font-medium text-foreground underline-offset-4 hover:underline">
            Edit it
          </Link>
        )}
      </p>
    );
  }
  return <Controls preset={preset} found={found} onChange={onChange} edit={edit} />;
}

function Controls({ preset, found, onChange, edit }: { preset: GalleryPreset; found: Adjustable; onChange: (id: string, value: unknown) => void; edit: string | null }) {
  const mark = useMarkPreset();
  const saved = preset.marks.controls;
  const [values, setValues] = useState<Record<string, number | boolean | string>>(() => Object.fromEntries(found.controls.map((c) => [c.id, valueOf(c, saved[c.id])])));
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  useEffect(() => {
    const pending = timers.current;
    return () => pending.forEach(clearTimeout);
  }, []);
  const asMarked = preset as unknown as VizPreset;

  const save = (control: AdjustControl, value: number | boolean | string) => mark.mutate({ preset: asMarked, changes: { controls: { [control.id]: value } } });
  const change = (control: AdjustControl, value: number | boolean | string, when: "now" | "later" | "never" = "now") => {
    setValues((all) => ({ ...all, [control.id]: value }));
    onChange(control.id, value);
    const waiting = timers.current.get(control.id);
    if (waiting) clearTimeout(waiting);
    if (when === "now") save(control, value);
    if (when === "later") timers.current.set(control.id, setTimeout(() => save(control, value), 600));
  };
  const restore = () => {
    timers.current.forEach(clearTimeout);
    setValues(Object.fromEntries(found.controls.map((c) => [c.id, c.default])));
    for (const c of found.controls) onChange(c.id, c.default);
    mark.mutate({ preset: asMarked, changes: { controls: null } });
  };
  const changed = Object.keys(saved).length > 0;
  return (
    <div className="grid gap-4" data-testid="viz-adjust">
      <p className="text-xs text-muted-foreground">Saved for you as you go; the preset itself stays as it is.</p>
      <ul className="grid gap-4">
        {found.controls.map((control) => (
          <li key={control.id}>
            <ControlRow control={control} value={values[control.id]} change={change} />
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={restore} disabled={!changed} data-testid="viz-adjust-restore">
          <RotateCcw aria-hidden />
          Restore its own settings
        </Button>
        {found.elsewhere > 0 && edit && (
          <Button variant="ghost" size="sm" asChild>
            <Link href={edit}>{found.elsewhere === 1 ? "One more in the editor" : `${found.elsewhere} more in the editor`}</Link>
          </Button>
        )}
      </div>
    </div>
  );
}

function ControlRow({ control, value, change }: { control: AdjustControl; value: number | boolean | string; change: (c: AdjustControl, v: number | boolean | string, when?: "now" | "later" | "never") => void }) {
  const id = `viz-control-${control.id}`;
  const help = control.help ? <p className="text-xs text-muted-foreground" id={`${id}-help`}>{control.help}</p> : null;
  const describedBy = control.help ? `${id}-help` : undefined;
  switch (control.type) {
    case "number":
      return (
        <div className="grid gap-2">
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-sm font-medium" id={`${id}-label`}>
              {control.label}
            </span>
            <span className="text-xs text-muted-foreground tabular-nums">{percent(value as number)}</span>
          </div>
          <Slider
            min={0}
            max={1}
            step={0.01}
            value={[value as number]}
            onValueChange={([v]) => change(control, v, "never")}
            onValueCommit={([v]) => change(control, v, "now")}
            thumbProps={{ "aria-labelledby": `${id}-label`, "aria-describedby": describedBy, "aria-valuetext": percent(value as number) }}
          />
          {help}
        </div>
      );
    case "boolean":
      return (
        <div className="flex items-start justify-between gap-4">
          <div className="grid gap-0.5">
            <label htmlFor={id} className="text-sm font-medium">
              {control.label}
            </label>
            {help}
          </div>
          <Switch id={id} checked={value as boolean} onCheckedChange={(v) => change(control, v)} aria-describedby={describedBy} />
        </div>
      );
    case "choice":
      return (
        <div className="grid gap-1.5">
          <label htmlFor={id} className="text-sm font-medium">
            {control.label}
          </label>
          <SelectField id={id} aria-invalid={undefined} aria-describedby={describedBy} value={value as string} onValueChange={(v) => change(control, v)} options={control.choices} />
          {help}
        </div>
      );
    case "color":
      return (
        <div className="flex items-center justify-between gap-4">
          <div className="grid gap-0.5">
            <label htmlFor={id} className="text-sm font-medium">
              {control.label}
            </label>
            {help}
          </div>
          <input
            id={id}
            type="color"
            value={value as string}
            onChange={(e) => change(control, e.target.value.toLowerCase(), "later")}
            aria-describedby={describedBy}
            className="h-8 w-12 cursor-pointer rounded-md border bg-background p-0.5"
          />
        </div>
      );
  }
}

// --- About -----------------------------------------------------------------------------------------------------------------

function Fact({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-0.5 sm:grid-cols-[9rem_1fr] sm:gap-3">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

/** A homepage the preset names, only as a link people choose to follow, and only on https. */
function safeHomepage(value: unknown): string | null {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

function AboutPart({ preset, detail }: { preset: GalleryPreset; detail: PresetDetail }) {
  const gallery = useGalleryContext();
  const meta = detail.document.meta;
  const note = detail.document.accessibility?.note;
  const homepage = safeHomepage(meta.homepage);
  const weight = weightOf(preset);
  const showing = SHOWS.filter((what) => shows(preset, what)).map((what) => SHOWS_LABELS[what].toLowerCase());
  const needs = [
    needsWebgl(preset) ? "WebGL 2 (newer browsers and graphics)" : "Works without WebGL too",
    preset.requirements.code ? "Shader code of its own" : null,
    preset.requirements.images ? (preset.requirements.images === 1 ? "One picture" : `${preset.requirements.images} pictures`) : null,
  ].filter(Boolean);
  return (
    <div className="grid gap-4 text-sm">
      {preset.description && <p className="text-pretty">{preset.description}</p>}
      <ul className="flex flex-wrap gap-1" aria-label="About it">
        {presetMarks(preset).map((m) => (
          <li key={m.key}>
            <ToneBadge tone={m.tone} className="font-normal">
              {m.label}
            </ToneBadge>
          </li>
        ))}
      </ul>
      <dl className="grid gap-2.5">
        <Fact term="How it moves">{MOTION_SENTENCES[preset.motion]}</Fact>
        <Fact term="Flashing">{FLASHING_SENTENCES[preset.flashing]}</Fact>
        {note && <Fact term="Its maker says">{note}</Fact>}
        <Fact term="What it takes">{WEIGHT_SENTENCES[weight]}</Fact>
        <Fact term="Needs">{needs.join(" · ")}</Fact>
        {showing.length > 0 && <Fact term="Shows">{showing.join(", ")}</Fact>}
        <Fact term="Kind">{gallery.categoryLabel(preset.category)}</Fact>
        <Fact term="By">{meta.author || preset.author || "Not given"}</Fact>
        {meta.based_on && (
          <Fact term="Based on">
            {meta.based_on.name}
            {meta.based_on.author ? ` by ${meta.based_on.author}` : ""}
          </Fact>
        )}
        <Fact term="License">{meta.license || "Not given: ask its maker before you pass it on."}</Fact>
        <Fact term="Version">
          {meta.version || "Not given"}
          {preset.package?.version && preset.package.version !== meta.version ? ` (installed as ${preset.package.version})` : ""}
        </Fact>
        {preset.source_format && <Fact term="Made from">A {formatLabel(preset.source_format)} file</Fact>}
        {homepage && (
          <Fact term="Its page">
            <a href={homepage} target="_blank" rel="noopener noreferrer nofollow" className="underline underline-offset-4">
              {new URL(homepage).host}
            </a>
          </Fact>
        )}
        {preset.created_at && <Fact term="Added">{formatDate(preset.created_at)}</Fact>}
        {preset.updated_at && preset.updated_at !== preset.created_at && <Fact term="Changed">{formatDate(preset.updated_at)}</Fact>}
        {preset.marks.uses > 0 && <Fact term="You used it">{preset.marks.uses === 1 ? "Once" : `${preset.marks.uses} times`}</Fact>}
      </dl>
      {preset.mine && preset.package && <Installed preset={preset} detail={detail} />}
    </div>
  );
}

/** An installed preset: an update from the registry, and what the person changed since it came. */
function Installed({ preset, detail }: { preset: GalleryPreset; detail: PresetDetail }) {
  const update = useUpdatePreset();
  const reset = useResetPreset();
  const [look, setLook] = useState<PresetUpdate | null>(null);
  const [confirm, setConfirm] = useState(false);
  const pkg = preset.package!;
  const changes = detail.changes ?? [];
  return (
    <section aria-labelledby="viz-installed" className="grid gap-3 rounded-lg border p-3">
      <h3 id="viz-installed" className="text-sm font-medium">
        Installed{pkg.version ? `, version ${pkg.version}` : ""}
      </h3>
      {pkg.part_of_collection ? (
        <p className="text-muted-foreground">It came with a collection and is updated together with it.</p>
      ) : pkg.update ? (
        look ? (
          <div className="grid gap-2" data-testid="viz-update-look">
            <p>Version {look.version} changes:</p>
            {look.changes.length ? (
              <ul className="list-disc pl-5 text-muted-foreground">
                {look.changes.slice(0, 12).map((c) => (
                  <li key={`${c.code}:${c.path}`}>{c.label}</li>
                ))}
                {look.changes.length > 12 && <li>and {look.changes.length - 12} more</li>}
              </ul>
            ) : (
              <p className="text-muted-foreground">Nothing you would see.</p>
            )}
            {look.lost.length > 0 && (
              <p className="text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">
                What you changed there goes: {look.lost.map((c) => c.label).join(", ")}.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => update.mutate({ preset, dryRun: false }, { onSuccess: () => setLook(null) })} disabled={update.isPending} data-testid="viz-update-now">
                Update to {look.version}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setLook(null)}>
                Not now
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p>Version {pkg.update} is out.</p>
            <Button size="sm" variant="outline" onClick={() => update.mutate({ preset, dryRun: true }, { onSuccess: setLook })} disabled={update.isPending} data-testid="viz-update-check">
              <RefreshCw aria-hidden />
              See what changes
            </Button>
          </div>
        )
      ) : (
        <p className="text-muted-foreground">It’s the newest version Sonara knows of.</p>
      )}
      {changes.length > 0 && (
        <div className="grid gap-2">
          <p>You changed: {changes.slice(0, 8).map((c) => c.label).join(", ")}{changes.length > 8 ? ` and ${changes.length - 8} more` : ""}.</p>
          <Button size="sm" variant="outline" className="justify-self-start" onClick={() => setConfirm(true)} disabled={reset.isPending}>
            <RotateCcw aria-hidden />
            Put it back as it came
          </Button>
          <ConfirmDialog
            open={confirm}
            onOpenChange={setConfirm}
            title="Put it back as it came?"
            description="Your changes to it go. Your favorite and your own settings in Adjust stay."
            confirmLabel="Put it back"
            onConfirm={() => reset.mutate({ preset })}
          />
        </div>
      )}
    </section>
  );
}
