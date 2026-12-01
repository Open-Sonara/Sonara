"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, EyeOff, Eye, Plus, Trash2, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { versionsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { VersionPreferences, VersionsSettings, VersionType } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import type { FieldErrors } from "@/lib/utils/validation";
import { preferenceProblems, splitKeywords } from "@/lib/versions/versions";
import { useVersionTypes } from "./versions";

const PREFS = ["me", "version-preferences"] as const;

/** The server's reason for a refused field (such as a keyword), else the general message. */
function fieldOrMessage(error: unknown, fallback: string): string {
  const field = isApiError(error) ? Object.values(error.fieldErrors)[0] : undefined;
  return field ?? errorMessage(error, fallback);
}

function PreferencesForm({ initial, catalog }: { initial: VersionPreferences; catalog: VersionType[] }) {
  const queryClient = useQueryClient();
  const [p, setP] = useState(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => versionsApi.savePreferences(p),
    onSuccess: (saved) => {
      queryClient.setQueryData(PREFS, saved);
      toast.success("Version preferences saved.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your version preferences.")),
  });
  const dirty = JSON.stringify(p) !== JSON.stringify(initial);
  const choices = catalog.filter((t) => t.category !== "original");
  const addPreferred = (slug: string) => setP((x) => ({ ...x, preferred_types: [...x.preferred_types, slug] }));
  const move = (i: number, d: -1 | 1) =>
    setP((x) => {
      const list = [...x.preferred_types];
      [list[i], list[i + d]] = [list[i + d], list[i]];
      return { ...x, preferred_types: list };
    });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const problems = preferenceProblems(p);
    setErrors(problems);
    if (Object.keys(problems).length === 0) save.mutate();
  };
  return (
    <form onSubmit={submit} noValidate className="grid gap-4" data-testid="version-preferences">
      <FormField label="When a song has several versions">
        {(control) => (
          <SelectField
            {...control}
            className="max-w-sm"
            value={p.mode}
            onValueChange={(v) => setP((x) => ({ ...x, mode: v }))}
            options={[
              { value: "include_all", label: "Include all versions" },
              { value: "prefer_original", label: "Prefer the original" },
              { value: "prefer_types", label: "Prefer the types I choose" },
            ]}
          />
        )}
      </FormField>
      {p.mode === "prefer_types" && (
        <div className="grid gap-2">
          <p className="text-sm font-medium">Preferred types, in order</p>
          {p.preferred_types.length === 0 ? (
            <p className="text-sm text-muted-foreground">None yet.</p>
          ) : (
            <ol className="grid gap-1">
              {p.preferred_types.map((slug, i) => (
                <li key={slug} className="flex items-center gap-1 rounded-lg border px-2 py-1 text-sm">
                  <span className="w-5 text-muted-foreground tabular-nums">{i + 1}</span>
                  <span className="min-w-0 flex-1">{catalog.find((t) => t.slug === slug)?.name ?? slug}</span>
                  <Button type="button" size="icon-xs" variant="ghost" aria-label={`Move ${slug} up`} disabled={i === 0} onClick={() => move(i, -1)}>
                    <ArrowUp aria-hidden />
                  </Button>
                  <Button type="button" size="icon-xs" variant="ghost" aria-label={`Move ${slug} down`} disabled={i === p.preferred_types.length - 1} onClick={() => move(i, 1)}>
                    <ArrowDown aria-hidden />
                  </Button>
                  <Button type="button" size="icon-xs" variant="ghost" aria-label={`Remove ${slug}`} onClick={() => setP((x) => ({ ...x, preferred_types: x.preferred_types.filter((s) => s !== slug) }))}>
                    <X aria-hidden />
                  </Button>
                </li>
              ))}
            </ol>
          )}
          <FormField label="Add a preferred type" error={errors.preferred_types} className="max-w-sm">
            {(control) => (
              <SelectField
                {...control}
                value=""
                placeholder="Choose a type"
                onValueChange={(v) => v && addPreferred(v)}
                options={choices.filter((t) => !p.preferred_types.includes(t.slug)).map((t) => ({ value: t.slug, label: t.name }))}
              />
            )}
          </FormField>
        </div>
      )}
      <fieldset className="grid gap-1.5" data-testid="excluded-types">
        <legend className="mb-1 text-sm font-medium">Leave these out of recommendations, mixes and radio</legend>
        <div className="grid gap-1.5 sm:grid-cols-3">
          {choices.map((t) => (
            <div key={t.slug} className="flex items-center gap-2">
              <Checkbox
                id={`ex-${t.slug}`}
                checked={p.excluded_types.includes(t.slug)}
                onCheckedChange={(v) => setP((x) => ({ ...x, excluded_types: v === true ? [...x.excluded_types, t.slug] : x.excluded_types.filter((s) => s !== t.slug) }))}
              />
              <Label htmlFor={`ex-${t.slug}`} className="font-normal">
                {t.name}
              </Label>
            </div>
          ))}
        </div>
        {errors.excluded_types && <p className="text-sm text-destructive">{errors.excluded_types}</p>}
      </fieldset>
      <FormField label="Explicit and clean versions">
        {(control) => (
          <SelectField
            {...control}
            className="max-w-sm"
            value={p.explicit}
            onValueChange={(v) => setP((x) => ({ ...x, explicit: v }))}
            options={[
              { value: "any", label: "No preference" },
              { value: "explicit", label: "Prefer explicit" },
              { value: "clean", label: "Prefer clean" },
            ]}
          />
        )}
      </FormField>
      <SwitchRow title="Keep versions of the same song apart when shuffling" description="Recordings of one song are spread out in shuffled queues." control={(c) => <Switch {...c} checked={p.separate_versions} onCheckedChange={(v) => setP((x) => ({ ...x, separate_versions: v }))} />} />
      <SwitchRow title="Use my preferred version when importing playlists" description="Imports and subscriptions pick your preferred version of a matched song." control={(c) => <Switch {...c} checked={p.substitute_in_imports} onCheckedChange={(v) => setP((x) => ({ ...x, substitute_in_imports: v }))} />} />
      <p className="text-xs text-muted-foreground text-pretty">
        These apply to search ranking, recommendations, mixes and radio, smart playlists without version rules, playlist imports and shuffle. Your library and playlists don’t change.
      </p>
      <div className="flex gap-2">
        <Button type="submit" disabled={!dirty || save.isPending}>
          Save
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" onClick={() => setP(initial)}>
            Discard changes
          </Button>
        )}
      </div>
    </form>
  );
}

/** Settings → Playback: which versions of a song you prefer. */
export function VersionPreferencesSection() {
  const prefs = useQuery({ queryKey: PREFS, queryFn: versionsApi.preferences });
  const catalog = useVersionTypes();
  return (
    <SettingsSection title="Versions" description="Covers, remixes, live recordings, nightcore and other versions of the same song.">
      {prefs.isPending || catalog.isPending ? (
        <Skeleton className="h-40" />
      ) : prefs.isError ? (
        <ErrorState error={prefs.error} title="Couldn’t load your version preferences" onRetry={() => void prefs.refetch()} />
      ) : (
        <PreferencesForm key={JSON.stringify(prefs.data)} initial={prefs.data} catalog={catalog.data?.items ?? []} />
      )}
    </SettingsSection>
  );
}

function validate(v: VersionsSettings): FieldErrors {
  const e: FieldErrors = {};
  const range = (n: number) => Number.isFinite(n) && n >= 0 && n <= 1;
  if (!range(v.review_floor)) e.review_floor = "Use 0–1.";
  if (!range(v.auto_confirm)) e.auto_confirm = "Use 0–1.";
  if (!range(v.type_auto_confirm)) e.type_auto_confirm = "Use 0–1.";
  if (range(v.review_floor) && range(v.auto_confirm) && v.review_floor >= v.auto_confirm) e.review_floor = "Must be below the automatic confirmation score.";
  if (!Number.isInteger(v.max_title_group) || v.max_title_group < 2) e.max_title_group = "Use a whole number of 2 or more.";
  const audio = v.audio_matches_per_run ?? 40;
  if (!Number.isInteger(audio) || audio < 0 || audio > 1000) e.audio_matches_per_run = "Use a whole number from 0 to 1,000.";
  return e;
}

function DetectionSettings() {
  const s = useSettingsGroup("versions", validate);
  const v = s.value;
  const set = (patch: Partial<VersionsSettings>) => s.setDraft((c) => ({ ...c, ...patch }));
  const num = (key: "type_auto_confirm" | "auto_confirm" | "review_floor", label: string, hint: string) => (
    <FormField label={label} hint={hint} error={s.errors[key]}>
      {(control) => <NumberInput {...control} className="max-w-32" value={v![key]} onValueChange={(x) => set({ [key]: x } as Partial<VersionsSettings>)} />}
    </FormField>
  );
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void s.save();
      }}
    >
      <SettingsSection
        title="Detection"
        footer={
          v && (
            <>
              {s.dirty && (
                <Button type="button" variant="ghost" onClick={s.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!s.dirty || s.saving}>
                Save changes
              </Button>
            </>
          )
        }
      >
        {s.query.isPending ? (
          <Skeleton className="h-40" />
        ) : s.query.isError ? (
          <ErrorState error={s.query.error} title="Couldn’t load version settings" onRetry={() => void s.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-3" data-testid="versions-settings">
              <SwitchRow className="pt-0" title="Detect versions" description="Reads titles, tags and (optionally) MusicBrainz for new or retitled tracks every 15 minutes." control={(c) => <Switch {...c} checked={v.enabled} onCheckedChange={(x) => set({ enabled: x })} />} />
              <SwitchRow title="Use MusicBrainz relationships" description="When MusicBrainz enrichment is on: works, covers, remixes and credits." control={(c) => <Switch {...c} checked={v.use_musicbrainz} onCheckedChange={(x) => set({ use_musicbrainz: x })} />} />
              <SwitchRow title="Detect tempo changes" description="Uses local analysis (BPM, key) and compares recordings by sound after undoing a speed or pitch change, to spot nightcore and slowed edits that fingerprints miss." control={(c) => <Switch {...c} checked={v.tempo_detection} onCheckedChange={(x) => set({ tempo_detection: x })} />} />
              <div className="grid gap-3 sm:grid-cols-2">
                {num("auto_confirm", "Confirm links automatically from", "0–1. Links this certain are applied.")}
                {num("review_floor", "Suggest links from", "0–1, below the automatic score. Weaker ones are dropped.")}
                {num("type_auto_confirm", "Confirm version types from", "0–1.")}
                <FormField label="Largest title group" hint="Titles shared by more recordings than this (like “Intro”) never link automatically." error={s.errors.max_title_group}>
                  {(control) => <NumberInput {...control} className="max-w-32" value={v.max_title_group} onValueChange={(x) => set({ max_title_group: x })} />}
                </FormField>
                <FormField label="Sound comparisons per pass" hint="Pairs of recordings compared by sound every 15 minutes, with FFmpeg. 0 turns it off." error={s.errors.audio_matches_per_run}>
                  {(control) => <NumberInput {...control} className="max-w-32" value={v.audio_matches_per_run ?? 40} onValueChange={(x) => set({ audio_matches_per_run: x })} disabled={!v.tempo_detection} />}
                </FormField>
              </div>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

function CustomTypes() {
  const queryClient = useQueryClient();
  const types = useVersionTypes();
  const [name, setName] = useState("");
  const [category, setCategory] = useState("other");
  const [same, setSame] = useState(false);
  const [keywords, setKeywords] = useState("");
  const [editingKeywords, setEditingKeywords] = useState<{ slug: string; text: string } | null>(null);
  const [deleting, setDeleting] = useState<VersionType | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["versions", "types"] });
  const create = useMutation({
    mutationFn: () => versionsApi.createType({ name: name.trim(), category, same_performance: same, keywords: splitKeywords(keywords) }),
    onSuccess: () => {
      setName("");
      setKeywords("");
      toast.success("Version type created.");
      refresh();
    },
    onError: (error) => toast.error(fieldOrMessage(error, "Couldn’t create the type.")),
  });
  const update = useMutation({
    mutationFn: ({ slug, body }: { slug: string; body: Parameters<typeof versionsApi.updateType>[1] }) => versionsApi.updateType(slug, body),
    onSuccess: refresh,
    onError: (error) => toast.error(fieldOrMessage(error, "Couldn’t change the type.")),
  });
  const [renaming, setRenaming] = useState<{ slug: string; name: string } | null>(null);
  return (
    <SettingsSection title="Version types" description="Built-in types can be renamed or hidden from browsing; your own can also be deleted, and their keywords let detection find them in titles. Types from modules are named by the module.">
      {types.isPending ? (
        <Skeleton className="h-40" />
      ) : (
        <ul className="grid gap-1" data-testid="version-types-admin">
          {(types.data?.items ?? []).map((t) => (
            <li key={t.slug} className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border px-3 py-1.5 text-sm">
              {renaming?.slug === t.slug ? (
                <form
                  className="flex min-w-0 flex-1 gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (renaming.name.trim()) update.mutate({ slug: t.slug, body: { name: renaming.name.trim() } });
                    setRenaming(null);
                  }}
                >
                  <Input value={renaming.name} onChange={(e) => setRenaming({ slug: t.slug, name: e.target.value })} aria-label="Type name" autoFocus className="h-8" />
                  <Button size="sm" type="submit">
                    Save
                  </Button>
                </form>
              ) : t.module_id ? (
                <span className="min-w-0 flex-1 truncate">
                  {t.name}{" "}
                  <span className="text-xs text-muted-foreground">
                    · {t.category} · {t.track_count.toLocaleString("en-US")} · from the module {t.module_id}
                    {t.active === false ? " (switched off: kept, not offered)" : ""}
                  </span>
                </span>
              ) : (
                <button type="button" className="min-w-0 flex-1 truncate text-left hover:underline" onClick={() => setRenaming({ slug: t.slug, name: t.name })} aria-label={`Rename ${t.name}`}>
                  {t.name} <span className="text-xs text-muted-foreground">· {t.category} · {t.track_count.toLocaleString("en-US")}</span>
                </button>
              )}
              {!t.builtin && !t.module_id && (
                <Button size="xs" variant="ghost" onClick={() => setEditingKeywords({ slug: t.slug, text: (t.keywords ?? []).join(", ") })} aria-label={`Keywords of ${t.name}`}>
                  {(t.keywords ?? []).length > 0 ? `Keywords: ${(t.keywords ?? []).join(", ")}` : "Add keywords"}
                </Button>
              )}
              {t.module_id && (t.keywords ?? []).length > 0 && <span className="text-xs text-muted-foreground">Keywords: {(t.keywords ?? []).join(", ")}</span>}
              {editingKeywords?.slug === t.slug && (
                <form
                  className="flex w-full min-w-0 flex-wrap items-end gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    update.mutate({ slug: t.slug, body: { keywords: splitKeywords(editingKeywords.text) } });
                    setEditingKeywords(null);
                  }}
                >
                  <FormField label="Keywords, separated by commas" hint="Whole words in a title’s brackets or after a dash, like “(Vaporwave)”." className="min-w-48 flex-1">
                    {(control) => <Input {...control} value={editingKeywords.text} onChange={(e) => setEditingKeywords({ slug: t.slug, text: e.target.value })} maxLength={600} autoFocus />}
                  </FormField>
                  <Button size="sm" type="submit">
                    Save keywords
                  </Button>
                  <Button size="sm" type="button" variant="ghost" onClick={() => setEditingKeywords(null)}>
                    Cancel
                  </Button>
                </form>
              )}
              <Button size="icon-xs" variant="ghost" aria-label={t.browsable ? `Hide ${t.name} from browsing` : `Show ${t.name} when browsing`} onClick={() => update.mutate({ slug: t.slug, body: { browsable: !t.browsable } })}>
                {t.browsable ? <Eye aria-hidden /> : <EyeOff aria-hidden />}
              </Button>
              {!t.builtin && (!t.module_id || t.active === false) && (
                <Button size="icon-xs" variant="ghost" className="text-destructive" aria-label={`Delete ${t.name}`} onClick={() => setDeleting(t)}>
                  <Trash2 aria-hidden />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) create.mutate();
        }}
      >
        <FormField label="New type" className="min-w-48 flex-1">
          {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={60} />}
        </FormField>
        <FormField label="Category" className="w-40">
          {(control) => (
            <SelectField {...control} value={category} onValueChange={setCategory} options={["edit", "performance", "arrangement", "derivative", "release", "other"].map((c) => ({ value: c, label: c[0].toUpperCase() + c.slice(1) }))} />
          )}
        </FormField>
        <FormField label="Keywords" optional hint="Separated by commas." className="min-w-48 flex-1">
          {(control) => <Input {...control} value={keywords} onChange={(e) => setKeywords(e.target.value)} maxLength={600} placeholder="vaporwave, slushwave" />}
        </FormField>
        <div className="flex items-center gap-2 pb-2">
          <Checkbox id="vt-same" checked={same} onCheckedChange={(v) => setSame(v === true)} />
          <Label htmlFor="vt-same" className="font-normal">
            Same performance
          </Label>
        </div>
        <Button type="submit" variant="outline" disabled={!name.trim() || create.isPending}>
          <Plus aria-hidden /> Add type
        </Button>
      </form>
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.name ?? ""}”?`}
        description="Recordings lose this type; the recordings themselves stay."
        confirmLabel="Delete type"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          await versionsApi.deleteType(deleting.slug);
          refresh();
        }}
      />
    </SettingsSection>
  );
}

export function VersionsSettingsPage() {
  const user = useCurrentUser();
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Versions" description="How Sonara finds covers, remixes, live recordings and other versions of the same song, and which kinds exist." />
      <DetectionSettings />
      {hasPermission(user, "library.manage") && <CustomTypes />}
    </div>
  );
}
