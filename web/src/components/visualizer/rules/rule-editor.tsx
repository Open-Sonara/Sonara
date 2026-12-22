"use client";

/**
 * Sonara Visualizer (Phase 44), U2: making or changing one rule. "When" (conditions from the server's fields) and "Then"
 * (a preset or a collection, and if wanted the colors, strength, brightness or the music video), with the name it gets by
 * itself unless one is given. What keeps it from being saved is said next to the part, in words.
 */
import { Minus, Plus } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { toast } from "sonner";
import { useEntityLists } from "@/components/flow/editor/entity-picker";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Slider } from "@/components/ui/slider";
import { errorMessage } from "@/lib/api/errors";
import { findPreset } from "@/lib/viz-app/center/gallery";
import { useGallery } from "@/lib/viz-app/center/hooks";
import { actionProblem, cleanAction, countNodes, PALETTE_WORDS, PALETTES, ruleProblem } from "@/lib/viz-app/center/rules";
import type { PaletteSourceName, RuleAction, RuleFields, RuleGroup, RuleIn } from "@/lib/viz-app/center/types";
import { useCollections } from "@/lib/viz-app/center/use-collections";
import { useSaveRule } from "@/lib/viz-app/center/use-rules";
import { PresetPicker } from "../collections/preset-picker";
import { PresetPicture } from "../preset-picture";
import { GroupEditor } from "./condition-editor";

export interface RuleDraft {
  id: string | null;
  rule: RuleIn;
  names: Record<string, string>;
  /** Something to choose before it can be saved (an example without its genre). */
  missing?: string | null;
}

export function RuleEditor({ draft, fields, onClose }: { draft: RuleDraft | null; fields: RuleFields; onClose: () => void }) {
  return (
    <Dialog open={draft !== null} onOpenChange={(open) => !open && onClose()}>
      {draft && (
        <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-3xl" data-testid="viz-rule-editor">
          <Body key={draft.id ?? "new"} draft={draft} fields={fields} onClose={onClose} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Body({ draft, fields, onClose }: { draft: RuleDraft; fields: RuleFields; onClose: () => void }) {
  const id = useId();
  const save = useSaveRule();
  const [conditions, setConditions] = useState<RuleGroup>(draft.rule.conditions);
  const [action, setAction] = useState<RuleAction>(draft.rule.action);
  const [name, setName] = useState(draft.rule.name ?? "");
  const [named, setNamed] = useState(false);
  const [names, setNames] = useState<Record<string, string>>(draft.names);
  const [tried, setTried] = useState(false);
  // Every picker the server's fields can need; lists load only for kinds that are there.
  const need = useMemo(() => new Set(fields.fields.map((f) => f.of).filter((x): x is string => Boolean(x))), [fields.fields]);
  const lists = useEntityLists(need, undefined);
  const problem = ruleProblem({ conditions, action }, fields.fields, fields.limits);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (problem) return;
    const rule: RuleIn = { conditions, action: cleanAction(action), ...(named || !draft.id ? (name.trim() ? { name: name.trim() } : draft.id ? { name: "" } : {}) : {}) };
    save.mutate(
      { id: draft.id, rule: draft.id ? rule : { ...rule, enabled: true } },
      {
        onSuccess: (saved) => {
          toast.success(draft.id ? "Saved the rule." : `Added the rule “${saved.name}”.`);
          onClose();
        },
        onError: (error) => toast.error(errorMessage(error, "Couldn’t save the rule.")),
      },
    );
  };

  return (
    <form onSubmit={submit} className="grid gap-5">
      <DialogHeader className="pr-8">
        <DialogTitle>{draft.id ? "Change the rule" : "New rule"}</DialogTitle>
        <DialogDescription>When a moment fits, it shows what the rule says. The first rule in the list that fits decides.</DialogDescription>
      </DialogHeader>
      {draft.missing && <p className="rounded-lg border bg-muted/40 px-3 py-2 text-sm">{draft.missing}</p>}
      <section aria-labelledby={`${id}-when`} className="grid gap-2">
        <h3 id={`${id}-when`} className="text-sm font-semibold">
          When
        </h3>
        <GroupEditor
          group={conditions}
          onChange={setConditions}
          fields={fields.fields}
          limits={fields.limits}
          lists={lists}
          names={names}
          onName={(nid, label) => setNames((all) => ({ ...all, [nid]: label }))}
          showProblems={tried}
        />
      </section>
      <section aria-labelledby={`${id}-then`} className="grid gap-2">
        <h3 id={`${id}-then`} className="text-sm font-semibold">
          Then
        </h3>
        <ActionEditor action={action} onChange={setAction} />
        {tried && actionProblem(action) && (
          <p className="text-xs text-destructive" role="alert">
            {actionProblem(action)}
          </p>
        )}
      </section>
      <div className="grid max-w-md gap-1.5">
        <label htmlFor={`${id}-name`} className="text-sm font-medium">
          Name <span className="font-normal text-muted-foreground">(optional)</span>
        </label>
        <Input
          id={`${id}-name`}
          value={name}
          onChange={(e) => {
            setNamed(true);
            setName(e.target.value.slice(0, 100));
          }}
          placeholder="Named after its conditions"
          aria-describedby={`${id}-name-d`}
        />
        <p id={`${id}-name-d`} className="text-xs text-muted-foreground">
          Leave it empty and it’s called after what it asks.
        </p>
      </div>
      <DialogFooter>
        {tried && problem && (
          <p className="mr-auto self-center text-sm text-destructive" role="alert">
            {countNodes(conditions) > fields.limits.conditions ? problem : "Something above isn’t done yet."}
          </p>
        )}
        <Button type="button" variant="outline" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending} data-testid="viz-rule-save">
          {save.isPending ? "Saving…" : draft.id ? "Save" : "Add the rule"}
        </Button>
      </DialogFooter>
    </form>
  );
}

type Shows = "preset" | "collection" | "settings";
const KEEP = "keep";

/** "Then": also the editor of a playlist's, Collection's, Blend's, era's or chapter's own rule (U5's "Visualizer for this …"). */
/** What a rule does. `shared`: what a Blend shares with everybody in it: only presets and collections shared with the server,
 * and colors; how strong it is and the music video stay each person's own, so those aren't offered. */
export function ActionEditor({ action, onChange, shared = false }: { action: RuleAction; onChange: (a: RuleAction) => void; shared?: boolean }) {
  const id = useId();
  const gallery = useGallery();
  const collections = useCollections();
  const [picking, setPicking] = useState(false);
  const shows: Shows = action.preset ? "preset" : action.collection !== undefined && action.collection !== null ? "collection" : "settings";
  const [mode, setMode] = useState<Shows>(shows);
  const preset = findPreset(gallery.data?.items ?? [], action.preset ?? null);
  const collectionList = (collections.data?.pages ?? []).flatMap((p) => p.items).filter((c) => !shared || c.visibility === "server");
  const set = (changes: Partial<RuleAction>) => onChange({ ...action, ...changes });
  const choose = (next: Shows) => {
    setMode(next);
    if (next === "settings") set({ preset: null, collection: null });
    if (next === "preset") set({ collection: null });
    if (next === "collection") set({ preset: null });
  };
  const colors = action.colors ?? [];
  return (
    <div className="grid gap-5">
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">It shows</legend>
        <RadioGroup value={mode} onValueChange={(v) => choose(v as Shows)} className="grid gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <RadioGroupItem value="preset" id={`${id}-preset`} />
            <label htmlFor={`${id}-preset`} className="text-sm">
              A preset
            </label>
            {mode === "preset" && (
              <div className="flex min-w-0 items-center gap-2">
                {preset && <PresetPicture url={preset.preview_url} className="w-14 rounded-md" />}
                <span className="truncate text-sm font-medium">{preset?.name ?? (action.preset ? "A preset that’s gone" : "")}</span>
                <Button type="button" variant="outline" size="sm" onClick={() => setPicking(true)} data-testid="viz-rule-choose-preset">
                  {action.preset ? "Another one…" : "Choose a preset…"}
                </Button>
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <RadioGroupItem value="collection" id={`${id}-collection`} disabled={!collectionList.length} />
            <label htmlFor={`${id}-collection`} className="text-sm">
              A collection{!collectionList.length && collections.isSuccess ? (shared ? " (none is shared with the server yet)" : " (you have none yet)") : ""}
            </label>
            {mode === "collection" && collectionList.length > 0 && (
              <SelectField
                aria-invalid={undefined}
                aria-describedby={undefined}
                id={`${id}-collection-choice`}
                value={action.collection ?? ""}
                onValueChange={(v) => set({ collection: v, preset: null })}
                options={collectionList.map((c) => ({ value: c.id, label: c.name }))}
                placeholder="Choose a collection"
                className="w-auto min-w-48"
              />
            )}
          </div>
          <div className="flex items-center gap-3">
            <RadioGroupItem value="settings" id={`${id}-settings`} />
            <label htmlFor={`${id}-settings`} className="text-sm">
              {shared ? "What each person would show anyway, with the colors below" : "What it would show anyway, changed only as below"}
            </label>
          </div>
        </RadioGroup>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="grid content-start gap-1.5">
          <label htmlFor={`${id}-palette`} className="text-sm font-medium">
            Colors
          </label>
          <SelectField
            id={`${id}-palette`}
            aria-invalid={undefined}
            aria-describedby={undefined}
            value={action.palette ?? KEEP}
            onValueChange={(v) => set(v === KEEP ? { palette: null, colors: undefined } : { palette: v as PaletteSourceName, ...(v === "custom" && colors.length < 2 ? { colors: ["#7c5cff", "#22d3ee"] } : {}) })}
            options={[{ value: KEEP, label: shared ? "As in each person’s settings" : "As in your settings" }, ...PALETTES.map((p) => ({ value: p, label: PALETTE_WORDS[p] }))]}
          />
          {action.palette === "custom" && (
            <div className="flex flex-wrap items-center gap-2">
              {colors.map((c, i) => (
                <input
                  key={i}
                  type="color"
                  value={c}
                  aria-label={`Color ${i + 1}`}
                  onChange={(e) => set({ colors: colors.map((x, j) => (j === i ? e.target.value.toLowerCase() : x)) })}
                  className="h-8 w-10 cursor-pointer rounded-md border bg-background p-0.5"
                />
              ))}
              <Button type="button" variant="ghost" size="icon-sm" disabled={colors.length >= 6} onClick={() => set({ colors: [...colors, "#ffffff"] })} aria-label="Add a color">
                <Plus aria-hidden />
              </Button>
              <Button type="button" variant="ghost" size="icon-sm" disabled={colors.length <= 2} onClick={() => set({ colors: colors.slice(0, -1) })} aria-label="Take the last color out">
                <Minus aria-hidden />
              </Button>
            </div>
          )}
        </div>
        {!shared && (
          <div className="grid content-start gap-1.5">
            <label htmlFor={`${id}-mode`} className="text-sm font-medium">
              Music video
            </label>
            <SelectField
              id={`${id}-mode`}
              aria-invalid={undefined}
              aria-describedby={undefined}
              value={action.mode ?? KEEP}
              onValueChange={(v) => set({ mode: v === KEEP ? null : (v as "video" | "ambient") })}
              options={[
                { value: KEEP, label: "As in your settings" },
                { value: "video", label: "Show the video when the song has one" },
                { value: "ambient", label: "Show the picture quietly behind everything" },
              ]}
            />
          </div>
        )}
        {!shared && <Amount label="Strength" help="How strongly it reacts to the music." value={action.intensity ?? null} min={0} onChange={(v) => set({ intensity: v })} />}
        {!shared && <Amount label="Brightness" help="Never brighter than your settings allow." value={action.brightness ?? null} min={0.1} onChange={(v) => set({ brightness: v })} />}
      </div>
      <PresetPicker open={picking} onOpenChange={setPicking} title="Choose a preset" multiple={false} onPick={([ref]) => ref && set({ preset: ref, collection: null })} />
    </div>
  );
}

function Amount({ label, help, value, min, onChange }: { label: string; help: string; value: number | null; min: number; onChange: (v: number | null) => void }) {
  const id = useId();
  const on = value !== null;
  return (
    <div className="grid content-start gap-2">
      <label className="flex items-center gap-2 text-sm font-medium">
        <Checkbox checked={on} onCheckedChange={(c) => onChange(c === true ? 0.8 : null)} aria-describedby={`${id}-d`} />
        Change the {label.toLowerCase()}
      </label>
      <p id={`${id}-d`} className="text-xs text-muted-foreground">
        {help}
      </p>
      {on && (
        <div className="flex items-center gap-3">
          <Slider min={min} max={1} step={0.05} value={[value]} onValueChange={([v]) => onChange(v)} thumbProps={{ "aria-label": label, "aria-valuetext": `${Math.round(value * 100)}%` }} />
          <span className="w-10 text-right text-sm tabular-nums">{Math.round(value * 100)}%</span>
        </div>
      )}
    </div>
  );
}

