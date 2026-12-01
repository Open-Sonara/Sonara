"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, Plus, Trash2, Undo2, UserMinus, X } from "lucide-react";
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
import { Textarea } from "@/components/ui/textarea";
import { useVersionTypes } from "@/components/versions/versions";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { AcquisitionRuleKind, DiscoverySettings, ExternalDiscoveryPreferences, OriginalMode } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { DEFAULT_DISCOVERY_PREFERENCES, discoverySourceGroups, INTEREST_KEYS, interestSupport, ORIGINAL_MODES, preferenceProblems, ruleResultText } from "@/lib/discovery/external";
import { formatDateTime } from "@/lib/utils/format";
import type { FieldErrors } from "@/lib/utils/validation";
import { FOLLOWING_KEY } from "./follow-button";

const PREFS_KEY = ["me", "discovery-preferences"] as const;
const FEEDBACK_KEY = ["discover", "feedback"] as const;
const RULES_KEY = ["discover", "acquisition-rules"] as const;

const INTEREST_LABELS: Record<(typeof INTEREST_KEYS)[number], { label: string; placeholder: string }> = {
  genres: { label: "Genres", placeholder: "e.g. Synthwave" },
  artists: { label: "Artists", placeholder: "e.g. Nova Lines" },
  languages: { label: "Languages", placeholder: "e.g. Japanese" },
  periods: { label: "Periods", placeholder: "e.g. 1980s" },
};

function Chips({ label, placeholder, values, onChange, error, disabled = false, note }: { label: string; placeholder: string; values: string[]; onChange: (v: string[]) => void; error?: string; disabled?: boolean; note?: string | null }) {
  const [text, setText] = useState("");
  const add = () => {
    const v = text.trim();
    if (v && !values.includes(v)) onChange([...values, v]);
    setText("");
  };
  return (
    <div className="grid gap-1.5">
      <span className="text-sm font-medium" id={`chips-${label}`}>
        {label}
      </span>
      <ul className="flex flex-wrap gap-1.5" aria-labelledby={`chips-${label}`}>
        {values.map((v) => (
          <li key={v} className="flex items-center gap-1 rounded-full border bg-muted/40 py-0.5 pr-1 pl-2.5 text-xs">
            {v}
            <button type="button" className="rounded-full p-0.5 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((x) => x !== v))}>
              <X className="size-3" aria-hidden />
            </button>
          </li>
        ))}
        {values.length === 0 && <li className="text-xs text-muted-foreground">None yet.</li>}
      </ul>
      <div className="flex max-w-sm gap-2">
        <Input
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
          placeholder={placeholder}
          aria-label={`Add to ${label.toLowerCase()}`}
          aria-describedby={note ? `chips-${label}-note` : undefined}
          maxLength={100}
          className="h-8"
          disabled={disabled}
        />
        <Button type="button" size="sm" variant="outline" onClick={add} disabled={disabled || !text.trim()}>
          <Plus aria-hidden /> Add
        </Button>
      </div>
      {note && (
        <p id={`chips-${label}-note`} className="text-xs text-muted-foreground text-pretty">
          {note}
        </p>
      )}
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

function PreferencesForm({ initial }: { initial: ExternalDiscoveryPreferences }) {
  const queryClient = useQueryClient();
  const types = useVersionTypes();
  const canAcquire = hasPermission(useCurrentUser(), "acquisition.request");
  const sourceInfo = useQuery({ queryKey: ["discover", "sources"], queryFn: discoveryApi.sources, staleTime: 60_000 });
  const [p, setP] = useState(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const catalog = (types.data?.items ?? []).filter((t) => t.category !== "original");
  const groups = discoverySourceGroups(sourceInfo.data?.items ?? []);
  const sources = groups.usable;
  const signals = sourceInfo.data?.signals;
  const save = useMutation({
    mutationFn: (body: ExternalDiscoveryPreferences) => discoveryApi.savePreferences(body),
    onSuccess: (saved) => {
      queryClient.setQueryData(PREFS_KEY, saved);
      void queryClient.invalidateQueries({ queryKey: ["discover", "external"] });
      toast.success("Discovery preferences saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k, v[0] ?? "Check this."])));
      else toast.error(errorMessage(e, "Couldn’t save your preferences."));
    },
  });
  const dirty = JSON.stringify(p) !== JSON.stringify(initial);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found = preferenceProblems(p, catalog.map((t) => t.slug));
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate(p);
  };
  const set = (patch: Partial<ExternalDiscoveryPreferences>) => setP((x) => ({ ...x, ...patch }));
  return (
    <form onSubmit={submit} noValidate className="grid gap-6" data-testid="discovery-preferences">
      <SettingsSection title="Suggestions from services" description="New music from the services this server has enabled. Your taste is read from your own listening; nothing about you is sent to them.">
        <SwitchRow className="pt-0" title="Suggest music from services" description="Discover shows “New to you” sections next to your library’s shelves." control={(c) => <Switch {...c} checked={p.enabled} onCheckedChange={(v) => set({ enabled: v })} />} />
        <SwitchRow title="Only show music I don’t have" description="Music already in the library is left out of the suggestions." control={(c) => <Switch {...c} checked={p.exclude_owned} onCheckedChange={(v) => set({ exclude_owned: v })} />} />
        <fieldset className="grid gap-1.5">
          <legend className="pb-1 text-sm font-medium">Sources</legend>
          <p className="text-xs text-muted-foreground">Services that can suggest music. Leave all unticked to use every one of them.</p>
          {sourceInfo.isPending ? (
            <Skeleton className="h-8" />
          ) : sources.length === 0 ? (
            <p className="text-sm text-muted-foreground">No service that can suggest music is enabled. An administrator turns them on in Settings → Integrations.</p>
          ) : (
            <div className="grid gap-x-3 gap-y-3 sm:grid-cols-3">
              {sources.map((s) => (
                <div key={s.id} className="flex items-center gap-2">
                  <Checkbox id={`src-${s.id}`} checked={p.providers.includes(s.id)} onCheckedChange={(v) => set({ providers: v === true ? [...p.providers, s.id] : p.providers.filter((x) => x !== s.id) })} />
                  <Label htmlFor={`src-${s.id}`} className="grid gap-0 font-normal">
                    <span>{s.name}</span>
                    <span className="text-xs text-muted-foreground">{s.offers.join(", ")}</span>
                  </Label>
                </div>
              ))}
            </div>
          )}
          {(groups.off.length > 0 || groups.unable.length > 0) && (
            <details className="text-xs text-muted-foreground" data-testid="discovery-sources-unavailable">
              <summary className="cursor-pointer">Why other services aren’t listed</summary>
              <ul className="mt-1 grid list-disc gap-0.5 pl-4">
                {[...groups.off, ...groups.unable].map((s) => (
                  <li key={s.id}>
                    <span className="font-medium">{s.name}</span>: {s.reason}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </fieldset>
        <div className="grid gap-4 sm:grid-cols-2">
          {INTEREST_KEYS.map((k) => {
            const support = interestSupport(k, signals);
            return (
              <Chips
                key={k}
                label={INTEREST_LABELS[k].label}
                placeholder={INTEREST_LABELS[k].placeholder}
                values={p.interests[k] ?? []}
                onChange={(v) => set({ interests: { ...p.interests, [k]: v } })}
                error={errors[`interests.${k}`]}
                disabled={!support.enabled}
                note={support.note}
              />
            );
          })}
        </div>
        <SwitchRow
          title="Acquire suggestions automatically"
          description="Only when an administrator has set up a rule: from authorized sources, within the rule’s weekly limit and the server’s storage quota for automatic acquisitions. Approvals and duplicate checks still apply."
          control={(c) => <Switch {...c} checked={p.auto_acquire} onCheckedChange={(v) => set({ auto_acquire: v })} />}
        />
      </SettingsSection>

      <SettingsSection title="Original recordings" description="When you play a cover, remix or edit whose original isn’t in your library, Sonara can look for it on your services.">
        <FormField label="What to do when the original is missing">
          {(c) => <SelectField {...c} className="max-w-sm" value={p.original_mode} onValueChange={(v) => set({ original_mode: v as OriginalMode })} options={ORIGINAL_MODES.map((m) => ({ value: m.value, label: `${m.label}: ${m.help}` }))} />}
        </FormField>
        {p.original_defaults && (
          <p className="text-xs text-muted-foreground" data-testid="original-defaults">
            These are your administrator’s defaults. Changing a mode makes the settings below your own.
          </p>
        )}
        <OverrideTable catalog={catalog} value={p.original_overrides} onChange={(next) => set({ original_overrides: next })} />
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField
            label="Minimum confidence to act automatically"
            hint={`From 0.5 to 1. A credited original artist whose length fits counts about 0.9; when only the title is known, nothing happens automatically.${p.limits?.min_confidence_floor ? ` The server never goes below ${p.limits.min_confidence_floor}.` : ""}`}
            error={errors.min_confidence}
          >
            {(c) => <NumberInput {...c} className="max-w-32" value={p.min_confidence} onValueChange={(v) => set({ min_confidence: v })} />}
          </FormField>
          <FormField label="Automatic requests per day" hint={`From 0 to 50.${p.limits?.max_auto_per_day !== undefined ? ` The server allows at most ${p.limits.max_auto_per_day}.` : ""}`} error={errors.auto_per_day}>
            {(c) => <NumberInput {...c} className="max-w-32" value={p.auto_per_day} onValueChange={(v) => set({ auto_per_day: v })} />}
          </FormField>
          <FormField label="Automatic requests per week" hint={`From 0 to 350, for originals and other versions together.${p.limits?.max_auto_per_week !== undefined ? ` The server allows at most ${p.limits.max_auto_per_week}.` : ""}`} error={errors.auto_per_week}>
            {(c) => <NumberInput {...c} className="max-w-32" value={p.auto_per_week ?? 20} onValueChange={(v) => set({ auto_per_week: v })} />}
          </FormField>
        </div>
      </SettingsSection>

      <SettingsSection title="Other versions of what you play" description="Suggests covers, remixes, nightcore and other versions of the originals you play most, ranked by what you listen to. Only versions that name the original artist are offered, and never types you excluded in your version preferences.">
        <SwitchRow className="pt-0" title="Suggest other versions" control={(c) => <Switch {...c} checked={p.reverse_enabled} onCheckedChange={(v) => set({ reverse_enabled: v })} />} />
        <fieldset className="grid gap-1.5" disabled={!p.reverse_enabled}>
          <legend className="pb-1 text-sm font-medium">Version types</legend>
          <div className="grid gap-x-3 gap-y-3 sm:grid-cols-3">
            {catalog.map((t) => (
              <div key={t.slug} className="flex items-center gap-2">
                <Checkbox id={`rev-${t.slug}`} checked={p.reverse_types.includes(t.slug)} onCheckedChange={(v) => set({ reverse_types: v === true ? [...p.reverse_types, t.slug] : p.reverse_types.filter((x) => x !== t.slug) })} />
                <Label htmlFor={`rev-${t.slug}`} className="font-normal">
                  {t.name}
                </Label>
              </div>
            ))}
          </div>
          {errors.reverse_types && <p className="text-xs text-destructive">{errors.reverse_types}</p>}
        </fieldset>
        <FormField label="At most per song" hint="From 1 to 20." error={errors.reverse_max_per_composition}>
          {(c) => <NumberInput {...c} className="max-w-32" value={p.reverse_max_per_composition} onValueChange={(v) => set({ reverse_max_per_composition: v })} />}
        </FormField>
        {canAcquire && (
          <SwitchRow
            title="Request the best ones automatically"
            description="From authorized sources, at most three each time suggestions are refreshed, within your automatic requests per day and week, your minimum confidence and the server’s storage quota. Versions acquired this way never lead to more."
            control={(c) => <Switch {...c} checked={Boolean(p.reverse_acquire)} disabled={!p.reverse_enabled} onCheckedChange={(v) => set({ reverse_acquire: v })} />}
          />
        )}
      </SettingsSection>

      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={!dirty || save.isPending}>
          Save
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" onClick={() => setP(initial)}>
            Discard changes
          </Button>
        )}
        <Button
          type="button"
          variant="outline"
          className="ml-auto"
          onClick={() => save.mutate({ ...DEFAULT_DISCOVERY_PREFERENCES, original_mode: initial.original_mode, original_overrides: initial.original_overrides, original_defaults: true })}
          disabled={save.isPending}
        >
          Restore defaults
        </Button>
      </div>
    </form>
  );
}

function FeedbackList() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: FEEDBACK_KEY, queryFn: discoveryApi.listFeedback });
  const undo = useMutation({
    mutationFn: (id: string) => discoveryApi.undoFeedback(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: FEEDBACK_KEY });
      void queryClient.invalidateQueries({ queryKey: ["discover", "external"] });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t undo that.")),
  });
  const words: Record<string, string> = { like: "Liked", dislike: "Disliked", heard: "Heard", own: "Own it", not_interested: "Not interested", hide: "Hidden", more: "More like this", less: "Less like this" };
  const items = list.data?.items ?? [];
  return (
    <SettingsSection title="What you told Discover" description="Kept in Sonara; never sent to services. Undo anything to see it again.">
      {list.isPending ? (
        <Skeleton className="h-16" />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing yet.</p>
      ) : (
        <ul className="grid gap-1" data-testid="discovery-feedback">
          {items.map((f) => (
            <li key={f.id} className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-sm hover:bg-accent/40">
              <span className="min-w-0 flex-1 truncate">
                <span className="font-medium">{words[f.action] ?? f.action}</span> · {f.label || f.subject_key}
                <span className="text-xs text-muted-foreground"> · {f.subject} · {formatDateTime(f.created_at)}</span>
              </span>
              <Button size="sm" variant="ghost" onClick={() => undo.mutate(f.id)} disabled={undo.isPending} aria-label={`Undo ${words[f.action] ?? f.action} for ${f.label || f.subject_key}`}>
                <Undo2 aria-hidden /> Undo
              </Button>
            </li>
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

function Following() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: FOLLOWING_KEY, queryFn: discoveryApi.following });
  const unfollow = useMutation({
    mutationFn: (id: string) => discoveryApi.unfollow(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: FOLLOWING_KEY }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t unfollow.")),
  });
  const items = list.data?.items ?? [];
  return (
    <SettingsSection title="Artists you follow" description="Their new releases appear in Discover. Follow artists from their page or from suggestions.">
      {list.isPending ? (
        <Skeleton className="h-16" />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">You don’t follow anyone yet.</p>
      ) : (
        <ul className="grid gap-1" data-testid="followed-artists">
          {items.map((f) => (
            <li key={f.id} className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-sm hover:bg-accent/40">
              <span className="min-w-0 flex-1 truncate">
                {f.artist_id ? (
                  <a href={`/artists/${f.artist_id}`} className="font-medium hover:underline">
                    {f.name}
                  </a>
                ) : (
                  <span className="font-medium">{f.name}</span>
                )}
                <span className="text-xs text-muted-foreground"> · {f.artist_id ? "in your library" : (f.provider ?? "on services")}</span>
              </span>
              <Button size="sm" variant="ghost" onClick={() => unfollow.mutate(f.id)} disabled={unfollow.isPending} aria-label={`Unfollow ${f.name}`}>
                <UserMinus aria-hidden /> Unfollow
              </Button>
            </li>
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

function validateGroup(v: DiscoverySettings): FieldErrors {
  const e: FieldErrors = {};
  if (!Number.isInteger(v.refresh_hours) || v.refresh_hours < 1 || v.refresh_hours > 336) e.refresh_hours = "From 1 to 336 hours.";
  if (!Number.isInteger(v.hidden_gem_fans) || v.hidden_gem_fans < 0 || v.hidden_gem_fans > 10_000_000) e.hidden_gem_fans = "From 0 to 10,000,000.";
  if (!Number.isInteger(v.new_release_days) || v.new_release_days < 1 || v.new_release_days > 365) e.new_release_days = "From 1 to 365 days.";
  if (!Number.isInteger(v.originals_per_run) || v.originals_per_run < 1 || v.originals_per_run > 1000) e.originals_per_run = "From 1 to 1000.";
  if (!Number.isInteger(v.auto_acquire_quota_gb) || v.auto_acquire_quota_gb < 0 || v.auto_acquire_quota_gb > 100_000) e.auto_acquire_quota_gb = "From 0 to 100,000 GB.";
  const floor = v.min_confidence_floor ?? 0.7;
  if (!Number.isFinite(floor) || floor < 0.5 || floor > 1) e.min_confidence_floor = "From 0.5 to 1.";
  const day = v.max_auto_per_day ?? 10;
  if (!Number.isInteger(day) || day < 0 || day > 200) e.max_auto_per_day = "From 0 to 200.";
  const week = v.max_auto_per_week ?? 40;
  if (!Number.isInteger(week) || week < 0 || week > 1000) e.max_auto_per_week = "From 0 to 1000.";
  return e;
}

/** Originals per version type: "As above" or one of the modes. */
function OverrideTable({ catalog, value, onChange, label = "Originals by version type" }: { catalog: { slug: string; name: string }[]; value: Record<string, OriginalMode>; onChange: (next: Record<string, OriginalMode>) => void; label?: string }) {
  return (
    <div className="grid gap-1.5">
      <p className="text-sm font-medium">Per version type</p>
      <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label={label} tabIndex={0}>
        <table className="w-full min-w-[22rem] text-sm" data-testid="original-overrides">
          <thead className="bg-muted/50 text-left text-xs">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">
                Version type
              </th>
              <th scope="col" className="px-3 py-2 font-medium">
                Originals
              </th>
            </tr>
          </thead>
          <tbody>
            {catalog.map((t) => (
              <tr key={t.slug} className="border-t">
                <th scope="row" className="px-3 py-1.5 text-left font-normal">
                  {t.name}
                </th>
                <td className="px-3 py-1.5">
                  <SelectField
                    className="h-8 w-44"
                    aria-label={`Originals of ${t.name}`}
                    value={value[t.slug] ?? "default"}
                    onValueChange={(v) => {
                      const next = { ...value };
                      if (v === "default") delete next[t.slug];
                      else next[t.slug] = v as OriginalMode;
                      onChange(next);
                    }}
                    options={[{ value: "default", label: "As above" }, ...ORIGINAL_MODES.map((m) => ({ value: m.value, label: m.label }))]}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ServerSettings() {
  const s = useSettingsGroup("discovery", validateGroup);
  const v = s.value;
  const types = useVersionTypes();
  const catalog = (types.data?.items ?? []).filter((t) => t.category !== "original");
  const set = (patch: Partial<DiscoverySettings>) => s.setDraft((c) => ({ ...c, ...patch }));
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void s.save();
      }}
    >
      <SettingsSection
        title="Server: external discovery"
        description="For everyone on this server."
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
          <Skeleton className="h-32" />
        ) : s.query.isError ? (
          <ErrorState error={s.query.error} title="Couldn’t load the discovery settings" onRetry={() => void s.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-3" data-testid="discovery-server-settings">
              <SwitchRow className="pt-0" title="External discovery" description="Suggestions from enabled services for people who listened in the last three weeks." control={(c) => <Switch {...c} checked={v.enabled} onCheckedChange={(x) => set({ enabled: x })} />} />
              <SwitchRow title="Look for missing originals" description="An hourly pass searches services for originals of versions people play." control={(c) => <Switch {...c} checked={v.originals_enabled} onCheckedChange={(x) => set({ originals_enabled: x })} />} />
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label="Refresh every (hours)" error={s.errors.refresh_hours}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.refresh_hours} onValueChange={(x) => set({ refresh_hours: x })} />}
                </FormField>
                <FormField label="Hidden gems: fewer fans than" error={s.errors.hidden_gem_fans}>
                  {(c) => <NumberInput {...c} className="max-w-40" value={v.hidden_gem_fans} onValueChange={(x) => set({ hidden_gem_fans: x })} />}
                </FormField>
                <FormField label="New releases from the last (days)" error={s.errors.new_release_days}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.new_release_days} onValueChange={(x) => set({ new_release_days: x })} />}
                </FormField>
                <FormField label="Originals searched per pass" error={s.errors.originals_per_run}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.originals_per_run} onValueChange={(x) => set({ originals_per_run: x })} />}
                </FormField>
                <FormField label="Storage for automatic acquisitions (GB)" hint="Rules and automatic originals stop when their downloads fill it. 0 turns automatic acquisition off." error={s.errors.auto_acquire_quota_gb}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.auto_acquire_quota_gb} onValueChange={(x) => set({ auto_acquire_quota_gb: x })} />}
                </FormField>
                <FormField label="Lowest confidence for automatic actions" hint="From 0.5 to 1. People can ask for more, never less." error={s.errors.min_confidence_floor}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.min_confidence_floor ?? 0.7} onValueChange={(x) => set({ min_confidence_floor: x })} />}
                </FormField>
                <FormField label="Automatic requests per person per day" hint="Originals and other versions. People’s own limits can’t go higher." error={s.errors.max_auto_per_day}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.max_auto_per_day ?? 10} onValueChange={(x) => set({ max_auto_per_day: x })} />}
                </FormField>
                <FormField label="Automatic requests per person per week" error={s.errors.max_auto_per_week}>
                  {(c) => <NumberInput {...c} className="max-w-32" value={v.max_auto_per_week ?? 40} onValueChange={(x) => set({ max_auto_per_week: x })} />}
                </FormField>
              </div>
              <div className="grid gap-3 border-t pt-3">
                <p className="text-sm">Original recordings for people who haven’t chosen their own</p>
                <FormField label="When the original is missing">
                  {(c) => <SelectField {...c} className="max-w-sm" value={v.default_original_mode ?? "suggest"} onValueChange={(x) => set({ default_original_mode: x as OriginalMode })} options={ORIGINAL_MODES.map((m) => ({ value: m.value, label: `${m.label}: ${m.help}` }))} />}
                </FormField>
                <OverrideTable catalog={catalog} value={v.default_original_overrides ?? {}} onChange={(next) => set({ default_original_overrides: next })} label="Default originals by version type" />
              </div>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

const RULE_KINDS: { value: AcquisitionRuleKind; label: string }[] = [
  { value: "recommendations", label: "Recommendations" },
  { value: "followed_releases", label: "New releases of followed artists" },
  { value: "genres", label: "Suggestions in genres" },
  { value: "originals", label: "Missing originals" },
  { value: "creator_catalogs", label: "Authorized creator catalogs" },
];

function AcquisitionRules() {
  const queryClient = useQueryClient();
  const rules = useQuery({ queryKey: RULES_KEY, queryFn: discoveryApi.rules });
  const [name, setName] = useState("");
  const [kind, setKind] = useState<AcquisitionRuleKind>("recommendations");
  const [limit, setLimit] = useState(10);
  const [genres, setGenres] = useState("");
  const [catalogs, setCatalogs] = useState("");
  const [minScore, setMinScore] = useState(0);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: RULES_KEY });
  const create = useMutation({
    mutationFn: () =>
      discoveryApi.createRule({
        name: name.trim(),
        kind,
        enabled: true,
        config: {
          limit_per_week: limit,
          min_score: minScore,
          ...(kind === "genres" ? { genres: genres.split(",").map((g) => g.trim()).filter(Boolean) } : {}),
          ...(kind === "creator_catalogs" ? { catalogs: catalogs.split(/\s+/).map((u) => u.trim()).filter(Boolean) } : {}),
        },
      }),
    onSuccess: () => {
      setName("");
      setGenres("");
      setCatalogs("");
      setErrors({});
      toast.success("Rule created.");
      refresh();
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k.replace(/^config\./, ""), v[0] ?? "Check this."])));
      else toast.error(errorMessage(e, "Couldn’t create the rule."));
    },
  });
  const toggle = useMutation({ mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => discoveryApi.updateRule(id, { enabled }), onSuccess: refresh, onError: (e) => toast.error(errorMessage(e, "Couldn’t change the rule.")) });
  const run = useMutation({
    mutationFn: (id: string) => discoveryApi.runRule(id),
    onSuccess: (r) => {
      toast[r.quota_full ? "info" : "success"](ruleResultText(r));
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t run the rule.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!name.trim()) found.name = "Give it a name.";
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) found.limit_per_week = "From 1 to 100.";
    if (kind === "genres" && !genres.trim()) found.genres = "Choose at least one genre.";
    if (kind === "creator_catalogs" && !catalogs.trim()) found.catalogs = "Add at least one authorized catalog.";
    setErrors(found);
    if (Object.keys(found).length === 0) create.mutate();
  };
  const items = rules.data?.items ?? [];
  return (
    <SettingsSection title="Automatic acquisition rules" description="Run daily for people who turned on automatic acquisition and may request downloads, within each rule’s weekly limit. Creator catalog rules acquire for the administrator who made them. Authorized sources, approvals, the storage quota and duplicate checks always apply.">
      {rules.isPending ? (
        <Skeleton className="h-16" />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No rules yet.</p>
      ) : (
        <ul className="grid gap-2" data-testid="acquisition-rules">
          {items.map((r) => (
            <li key={r.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl border p-3 text-sm" data-testid="acquisition-rule">
              <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
                <span className="truncate font-medium">{r.name}</span>
                <span className="text-xs text-muted-foreground">
                  {RULE_KINDS.find((k) => k.value === r.kind)?.label ?? r.kind} · {r.config.limit_per_week ?? 10} a week
                  {r.config.genres?.length ? ` · ${r.config.genres.join(", ")}` : ""}
                  {r.config.catalogs?.length ? ` · ${r.config.catalogs.length === 1 ? "1 catalog" : `${r.config.catalogs.length} catalogs`}` : ""}
                  {r.last_run_at ? ` · last run ${formatDateTime(r.last_run_at)}: ${r.last_result.requested ?? 0} requested` : " · not run yet"}
                </span>
              </div>
              <Switch checked={r.enabled} onCheckedChange={(v) => toggle.mutate({ id: r.id, enabled: v })} aria-label={`${r.name} on`} />
              <Button size="sm" variant="outline" onClick={() => run.mutate(r.id)} disabled={run.isPending}>
                <Play aria-hidden /> Run now
              </Button>
              <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Delete ${r.name}`} onClick={() => setDeleting({ id: r.id, name: r.name })}>
                <Trash2 aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={submit} noValidate className="grid gap-3 rounded-xl border bg-background/40 p-3 sm:grid-cols-2" data-testid="acquisition-rule-form">
        <FormField label="Name" error={errors.name}>
          {(c) => <Input {...c} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
        </FormField>
        <FormField label="What it acquires">{(c) => <SelectField {...c} value={kind} onValueChange={(v) => setKind(v as AcquisitionRuleKind)} options={RULE_KINDS} />}</FormField>
        <FormField label="Per person per week" hint="From 1 to 100." error={errors.limit_per_week}>
          {(c) => <NumberInput {...c} className="max-w-32" value={limit} onValueChange={setLimit} />}
        </FormField>
        <FormField label="Minimum score" hint="0 to 1; higher is stricter." error={errors.min_score}>
          {(c) => <NumberInput {...c} className="max-w-32" value={minScore} onValueChange={setMinScore} />}
        </FormField>
        {kind === "genres" && (
          <FormField label="Genres" hint="Separate several with commas." error={errors.genres} className="sm:col-span-2">
            {(c) => <Input {...c} value={genres} onChange={(e) => setGenres(e.target.value)} />}
          </FormField>
        )}
        {kind === "creator_catalogs" && (
          <FormField
            label="Catalogs"
            hint="One link per line: a Jamendo artist, an Internet Archive item or a SoundCloud user you authorized under Settings → Acquisition. Their newest tracks are acquired first."
            error={errors.catalogs}
            className="sm:col-span-2"
          >
            {(c) => <Textarea {...c} rows={3} value={catalogs} onChange={(e) => setCatalogs(e.target.value)} placeholder="https://www.jamendo.com/artist/…" />}
          </FormField>
        )}
        <div className="sm:col-span-2">
          <Button type="submit" variant="outline" disabled={create.isPending}>
            <Plus aria-hidden /> Add rule
          </Button>
        </div>
      </form>
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.name ?? ""}”?`}
        description="Nothing it requested is removed."
        confirmLabel="Delete rule"
        destructive
        onConfirm={async () => {
          if (deleting) await discoveryApi.deleteRule(deleting.id);
          refresh();
        }}
      />
    </SettingsSection>
  );
}

/** Settings → Discovery. */
export function DiscoverySettingsPage() {
  const user = useCurrentUser();
  const prefs = useQuery({ queryKey: PREFS_KEY, queryFn: discoveryApi.preferences });
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Discovery" description="New music from services, missing originals of versions you play, artists you follow and what you’ve told Discover." />
      {prefs.isPending ? (
        <Skeleton className="h-64" />
      ) : prefs.isError ? (
        <ErrorState error={prefs.error} title="Couldn’t load your discovery preferences" onRetry={() => void prefs.refetch()} />
      ) : (
        <PreferencesForm key={JSON.stringify(prefs.data)} initial={prefs.data} />
      )}
      {hasPermission(user, "library.stream") && <Following />}
      {hasPermission(user, "library.stream") && <FeedbackList />}
      {hasPermission(user, "acquisition.manage") && <ServerSettings />}
      {hasPermission(user, "acquisition.manage") && <AcquisitionRules />}
    </div>
  );
}
