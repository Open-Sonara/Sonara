"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Plus, SlidersHorizontal } from "lucide-react";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ListTextarea, NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { RevisionsLink } from "@/components/vault/recovery/revisions-link";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { collectionKeys } from "@/lib/collections/api";
import { canManageCollections } from "@/lib/collections/labels";
import {
  CHOOSABLE_MODES,
  cleanSettings,
  downloadProfileFile,
  eventsWithOff,
  monitoringApi,
  monitoringKeys,
  parseProfileJson,
  PREFERRED_EDITION_LABELS,
  type PreferredEdition,
  type Profile,
  profileFieldErrors,
  type ProfileImportResult,
  type ProfileLimits,
  type ProfileOptions,
  profileProblems,
  profilesApi,
  type ProfileSettings,
  profileSummary,
  reviewLine,
  type Tri,
  usedByText,
} from "@/lib/collections/monitoring";
import { QualityProfileSelect } from "@/components/quality/automation/quality-profile-select";
import { WatchProfileFields } from "@/components/watch/automation/watch-profile-fields";
import { NOTIFY_EVENT_LABELS } from "@/lib/watch/notify";
import type { WatchNotifyEvent } from "@/lib/watch/types";
import { AcquisitionSelect, CheckboxGroup, LabelledSelect, ModeSelect, RELEASE_TYPE_OPTIONS, TriSelect } from "./monitoring-fields";
import { SectionIntro } from "./section-intro";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

export const DELETE_PROFILE_PROMISE = "Artists and collections that use it keep monitoring with inherited settings. No music is touched.";
/** Phase 36 (QD6): verified lossless is Sonara Quality's analysis; different masterings are never merged. */
export const QUALITY_VERIFIED = "Counts a lossless file as lossless only once Sonara Quality’s analysis verified it (not a converted lossy file). Different masterings are always kept apart.";

function Group({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <fieldset className="grid min-w-0 gap-4 rounded-xl border p-4">
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      {description && <p className="-mt-2 text-[0.8rem] text-muted-foreground text-pretty">{description}</p>}
      {children}
    </fieldset>
  );
}

function OptionalNumber({ label, value, onChange, error, hint, suffix }: { label: string; value: number | null | undefined; onChange: (v: number | undefined) => void; error?: string; hint?: ReactNode; suffix?: string }) {
  return (
    <FormField label={label} optional error={error} hint={hint}>
      {(control) => <NumberInput {...control} value={value ?? null} onValueChange={(v) => onChange(Number.isNaN(v) ? undefined : v)} suffix={suffix} />}
    </FormField>
  );
}

export type FormState = { name: string; description: string; scope: "personal" | "system"; settings: ProfileSettings };

/** The profile editor: every setting is optional ("not set" lets the next level decide). `onDone(null)`: cancelled. */
export function ProfileForm({ initial, mode, options, onDone, profileId }: { initial: FormState; mode: "create" | "edit"; options: ProfileOptions | null; onDone: (saved: Profile | null) => void; profileId?: string }) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [form, setForm] = useState<FormState>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const s = form.settings;
  const limits: ProfileLimits | null = options?.limits ?? null;
  const set = (patch: Partial<ProfileSettings>) => setForm((f) => ({ ...f, settings: { ...f.settings, ...patch } }));
  const setIn = <K extends "quality" | "storage" | "exclusions">(key: K, patch: Record<string, unknown>) =>
    setForm((f) => ({ ...f, settings: { ...f.settings, [key]: { ...((f.settings[key] as object | null | undefined) ?? {}), ...patch } } }));
  const save = useMutation({
    mutationFn: () => {
      const settings = cleanSettings(form.settings);
      const description = form.description.trim() || null;
      return mode === "edit" && profileId ? profilesApi.update(profileId, { name: form.name.trim(), description, settings }) : profilesApi.create({ name: form.name.trim(), description, scope: form.scope, settings });
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.profiles });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(mode === "edit" ? "Profile saved." : `Created “${saved.name}”.`);
      onDone(saved);
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(profileFieldErrors(e.fields));
      else toast.error(errorMessage(e, "Couldn’t save the profile."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = profileProblems(form.name, form.settings, limits);
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const ex = s.exclusions ?? {};
  const kept = (ex.artist_ids?.length ?? 0) + (ex.release_group_ids?.length ?? 0) + (ex.edition_ids?.length ?? 0) + (ex.rules ? 1 : 0);
  const eventsOff = Object.entries(s.events ?? {})
    .filter(([, on]) => on === false)
    .map(([k]) => k);
  // Sonara Watch's kinds live in the same `events` map (the server accepts both); each group keeps the other's.
  const watchEvents = options?.watch?.notify_events ?? [];
  const tri = (label: string, value: Tri, onChange: (v: boolean | null) => void, hint?: ReactNode) => <TriSelect label={label} value={value} onChange={onChange} hint={hint} />;
  const releaseTypesChosen = Array.isArray(s.release_types);

  return (
    <form onSubmit={submit} className="grid gap-5" noValidate data-testid="profile-form">
      <DialogHeader>
        <DialogTitle>{mode === "edit" ? "Edit profile" : "New profile"}</DialogTitle>
        <DialogDescription>A profile is a set of monitoring choices you apply to artists, releases, collections or your whole library. Anything you leave unset is inherited.</DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} maxLength={100} autoComplete="off" data-testid="profile-name" />}
      </FormField>
      <FormField label="Description" optional>
        {(control) => <Textarea {...control} value={form.description} onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))} maxLength={2000} rows={2} />}
      </FormField>
      {mode === "create" && canManageCollections(user) && (
        <fieldset className="grid gap-2">
          <legend className="pb-1 text-sm font-medium">Who can use it</legend>
          <RadioGroup value={form.scope} onValueChange={(v) => setForm((f) => ({ ...f, scope: v as FormState["scope"] }))} className="grid gap-2 sm:grid-cols-2">
            {(["personal", "system"] as const).map((scope) => (
              <div key={scope} className="flex items-center gap-2 rounded-lg border p-3">
                <RadioGroupItem id={`profile-scope-${scope}`} value={scope} />
                <Label htmlFor={`profile-scope-${scope}`}>{scope === "personal" ? "Only me" : "Everyone on this server"}</Label>
              </div>
            ))}
          </RadioGroup>
        </fieldset>
      )}

      <Group title="Monitoring">
        <ModeSelect value={s.mode ?? null} onChange={(v) => set({ mode: v ?? undefined })} modes={CHOOSABLE_MODES} inheritLabel="Not set (inherited)" testId="profile-mode" />
        <div className="grid gap-4 sm:grid-cols-2">
          {tri("Existing discography", s.existing, (v) => set({ existing: v ?? undefined }))}
          {tri("Future releases", s.future, (v) => set({ future: v ?? undefined }))}
          {tri("Alternative recordings", s.alternatives, (v) => set({ alternatives: v ?? undefined }))}
          {tri("Music videos", s.videos, (v) => set({ videos: v ?? undefined }))}
        </div>
        <div className="rounded-lg border px-3">
          <SwitchRow title="Choose the release types" description="Off: the release types are inherited." control={(c) => <Switch {...c} checked={releaseTypesChosen} onCheckedChange={(on) => set({ release_types: on ? ["album"] : undefined })} />} />
        </div>
        {releaseTypesChosen && <CheckboxGroup legend="Release types to monitor" options={RELEASE_TYPE_OPTIONS} value={s.release_types ?? []} onChange={(v) => set({ release_types: v })} />}
        <CheckboxGroup legend="Release types to leave out" options={RELEASE_TYPE_OPTIONS} value={s.excluded_release_types ?? []} onChange={(v) => set({ excluded_release_types: v.length ? v : undefined })} />
      </Group>

      <Group title="Versions and editions">
        {options && options.versions.length > 0 && (
          <CheckboxGroup legend="Versions to include" hint="Covers, nightcore and other versions this profile monitors as well." options={options.versions.map((v) => ({ value: v.slug, label: v.name }))} value={s.versions ?? []} onChange={(v) => set({ versions: v.length ? v : undefined })} />
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          {tri("Missing originals", s.include_missing_originals, (v) => set({ include_missing_originals: v ?? undefined }), "The originals of versions you have.")}
          <OptionalNumber label="Versions per composition" value={s.max_versions_per_composition} onChange={(v) => set({ max_versions_per_composition: v })} error={errors.max_versions_per_composition} hint={limits ? `At most ${limits.max_versions_per_composition} on this server.` : undefined} />
          {tri("Bonus tracks", s.include_bonus_tracks, (v) => set({ include_bonus_tracks: v ?? undefined }))}
          {tri("Deluxe editions", s.include_deluxe_editions, (v) => set({ include_deluxe_editions: v ?? undefined }))}
          <LabelledSelect label="Preferred edition">
            {({ id }) => (
              <Select value={s.preferred_edition ?? "inherit"} onValueChange={(v) => set({ preferred_edition: v === "inherit" ? undefined : (v as PreferredEdition) })}>
                <SelectTrigger id={id} className="w-full min-w-0">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="inherit">Not set (inherited)</SelectItem>
                  {((options?.preferred_editions ?? Object.keys(PREFERRED_EDITION_LABELS)) as PreferredEdition[]).map((e) => (
                    <SelectItem key={e} value={e}>
                      {PREFERRED_EDITION_LABELS[e] ?? e}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </LabelledSelect>
          <FormField label="Preferred language" optional error={errors.preferred_language} hint="A language code such as en or ja.">
            {(control) => <Input {...control} value={s.preferred_language ?? ""} onChange={(e) => set({ preferred_language: e.target.value.trim() || undefined })} maxLength={8} autoComplete="off" />}
          </FormField>
        </div>
      </Group>

      <Group title="Quality">
        <div className="grid gap-4 sm:grid-cols-2">
          {tri("Lossless only", s.quality?.lossless, (v) => setIn("quality", { lossless: v ?? undefined }))}
          <OptionalNumber label="Lowest bitrate" value={s.quality?.min_bitrate_kbps} onChange={(v) => setIn("quality", { min_bitrate_kbps: v })} error={errors.min_bitrate_kbps} suffix="kbps" />
          {tri("Prefer verified lossless recordings", s.quality?.prefer_verified, (v) => setIn("quality", { prefer_verified: v ?? undefined }), QUALITY_VERIFIED)}
          <QualityProfileSelect
            profileId={s.quality?.profile_id}
            profileKey={s.quality?.profile_key}
            onChange={(v) => setIn("quality", { profile_id: v.profile_id, profile_key: v.profile_key, preserve_masterings: undefined })}
          />
        </div>
      </Group>

      <Group title="Acquisition and limits" description="What happens to missing recordings. The server’s limits and your permissions always apply, so a profile can’t go beyond them.">
        <div className="grid gap-4 sm:grid-cols-2">
          <AcquisitionSelect value={s.acquisition_mode ?? null} onChange={(v) => set({ acquisition_mode: v ?? undefined })} inheritLabel="Not set (inherited)" />
          <OptionalNumber label="Acquisitions a week" value={s.max_acquisitions_per_week} onChange={(v) => set({ max_acquisitions_per_week: v })} error={errors.max_acquisitions_per_week} hint={limits ? `At most ${limits.max_acquisitions_per_week} on this server.` : undefined} />
          <OptionalNumber label="Storage for acquisitions" value={s.max_storage_gb} onChange={(v) => set({ max_storage_gb: v })} error={errors.max_storage_gb} suffix="GB" hint={limits && limits.max_storage_gb > 0 ? `At most ${limits.max_storage_gb} GB on this server.` : undefined} />
          <OptionalNumber label="Lowest match confidence" value={s.min_confidence} onChange={(v) => set({ min_confidence: v })} error={errors.min_confidence} hint={`From ${Math.max(0.5, limits?.min_confidence ?? 0.5)} to 1.`} />
          <OptionalNumber label="Check the catalog every" value={s.refresh_interval_hours} onChange={(v) => set({ refresh_interval_hours: v })} error={errors.refresh_interval_hours} suffix="hours" hint={limits ? `Not more often than every ${limits.refresh_interval_hours} hours on this server.` : undefined} />
        </div>
      </Group>

      <Group title="Storage" description="Uses Sonara Storage and its replication policies; locations are chosen on this server, never stored in a shared profile.">
        <div className="grid gap-4 sm:grid-cols-2">
          {tri("Keep the original file here", s.storage?.keep_local_original, (v) => setIn("storage", { keep_local_original: v ?? undefined }))}
          {tri("Replicate", s.storage?.replicate, (v) => setIn("storage", { replicate: v ?? undefined }))}
          {tri("Streaming versions for the cloud", s.storage?.cloud_variants, (v) => setIn("storage", { cloud_variants: v ?? undefined }))}
          {tri("Prefer efficient formats", s.storage?.prefer_efficient_formats, (v) => setIn("storage", { prefer_efficient_formats: v ?? undefined }))}
          {tri("Avoid duplicate files", s.storage?.avoid_duplicates, (v) => setIn("storage", { avoid_duplicates: v ?? undefined }))}
        </div>
      </Group>

      <Group title="Notifications">
        {tri("Notify about new releases", s.notify, (v) => set({ notify: v ?? undefined }))}
        {options && options.events.length > 0 && (
          <CheckboxGroup
            legend="Notify about"
            options={options.events.map((e) => ({ value: e.key, label: e.label }))}
            value={options.events.map((e) => e.key).filter((k) => !eventsOff.includes(k))}
            onChange={(on) =>
              set({
                events: eventsWithOff(
                  s.events,
                  options.events.map((e) => e.key),
                  on,
                ),
              })
            }
            columns="sm:grid-cols-2"
          />
        )}
        {watchEvents.length > 0 && (
          <CheckboxGroup
            legend="Sonara Watch notifies about"
            hint="Unchecked: never for what this profile applies to. Each person’s own Watch notification choices still apply."
            options={watchEvents.map((k) => ({ value: k, label: NOTIFY_EVENT_LABELS[k as WatchNotifyEvent]?.label ?? k }))}
            value={watchEvents.filter((k) => !eventsOff.includes(k))}
            onChange={(on) => set({ events: eventsWithOff(s.events, watchEvents, on) })}
            columns="sm:grid-cols-2"
            testId="profile-watch-events"
          />
        )}
      </Group>

      <WatchProfileFields settings={s} set={set} options={options?.watch} errors={errors} />

      <Group title="Exclusions" description="What never counts as missing. Excluded recordings leave the completion percentage instead of lowering it.">
        {options && options.presets.length > 0 && <CheckboxGroup legend="Leave out" options={options.presets.map((p) => ({ value: p.key, label: p.label }))} value={ex.presets ?? []} onChange={(v) => setIn("exclusions", { presets: v })} testId="profile-presets" />}
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Genres to leave out" optional hint="One per line.">
            {(control) => <ListTextarea {...control} value={ex.genres ?? []} onValueChange={(v) => setIn("exclusions", { genres: v })} rows={3} />}
          </FormField>
          <FormField label="Tags to leave out" optional hint="One per line.">
            {(control) => <ListTextarea {...control} value={ex.tags ?? []} onValueChange={(v) => setIn("exclusions", { tags: v })} rows={3} />}
          </FormField>
        </div>
        {kept > 0 && <p className="text-[0.8rem] text-muted-foreground">This profile also leaves out particular artists, releases or rules set through the API; they’re kept as they are.</p>}
      </Group>

      <DialogFooter>
        <Button type="button" variant="outline" onClick={() => onDone(null)} disabled={save.isPending}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending} data-testid="profile-save">
          {save.isPending ? "Saving…" : mode === "edit" ? "Save" : "Create profile"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function ProfileFormDialog({ open, onOpenChange, profile, duplicate, options }: { open: boolean; onOpenChange: (o: boolean) => void; profile: Profile | null; duplicate: boolean; options: ProfileOptions | null }) {
  const initial: FormState = profile
    ? { name: duplicate ? `${profile.name} (copy)`.slice(0, 100) : profile.name, description: profile.description ?? "", scope: duplicate ? "personal" : profile.scope, settings: JSON.parse(JSON.stringify(profile.settings ?? {})) as ProfileSettings }
    : { name: "", description: "", scope: "personal", settings: {} };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="profile-dialog">
        {open && <ProfileForm initial={initial} mode={profile && !duplicate ? "edit" : "create"} profileId={profile && !duplicate ? profile.id : undefined} options={options} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function ReviewList({ title, items }: { title: string; items: unknown[] }) {
  if (!items.length) return null;
  return (
    <section className="grid gap-1">
      <h3 className="text-sm font-medium">{title}</h3>
      <ul className="list-disc pl-5 text-sm text-muted-foreground">
        {items.map((item, i) => (
          <li key={i}>{reviewLine(item)}</li>
        ))}
      </ul>
    </section>
  );
}

export function ImportProfileDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const fileId = useId();
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<ProfileImportResult | null>(null);
  const importing = useMutation({
    mutationFn: (content: unknown) => profilesApi.import(content, name.trim() || null),
    onSuccess: (r) => {
      setResult(r);
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.profiles });
      toast.success(`Imported “${r.profile.name}”. Review it before you use it.`);
    },
    onError: (e) => setProblem(errorMessage(e, "Couldn’t import the profile.")),
  });
  const close = (next: boolean) => {
    if (importing.isPending) return;
    if (!next) {
      setText("");
      setName("");
      setProblem(null);
      setResult(null);
    }
    onOpenChange(next);
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setProblem(null);
    try {
      importing.mutate(parseProfileJson(text));
    } catch (e) {
      setProblem((e as Error).message);
    }
  };
  const pick = async (file: File | undefined) => {
    setProblem(null);
    if (file) setText(await file.text());
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="profile-import-dialog">
        <DialogHeader>
          <DialogTitle>{result ? `Review “${result.profile.name}”` : "Import a profile"}</DialogTitle>
          <DialogDescription>{result ? "It was imported for you to review. Here’s what Sonara changed." : "Imported profiles arrive with automatic acquisition off and wait for your review."}</DialogDescription>
        </DialogHeader>
        {result ? (
          <div className="grid gap-3" data-testid="profile-import-review">
            <ReviewList title="Turned off" items={result.review.turned_off} />
            <ReviewList title="Removed (settings of another server)" items={result.review.stripped} />
            <ReviewList title="Lowered to this server’s limits" items={result.review.limited} />
            <ReviewList title="Ignored (unknown to this server)" items={result.review.ignored} />
            {!result.review.turned_off.length && !result.review.stripped.length && !result.review.limited.length && !result.review.ignored.length && <p className="text-sm text-muted-foreground">Nothing had to change.</p>}
            <p className="text-sm">Check its settings, then choose Mark reviewed on the profile before you apply it.</p>
            <DialogFooter>
              <Button onClick={() => close(false)}>Done</Button>
            </DialogFooter>
          </div>
        ) : (
          <form onSubmit={submit} className="grid gap-4" noValidate>
            <div className="grid gap-1.5">
              <Label htmlFor={fileId}>Profile file</Label>
              <Input id={fileId} type="file" accept=".json,application/json" onChange={(e) => void pick(e.target.files?.[0])} data-testid="profile-import-file" />
            </div>
            <FormField label="Or paste it" error={problem}>
              {(control) => <Textarea {...control} value={text} onChange={(e) => setText(e.target.value)} rows={6} className="font-mono text-xs" data-testid="profile-import-text" />}
            </FormField>
            <FormField label="Name" optional hint="Leave empty to keep the file’s name.">
              {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoComplete="off" />}
            </FormField>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => close(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={importing.isPending} data-testid="profile-import-submit">
                {importing.isPending ? "Importing…" : "Import"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function ProfileRow({ profile, isDefault, onEdit, onDuplicate, onDelete }: { profile: Profile; isDefault: boolean; onEdit: () => void; onDuplicate: () => void; onDelete: () => void }) {
  const queryClient = useQueryClient();
  const exporting = useMutation({
    mutationFn: () => profilesApi.export(profile.id),
    onSuccess: (file) => downloadProfileFile(file),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t export the profile.")),
  });
  const useAsDefault = useMutation({
    mutationFn: () => profilesApi.apply(profile.id, { library: true }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.preferences });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(`${profile.name} is now your library default.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make it your library default.")),
  });
  const review = useMutation({
    mutationFn: () => profilesApi.update(profile.id, { reviewed: true }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.profiles });
      toast.success(`${profile.name} is ready to use.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t mark it reviewed.")),
  });
  const btn = "h-8";
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="profile-row">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{profile.name}</p>
        {profile.official && <ToneBadge tone="good">Official</ToneBadge>}
        {profile.scope === "system" && !profile.official && <ToneBadge tone="neutral">For everyone</ToneBadge>}
        {profile.needs_review && <ToneBadge tone="warning">Needs review</ToneBadge>}
        {isDefault && <ToneBadge tone="neutral">Your library default</ToneBadge>}
      </div>
      {profile.description && <p className="text-sm text-muted-foreground text-pretty">{profile.description}</p>}
      <p className="text-xs text-muted-foreground">
        {profileSummary(profile.settings)} · {usedByText(profile.used_by)}
      </p>
      <div className="flex flex-wrap gap-2">
        {profile.editable && (
          <Button variant="outline" size="sm" className={btn} aria-label={`Edit ${profile.name}`} onClick={onEdit}>
            Edit
          </Button>
        )}
        <Button variant="outline" size="sm" className={btn} aria-label={`Duplicate ${profile.name}`} onClick={onDuplicate}>
          Duplicate
        </Button>
        <Button variant="outline" size="sm" className={btn} aria-label={`Export ${profile.name}`} onClick={() => exporting.mutate()} disabled={exporting.isPending}>
          Export
        </Button>
        {profile.needs_review && profile.editable && (
          <Button variant="outline" size="sm" className={btn} aria-label={`Mark reviewed: ${profile.name}`} onClick={() => review.mutate()} disabled={review.isPending}>
            Mark reviewed
          </Button>
        )}
        {!profile.needs_review && !isDefault && (
          <Button variant="outline" size="sm" className={btn} aria-label={`Use as my library default: ${profile.name}`} onClick={() => useAsDefault.mutate()} disabled={useAsDefault.isPending}>
            Use as my library default
          </Button>
        )}
        {profile.editable && !profile.official && (
          <Button variant="outline" size="sm" className={btn} aria-label={`Delete ${profile.name}`} onClick={onDelete}>
            Delete
          </Button>
        )}
        {profile.editable && <RevisionsLink entityType="collection_profile" entityId={profile.id} what={`“${profile.name}”`} variant="outline" className={btn} />}
      </div>
    </li>
  );
}

/** `/collections/profiles`: official, shared and your own monitoring profiles. */
export function CollectionProfiles() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const list = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list });
  const options = useQuery({ queryKey: monitoringKeys.profileOptions, queryFn: profilesApi.options, staleTime: 5 * 60_000 });
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences, retry: false });
  const [editing, setEditing] = useState<{ profile: Profile | null; duplicate: boolean } | null>(null);
  const [deleting, setDeleting] = useState<Profile | null>(null);
  const [importing, setImporting] = useState(false);
  const remove = useMutation({
    mutationFn: (p: Profile) => profilesApi.remove(p.id),
    onSuccess: (_, p) => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.profiles });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(`Deleted ${p.name}.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the profile.")),
  });
  const items = list.data?.items ?? [];
  const actions = (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" onClick={() => setImporting(true)} data-testid="profile-import">
        <FileUp aria-hidden /> Import
      </Button>
      <Button onClick={() => setEditing({ profile: null, duplicate: false })} data-testid="profile-new">
        <Plus aria-hidden /> New profile
      </Button>
    </div>
  );
  return (
    <div className="grid min-w-0 gap-4" data-testid="profiles-page">
      <SectionIntro
        title="Collection profiles"
        description={`Reusable monitoring choices. Apply one to an artist or release from its page, or make it your library default.${canManageCollections(user) ? " Profiles for everyone are managed by people who manage collections." : ""}`}
        extra={actions}
      />
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load profiles" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={SlidersHorizontal} title="No profiles yet" description="Create a profile to reuse the same monitoring choices for several artists or releases." action={actions} />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Collection profiles">
          {items.map((p) => (
            <ProfileRow
              key={p.id}
              profile={p}
              isDefault={prefs.data?.default_profile_id === p.id}
              onEdit={() => setEditing({ profile: p, duplicate: false })}
              onDuplicate={() => setEditing({ profile: p, duplicate: true })}
              onDelete={() => setDeleting(p)}
            />
          ))}
        </ul>
      )}
      <ProfileFormDialog open={editing !== null} onOpenChange={(o) => !o && setEditing(null)} profile={editing?.profile ?? null} duplicate={editing?.duplicate ?? false} options={options.data ?? null} />
      <ImportProfileDialog open={importing} onOpenChange={setImporting} />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.name ?? "this profile"}?`}
        description={
          <>
            {DELETE_PROFILE_PROMISE}
            <RecycleBinNote />
          </>
        }
        confirmLabel="Delete profile"
        destructive
        onConfirm={() => (deleting ? remove.mutateAsync(deleting) : undefined)}
      />
    </div>
  );
}
