"use client";

/**
 * Sonara Visualizer (Phase 44), U2: `/visualizer/collections/[id]`. One collection: its presets in their order (drag, Alt+↑/↓
 * or the row's menu), weights, how it plays (order, when it switches, the transition) with what each choice means, where it
 * plays by itself (the rotation, kinds of devices, one's own devices, themes), and what is gone or not shared. Changes are
 * kept on "Save". Somebody else's shared collection is shown as it is, to copy or play.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowDownToLine, ArrowLeft, ArrowUp, ArrowUpToLine, Copy, Download, MoreHorizontal, Play, Plus, RefreshCw, RotateCcw, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useId, useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Slider } from "@/components/ui/slider";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useThemes } from "@/components/layout/theme-bridge";
import { devicesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { DEMO_REASON } from "@/lib/auth/demo";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { cn } from "@/lib/utils";
import { centerApi, collectionExportHref } from "@/lib/viz-app/center/api";
import {
  BEATS,
  clamp,
  cleanConfig,
  collectionSummary,
  DEVICE_TYPE_WORDS,
  MAX_ITEMS,
  MAX_TRANSITION_S,
  moved,
  ORDER_WORDS,
  ORDERS,
  SECONDS,
  sameConfig,
  SWITCH_WORDS,
  SWITCHES,
  WEIGHT,
  withPresets,
} from "@/lib/viz-app/center/collections";
import { presetMarks } from "@/lib/viz-app/center/gallery";
import { useCanStartCollections, useGallery } from "@/lib/viz-app/center/hooks";
import { startCollection } from "@/lib/viz-app/center/start";
import { type CollectionConfig, type CollectionOrder, type CollectionSwitchOn, DEVICE_TYPES, type DeviceType, type PresetBrief, type VizCollectionDetail } from "@/lib/viz-app/center/types";
import { useCollection, useCopyCollection, useDeleteCollection, useResetCollection, useSaveCollection, useUpdateCollection } from "@/lib/viz-app/center/use-collections";
import { vizKeys } from "@/lib/viz-app/keys";
import { presetHref } from "@/lib/viz-app/nav";
import { useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";
import { PresetPicker } from "./preset-picker";
import { ReorderList } from "./reorder-list";

const BACK = "/visualizer/collections";

interface Draft {
  name: string;
  description: string;
  rotation: boolean;
  config: CollectionConfig;
}

const draftOf = (c: VizCollectionDetail): Draft => ({ name: c.name, description: c.description, rotation: c.rotation, config: c.config });

/** The transitions this build has (from the engine's list, loaded only here). */
function useTransitions() {
  return useQuery({
    queryKey: ["visualizer", "transitions"],
    queryFn: async () => (await import("@/lib/visualizer/transitions/index")).TRANSITIONS.map((t) => ({ id: t.spec.id, label: t.spec.label })),
    staleTime: Infinity,
  });
}

export function CollectionEditorPage() {
  const params = useParams<{ id: string }>();
  const id = typeof params.id === "string" && /^[0-9a-f-]{36}$/.test(params.id) ? params.id : null;
  const collection = useCollection(id);
  if (!id || (isApiError(collection.error) && collection.error.status === 404)) {
    return (
      <section className="grid gap-3">
        <h2 className="text-xl font-semibold tracking-tight">Collection not found</h2>
        <p className="text-sm text-muted-foreground">It isn’t there any more, or nobody shares it with you.</p>
        <Button variant="outline" asChild className="justify-self-start">
          <Link href={BACK}>All collections</Link>
        </Button>
      </section>
    );
  }
  if (collection.isPending)
    return (
      <LoadingRegion label="Loading the collection">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (!collection.data) return <ErrorState error={collection.error} title="Couldn’t load the collection" onRetry={() => void collection.refetch()} />;
  return <Editor key={collection.data.id} collection={collection.data} />;
}

function Editor({ collection }: { collection: VizCollectionDetail }) {
  const id = useId();
  const router = useRouter();
  const queryClient = useQueryClient();
  const capabilities = useVizCapabilities().data;
  const rotationId = useVizSettings().data?.settings.rotation_collection ?? null;
  const editable = collection.mine && (capabilities?.can_edit ?? false);
  const save = useSaveCollection();
  const copy = useCopyCollection();
  const remove = useDeleteCollection();
  const canPlay = useCanStartCollections();
  const shareDemo = useDemoRestriction("public_sharing");
  const gallery = useGallery();
  const [draft, setDraft] = useState<Draft>(() => draftOf(collection));
  const [base, setBase] = useState(collection.version);
  const [picking, setPicking] = useState(false);
  const categoryLabel = (c: string) => capabilities?.categories.find((x) => x.id === c)?.label ?? c;

  // Saved somewhere else and nothing changed here: show theirs.
  const dirty = draft.name !== collection.name || draft.description !== collection.description || draft.rotation !== collection.rotation || !sameConfig(draft.config, collection.config);
  if (collection.version !== base && !dirty) {
    setDraft(draftOf(collection));
    setBase(collection.version);
  }

  const set = (changes: Partial<CollectionConfig>) => setDraft((d) => ({ ...d, config: { ...d.config, ...changes } }));
  const items = draft.config.items;
  // The server names what was saved in it; what was just added comes from the gallery.
  const listed = new Map((gallery.data?.items ?? []).map((p) => [p.ref, p] as const));
  const known = (ref: string): PresetBrief | undefined => collection.presets[ref] ?? listed.get(ref);
  const missing = new Set(collection.missing);
  const nameOf = (ref: string) => known(ref)?.name ?? (missing.has(ref) ? "A preset that’s gone" : "A preset");

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!draft.name.trim()) return toast.error("It needs a name.");
    save.mutate(
      { id: collection.id, changes: { version: collection.version, name: draft.name.trim(), description: draft.description, rotation: draft.rotation, config: cleanConfig(draft.config) } },
      {
        onSuccess: (saved) => {
          setDraft(draftOf(saved));
          setBase(saved.version);
          toast.success("Saved.");
        },
      },
    );
  };
  const shareHidden = async () => {
    const all = gallery.data?.items ?? [];
    try {
      for (const ref of collection.hidden_from_others) {
        const preset = all.find((p) => p.ref === ref);
        if (preset?.mine) await centerApi.share(preset, "server");
      }
      await Promise.all([queryClient.invalidateQueries({ queryKey: vizKeys.collections }), queryClient.invalidateQueries({ queryKey: vizKeys.presets })]);
      toast.success("Everyone here sees all of it now.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t share them."));
    }
  };

  return (
    <form onSubmit={submit} className="grid min-w-0 gap-6" aria-labelledby={`${id}-title`}>
      <div className="grid gap-3">
        <Link href={BACK} className="inline-flex items-center gap-1 justify-self-start rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
          <ArrowLeft aria-hidden className="size-4" />
          Collections
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="grid min-w-0 gap-1">
            <h2 id={`${id}-title`} className="truncate text-xl font-semibold tracking-tight">
              {collection.name}
            </h2>
            <p className="text-sm text-muted-foreground">
              {collectionSummary(collection)}
              {!collection.mine && collection.shared_by ? ` · shared by ${collection.shared_by}` : ""}
              {collection.mine && collection.visibility === "server" ? " · shared here" : ""}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {canPlay && (
              <Button type="button" onClick={() => void startCollection(collection.id)} data-testid="viz-collection-play">
                <Play aria-hidden />
                Play now
              </Button>
            )}
            <DropdownMenu modal={false}>
              <DropdownMenuTrigger asChild>
                <Button type="button" variant="outline" size="icon" aria-label={`More for ${collection.name}`}>
                  <MoreHorizontal aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                {editable && (
                  <DropdownMenuItem
                    disabled={collection.visibility === "private" && Boolean(shareDemo)}
                    title={collection.visibility === "private" && shareDemo ? DEMO_REASON : undefined}
                    onSelect={() => save.mutate({ id: collection.id, changes: { version: collection.version, visibility: collection.visibility === "server" ? "private" : "server" } })}
                  >
                    {collection.visibility === "server" ? "Stop sharing" : "Share on this server"}
                  </DropdownMenuItem>
                )}
                {capabilities?.can_edit && (
                  <DropdownMenuItem onSelect={() => copy.mutate(collection, { onSuccess: (saved) => router.push(`/visualizer/collections/${saved.id}`) })}>
                    <Copy aria-hidden />
                    Duplicate
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem asChild>
                  <a href={collectionExportHref(collection.id)} download>
                    <Download aria-hidden />
                    Export as a file
                  </a>
                </DropdownMenuItem>
                {editable && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem variant="destructive" onSelect={() => remove.mutate(collection, { onSuccess: () => router.push(BACK) })}>
                      <Trash2 aria-hidden />
                      Delete
                    </DropdownMenuItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </div>

      {collection.missing.length > 0 && (
        <Notice>
          <span>{collection.missing.length === 1 ? "1 preset in it is gone or no longer shared with you." : `${collection.missing.length} presets in it are gone or no longer shared with you.`}</span>
          {editable && (
            <Button type="button" size="sm" variant="outline" onClick={() => set({ items: items.filter((i) => !missing.has(i.ref)) })}>
              Take them out
            </Button>
          )}
        </Notice>
      )}
      {editable && collection.visibility === "server" && collection.hidden_from_others.length > 0 && (
        <Notice>
          <span>{collection.hidden_from_others.length === 1 ? "Others here don’t see 1 of these: it’s private." : `Others here don’t see ${collection.hidden_from_others.length} of these: they’re private.`}</span>
          <Button type="button" size="sm" variant="outline" onClick={() => void shareHidden()} disabled={Boolean(shareDemo)} title={shareDemo ? DEMO_REASON : undefined}>
            Share {collection.hidden_from_others.length === 1 ? "it" : "them"}
          </Button>
        </Notice>
      )}
      {editable && collection.package && <InstalledNotice collection={collection} />}

      {editable && (
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <label htmlFor={`${id}-name`} className="text-sm font-medium">
              Name
            </label>
            <Input id={`${id}-name`} value={draft.name} onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value.slice(0, 100) }))} required />
          </div>
          <div className="grid gap-1.5">
            <label htmlFor={`${id}-description`} className="text-sm font-medium">
              Description <span className="font-normal text-muted-foreground">(optional)</span>
            </label>
            <Textarea id={`${id}-description`} rows={1} value={draft.description} onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value.slice(0, 500) }))} className="min-h-9" />
          </div>
        </div>
      )}
      {!editable && collection.description && <p className="text-sm text-pretty">{collection.description}</p>}

      <Part title="Presets" description={draft.config.order === "weighted" ? "Weight: how often each comes up compared with the others." : undefined}>
        {items.length === 0 ? (
          <p className="text-sm text-muted-foreground">No presets in it yet.</p>
        ) : (
          <ReorderList
            items={items}
            keyOf={(i) => i.ref}
            nameOf={(i) => nameOf(i.ref)}
            label="Presets in it"
            disabled={!editable}
            onMove={(from, to) => set({ items: moved(items, from, to) })}
            className="gap-1"
            rowClassName="px-1 py-1 hover:bg-muted/50"
            testId="viz-collection-items"
          >
            {(item, moves) => {
              const preset = known(item.ref);
              return (
                <>
                  <PresetPicture url={preset?.preview_url ?? null} className="w-20 rounded-md" />
                  <div className="grid min-w-0 flex-1">
                    {preset ? (
                      <Link href={presetHref(item.ref)} className="truncate rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                        {preset.name}
                      </Link>
                    ) : (
                      <span className="truncate text-sm text-muted-foreground">{nameOf(item.ref)}</span>
                    )}
                    {preset && <span className="truncate text-xs text-muted-foreground">{[categoryLabel(preset.category), ...presetMarks({ ...preset, requirements: {} }).map((m) => m.label)].join(" · ")}</span>}
                  </div>
                  {draft.config.order === "weighted" && (
                    <Weight
                      value={item.weight}
                      name={nameOf(item.ref)}
                      disabled={!editable}
                      onChange={(weight) => set({ items: items.map((i) => (i.ref === item.ref ? { ...i, weight } : i)) })}
                    />
                  )}
                  {editable && (
                    <DropdownMenu modal={false}>
                      <DropdownMenuTrigger asChild>
                        <Button type="button" variant="ghost" size="icon-sm" aria-label={`More for ${nameOf(item.ref)}`}>
                          <MoreHorizontal aria-hidden />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem disabled={moves.first} onSelect={() => moves.move("up")}>
                          <ArrowUp aria-hidden /> Move up
                        </DropdownMenuItem>
                        <DropdownMenuItem disabled={moves.last} onSelect={() => moves.move("down")}>
                          <ArrowDown aria-hidden /> Move down
                        </DropdownMenuItem>
                        <DropdownMenuItem disabled={moves.first} onSelect={() => moves.move("top")}>
                          <ArrowUpToLine aria-hidden /> Move to the top
                        </DropdownMenuItem>
                        <DropdownMenuItem disabled={moves.last} onSelect={() => moves.move("bottom")}>
                          <ArrowDownToLine aria-hidden /> Move to the end
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem onSelect={() => set({ items: items.filter((i) => i.ref !== item.ref) })}>
                          <X aria-hidden /> Take it out
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  )}
                </>
              );
            }}
          </ReorderList>
        )}
        {editable && (
          <Button type="button" variant="outline" className="justify-self-start" onClick={() => setPicking(true)} disabled={items.length >= MAX_ITEMS} data-testid="viz-collection-add">
            <Plus aria-hidden />
            Add presets
          </Button>
        )}
      </Part>

      <HowItPlays draft={draft.config} set={set} editable={editable} />

      <WherePlays draft={draft} setDraft={setDraft} editable={editable} otherRotation={rotationId !== null && rotationId !== collection.id} />

      {editable && (
        <div className="sticky bottom-0 z-10 -mx-1 flex flex-wrap items-center gap-2 border-t bg-background/95 px-1 py-3 backdrop-blur">
          <Button type="submit" disabled={!dirty || save.isPending} data-testid="viz-collection-save">
            {save.isPending ? "Saving…" : "Save"}
          </Button>
          <Button type="button" variant="ghost" onClick={() => setDraft(draftOf(collection))} disabled={!dirty || save.isPending}>
            Undo changes
          </Button>
          <span className="text-sm text-muted-foreground" role="status">
            {dirty ? "Not saved yet." : ""}
          </span>
        </div>
      )}
      <PresetPicker
        open={picking}
        onOpenChange={setPicking}
        title="Add presets"
        description={`Up to ${MAX_ITEMS} in a collection.`}
        multiple
        exclude={new Set(items.map((i) => i.ref))}
        onPick={(refs) => set({ items: withPresets(items, refs) })}
      />
    </form>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/40 px-3 py-2 text-sm">{children}</div>;
}

function Part({ title, description, children }: { title: string; description?: string; children: React.ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="grid gap-3">
      <div className="grid gap-0.5">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function Weight({ value, name, disabled, onChange }: { value: number; name: string; disabled: boolean; onChange: (weight: number) => void }) {
  return (
    <div className="flex shrink-0 items-center gap-1">
      <Button type="button" variant="ghost" size="icon-xs" onClick={() => onChange(clamp(value - 1, WEIGHT.min, WEIGHT.max))} disabled={disabled || value <= WEIGHT.min} aria-label={`Less weight for ${name}, now ${value}`}>
        −
      </Button>
      <span className="w-6 text-center text-sm tabular-nums" aria-hidden>
        {value}
      </span>
      <Button type="button" variant="ghost" size="icon-xs" onClick={() => onChange(clamp(value + 1, WEIGHT.min, WEIGHT.max))} disabled={disabled || value >= WEIGHT.max} aria-label={`More weight for ${name}, now ${value}`}>
        +
      </Button>
    </div>
  );
}

function HowItPlays({ draft, set, editable }: { draft: CollectionConfig; set: (c: Partial<CollectionConfig>) => void; editable: boolean }) {
  const id = useId();
  const transitions = useTransitions();
  const sw = draft.switch;
  const OWN = "own";
  return (
    <Part title="How it plays">
      <div className="grid gap-6 md:grid-cols-2">
        <fieldset className="grid content-start gap-2" disabled={!editable}>
          <legend className="mb-1 text-sm font-medium">Order</legend>
          <RadioGroup value={draft.order} onValueChange={(v) => set({ order: v as CollectionOrder })} className="grid gap-3">
            {ORDERS.map((o) => (
              <div key={o} className="flex items-start gap-3">
                <RadioGroupItem value={o} id={`${id}-order-${o}`} aria-describedby={`${id}-order-${o}-d`} className="mt-0.5" />
                <div className="grid gap-0.5">
                  <label htmlFor={`${id}-order-${o}`} className="text-sm">
                    {ORDER_WORDS[o].label}
                  </label>
                  <p id={`${id}-order-${o}-d`} className="text-xs text-muted-foreground">
                    {ORDER_WORDS[o].help}
                  </p>
                </div>
              </div>
            ))}
          </RadioGroup>
        </fieldset>
        <fieldset className="grid content-start gap-2" disabled={!editable}>
          <legend className="mb-1 text-sm font-medium">The next one comes</legend>
          <RadioGroup value={sw.on} onValueChange={(v) => set({ switch: { ...sw, on: v as CollectionSwitchOn } })} className="grid gap-3">
            {SWITCHES.map((s) => (
              <div key={s} className="flex items-start gap-3">
                <RadioGroupItem value={s} id={`${id}-switch-${s}`} aria-describedby={`${id}-switch-${s}-d`} className="mt-0.5" />
                <div className="grid gap-0.5">
                  <label htmlFor={`${id}-switch-${s}`} className="text-sm">
                    {SWITCH_WORDS[s].label}
                  </label>
                  <p id={`${id}-switch-${s}-d`} className="text-xs text-muted-foreground">
                    {SWITCH_WORDS[s].help}
                  </p>
                </div>
              </div>
            ))}
          </RadioGroup>
          {(sw.on === "time" || sw.on === "quiet") && (
            <div className="flex items-center gap-2 pl-7">
              <label htmlFor={`${id}-seconds`} className="text-sm">
                {sw.on === "quiet" ? "Not before" : "After"}
              </label>
              <Input
                id={`${id}-seconds`}
                type="number"
                min={SECONDS.min / 60}
                max={SECONDS.max / 60}
                step={0.5}
                value={Math.round((sw.seconds / 60) * 10) / 10}
                onChange={(e) => set({ switch: { ...sw, seconds: clamp(Number(e.target.value) * 60, SECONDS.min, SECONDS.max) } })}
                className="w-20"
              />
              <span className="text-sm text-muted-foreground">minutes</span>
            </div>
          )}
          {sw.on === "beat" && (
            <div className="flex items-center gap-2 pl-7">
              <label htmlFor={`${id}-beats`} className="text-sm">
                After
              </label>
              <Input id={`${id}-beats`} type="number" min={BEATS.min} max={BEATS.max} step={4} value={sw.beats} onChange={(e) => set({ switch: { ...sw, beats: clamp(Number(e.target.value), BEATS.min, BEATS.max) } })} className="w-20" />
              <span className="text-sm text-muted-foreground">beats</span>
            </div>
          )}
        </fieldset>
      </div>
      <div className="grid max-w-md gap-3">
        <div className="grid gap-1.5">
          <label htmlFor={`${id}-transition`} className="text-sm font-medium">
            Transition
          </label>
          <SelectField
            id={`${id}-transition`}
            aria-invalid={undefined}
            aria-describedby={`${id}-transition-d`}
            disabled={!editable}
            value={draft.transition?.type ?? OWN}
            onValueChange={(v) => set({ transition: v === OWN ? null : { type: v, duration: draft.transition?.duration ?? 1.5 } })}
            options={[{ value: OWN, label: "Each preset’s own" }, ...(transitions.data ?? []).map((t) => ({ value: t.id, label: t.label }))]}
          />
          <p id={`${id}-transition-d`} className="text-xs text-muted-foreground">
            How one preset gives way to the next.
          </p>
        </div>
        {draft.transition && draft.transition.type !== "cut" && (
          <div className="grid gap-2">
            <div className="flex items-baseline justify-between">
              <span id={`${id}-duration`} className="text-sm">
                Takes
              </span>
              <span className="text-sm text-muted-foreground tabular-nums">{draft.transition.duration.toFixed(1)} s</span>
            </div>
            <Slider
              min={0}
              max={MAX_TRANSITION_S}
              step={0.5}
              value={[draft.transition.duration]}
              disabled={!editable}
              onValueChange={([v]) => set({ transition: { type: draft.transition!.type, duration: v } })}
              thumbProps={{ "aria-labelledby": `${id}-duration`, "aria-valuetext": `${draft.transition.duration.toFixed(1)} seconds` }}
            />
          </div>
        )}
      </div>
    </Part>
  );
}

function WherePlays({ draft, setDraft, editable, otherRotation }: { draft: Draft; setDraft: (f: (d: Draft) => Draft) => void; editable: boolean; otherRotation: boolean }) {
  const id = useId();
  const devices = useQuery({ queryKey: queryKeys.devices, queryFn: devicesApi.list, staleTime: 60_000, enabled: editable });
  const themes = useThemes(editable);
  const config = draft.config;
  const set = (changes: Partial<CollectionConfig>) => setDraft((d) => ({ ...d, config: { ...d.config, ...changes } }));
  const toggle = <T,>(list: readonly T[], value: T, on: boolean) => (on ? [...list.filter((v) => v !== value), value] : list.filter((v) => v !== value));
  const themeList = [{ id: "default", name: "Sonara’s own look" }, ...(themes.data?.items ?? []).filter((t) => t.enabled).map((t) => ({ id: t.id, name: t.name }))];
  const deviceList = devices.data?.items ?? [];
  return (
    <Part title="Where it plays by itself" description="Without these it plays only when somebody chooses it. A rule that picks something else comes first.">
      <div className="flex items-start justify-between gap-4 rounded-lg border p-3">
        <div className="grid gap-0.5">
          <label htmlFor={`${id}-rotation`} className="text-sm font-medium">
            Use for rotation
          </label>
          <p id={`${id}-rotation-d`} className="text-xs text-muted-foreground">
            It plays whenever nothing else was chosen.{otherRotation && draft.rotation ? " It takes over from the collection that does that now." : otherRotation ? " Another collection does that now." : ""}
          </p>
        </div>
        <Switch id={`${id}-rotation`} checked={draft.rotation} disabled={!editable} onCheckedChange={(on) => setDraft((d) => ({ ...d, rotation: on }))} aria-describedby={`${id}-rotation-d`} data-testid="viz-collection-rotation-switch" />
      </div>
      <div className="grid gap-6 md:grid-cols-3">
        <fieldset className="grid content-start gap-2" disabled={!editable}>
          <legend className="mb-1 text-sm font-medium">On these kinds of devices</legend>
          {DEVICE_TYPES.map((t: DeviceType) => (
            <label key={t} className="flex items-center gap-2 text-sm">
              <Checkbox checked={config.device_types.includes(t)} onCheckedChange={(on) => set({ device_types: toggle(config.device_types, t, on === true) })} />
              {DEVICE_TYPE_WORDS[t]}
            </label>
          ))}
        </fieldset>
        {editable && deviceList.length > 0 && (
          <fieldset className="grid content-start gap-2">
            <legend className="mb-1 text-sm font-medium">On these devices of yours</legend>
            {deviceList.slice(0, 50).map((d) => (
              <label key={d.id} className="flex min-w-0 items-center gap-2 text-sm">
                <Checkbox checked={config.devices.includes(d.id)} onCheckedChange={(on) => set({ devices: toggle(config.devices, d.id, on === true) })} />
                <span className="truncate">{d.name}</span>
              </label>
            ))}
          </fieldset>
        )}
        {editable && (
          <fieldset className="grid content-start gap-2">
            <legend className="mb-1 text-sm font-medium">With these themes</legend>
            {themeList.map((t) => (
              <label key={t.id} className="flex min-w-0 items-center gap-2 text-sm">
                <Checkbox checked={config.themes.includes(t.id)} onCheckedChange={(on) => set({ themes: toggle(config.themes, t.id, on === true) })} />
                <span className="truncate">{t.name}</span>
              </label>
            ))}
          </fieldset>
        )}
      </div>
    </Part>
  );
}

function InstalledNotice({ collection }: { collection: VizCollectionDetail }) {
  const update = useUpdateCollection();
  const reset = useResetCollection();
  const [look, setLook] = useState<{ version: string; changes: string[]; lost: string[] } | null>(null);
  const [confirm, setConfirm] = useState(false);
  const pkg = collection.package!;
  const changes = useMemo(() => collection.changes.map((c) => c.label), [collection.changes]);
  return (
    <div className={cn("grid gap-2 rounded-lg border px-3 py-2 text-sm")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span>
          Installed{pkg.version ? `, version ${pkg.version}` : ""}
          {pkg.update ? `. Version ${pkg.update} is out.` : "."}
        </span>
        <div className="flex flex-wrap gap-2">
          {pkg.update && !look && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={update.isPending}
              onClick={() => update.mutate({ id: collection.id, dryRun: true }, { onSuccess: (a) => setLook({ version: a.version, changes: a.changes.map((c) => c.label), lost: a.lost.map((c) => c.label) }) })}
            >
              <RefreshCw aria-hidden />
              See what changes
            </Button>
          )}
          {changes.length > 0 && (
            <Button type="button" size="sm" variant="outline" onClick={() => setConfirm(true)} disabled={reset.isPending}>
              <RotateCcw aria-hidden />
              Put it back as it came
            </Button>
          )}
        </div>
      </div>
      {look && (
        <div className="grid gap-2">
          <p className="text-muted-foreground">{look.changes.length ? `Version ${look.version}: ${look.changes.slice(0, 10).join(", ")}.` : `Version ${look.version} changes nothing you would see.`}</p>
          {look.lost.length > 0 && <p className="text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">What you changed there goes: {look.lost.join(", ")}.</p>}
          <div className="flex gap-2">
            <Button type="button" size="sm" onClick={() => update.mutate({ id: collection.id, dryRun: false }, { onSuccess: () => setLook(null) })} disabled={update.isPending}>
              Update to {look.version}
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setLook(null)}>
              Not now
            </Button>
          </div>
        </div>
      )}
      {changes.length > 0 && <p className="text-muted-foreground">You changed: {changes.slice(0, 8).join(", ")}{changes.length > 8 ? ` and ${changes.length - 8} more` : ""}.</p>}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Put it back as it came?"
        description="Your changes to the collection go. The presets it brought stay as they are."
        confirmLabel="Put it back"
        onConfirm={() => reset.mutate(collection)}
      />
    </div>
  );
}
