"use client";

/**
 * Sonara Quality (Phase 36), QP: the quality profile editor (a dialog). Officials open read-only with Copy to edit;
 * a personal profile needs Use quality, one everyone shares needs Manage quality (the server checks both).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  AUTHENTICITY_LABELS,
  type AuthenticityMinimum,
  cleanSettings,
  FALLBACK_MODE_LABELS,
  FALLBACK_MODES,
  type FallbackMode,
  INTEGRITY_LABELS,
  type IntegrityMinimum,
  MONITORING_POLICIES,
  MONITORING_POLICY_LABELS,
  type MonitoringPolicy,
  type ProfileOptions,
  profileFieldErrors,
  type QualityProfile,
  qualityProfileKeys,
  qualityProfilesApi,
  type QualityProfileSettings,
  REPLACEMENT_LABELS,
  REPLACEMENTS,
  type Replacement,
  settingsProblems,
  TIER_KIND_LABELS,
} from "@/lib/quality/profiles";
import { qualityKeys } from "@/lib/quality/api";
import { RevisionsLink } from "@/components/vault/recovery/revisions-link";
import { ProfilePreview } from "./profile-preview";
import { TierEditor } from "./tier-editor";

const KINDS = "__kinds";
const FIRST_PREFERRED = "__first";
const SERVER_DEFAULT = "__server";

const RETENTION_LABELS: Record<string, string> = {
  "7d": "7 days",
  "30d": "30 days",
  "90d": "90 days",
  "1y": "1 year",
  indefinite: "Keep indefinitely",
  keep_latest: "Keep the latest only",
  keep_versions: "Keep a number of versions",
  preserve_originals: "Preserve originals",
  custom: "A number of days",
};

const MASTERING_LABELS: Record<QualityProfileSettings["mastering"]["preference"], string> = {
  keep_current: "Keep the current mastering",
  original: "Prefer the original mastering",
  remastered: "Prefer a remaster",
  any: "Any mastering",
};

/** What each monitoring policy does (QU's monitoring pass), told plainly where Sonara can only partly tell. */
export function monitoringPolicyHint(policy: MonitoringPolicy, minTierSteps: number): string {
  const tiers = minTierSteps === 1 ? "one tier" : `${minTierSteps} tiers`;
  switch (policy) {
    case "until_preferred":
      return "Searches until a recording reaches the desired tier.";
    case "stop_on_acceptable":
      return "Stops once a recording reaches an acceptable or preferred tier.";
    case "preferred_mastering":
      return "At the desired tier, goes on while the current file is known to be another mastering than the pinned one or the preference below. Sonara can tell an original from a remaster only by titles, release editions and release years; when it can’t tell, it stops at the desired tier.";
    case "significant_only":
      return `Offers only candidates at least ${tiers} better (“Tiers better, at least”) or that replace a damaged or suspected file. Same-tier gains, such as a higher bitrate in the same format, are set aside.`;
    case "never":
      return "Sonara doesn’t watch these recordings on its own, not even temporary fallbacks. A person can still ask for one recording.";
  }
}

/** What each mastering preference does to upgrade candidates, and what Sonara can't know. */
export const MASTERING_HINTS: Record<QualityProfileSettings["mastering"]["preference"], string> = {
  keep_current: "Upgrades must match the current (or pinned) mastering. Another mastering waits for a person.",
  original:
    "Sonara knows a remaster only by its title, release edition or release years, so a candidate without a marker may be either. A known remaster is set aside while the current file is known to be the original; anything else in doubt goes to a person.",
  remastered:
    "Sonara knows a remaster only by its title, release edition or release years. A known remaster is offered for a person to approve (keep both is offered); a known original is set aside while the current file is known to be a remaster.",
  any: "No mastering is preferred. Another mastering still waits for a person’s approval.",
};

function Group({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <fieldset className="grid min-w-0 gap-4 rounded-xl border p-4">
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      {description && <p className="-mt-2 text-[0.8rem] text-muted-foreground text-pretty">{description}</p>}
      {children}
    </fieldset>
  );
}

export interface EditorTarget {
  /** The profile to edit or view; null: a new one. */
  profile: QualityProfile | null;
}

/** The profile editor's form. `onDone(null)`: closed without saving. */
function ProfileForm({ profile, defaults, options, onDone, onCopy }: { profile: QualityProfile | null; defaults: QualityProfileSettings; options: ProfileOptions; onDone: (saved: QualityProfile | null) => void; onCopy: (profile: QualityProfile) => void }) {
  const queryClient = useQueryClient();
  const readOnly = profile !== null && !profile.editable;
  const [name, setName] = useState(profile?.name ?? "");
  const [description, setDescription] = useState(profile?.description ?? "");
  const [scope, setScope] = useState<"personal" | "system">(profile?.scope ?? "personal");
  const [settings, setSettings] = useState<QualityProfileSettings>(profile?.settings ?? defaults);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const s = settings;
  const usable = s.tiers.filter((t) => t.kind !== "rejected" && t.key);
  const tierOptions = usable.map((t) => ({ value: t.key, label: `${t.label || t.key} (${TIER_KIND_LABELS[t.kind].toLowerCase()})` }));
  const set = <K extends keyof QualityProfileSettings>(key: K, patch: Partial<QualityProfileSettings[K]>) =>
    setSettings((prev) => ({ ...prev, [key]: { ...(prev[key] as object), ...patch } }));

  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim() || null, settings: cleanSettings(settings) };
      return profile ? qualityProfilesApi.update(profile.id, body) : qualityProfilesApi.create({ ...body, scope });
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
      toast.success(profile ? `Saved “${saved.name}”. Recordings it applies to are reclassified in the background.` : `Created “${saved.name}”.`);
      onDone(saved);
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) {
        setErrors(profileFieldErrors(e.fields));
        toast.error("Some settings need attention.");
      } else toast.error(errorMessage(e, "Couldn’t save the profile."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (readOnly) return;
    const found = settingsProblems(cleanSettings(settings), options.codecs);
    if (!name.trim()) found.name = "Enter a name.";
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate();
    else toast.error("Some settings need attention.");
  };

  const title = readOnly ? profile.name : profile ? "Edit quality profile" : "New quality profile";
  return (
    <form onSubmit={submit} className="grid gap-5" noValidate data-testid="quality-profile-form">
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>
          {readOnly
            ? profile.official
              ? "An official profile. It can’t be changed; copy it to make your own version."
              : "You can’t change this profile."
            : "Tiers say which files are good enough; the rest says what Sonara may do about the others. Nothing here downloads or replaces audio by itself."}
        </DialogDescription>
      </DialogHeader>
      <fieldset disabled={readOnly || save.isPending} className="grid min-w-0 gap-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Name" error={errors.name}>
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoComplete="off" data-testid="quality-profile-name" />}
          </FormField>
          {!profile && options.can_manage ? (
            <fieldset className="grid gap-1.5">
              <legend className="pb-1 text-sm font-medium">Who it’s for</legend>
              <RadioGroup value={scope} onValueChange={(v) => setScope(v as "personal" | "system")} className="grid gap-2 sm:grid-cols-2">
                {(["personal", "system"] as const).map((v) => (
                  <div key={v} className="flex items-center gap-2 rounded-lg border px-3 py-2">
                    <RadioGroupItem id={`quality-scope-${v}`} value={v} />
                    <Label htmlFor={`quality-scope-${v}`} className="font-normal">
                      {v === "personal" ? "Only me" : "Everyone (can be assigned)"}
                    </Label>
                  </div>
                ))}
              </RadioGroup>
            </fieldset>
          ) : (
            <div />
          )}
        </div>
        <FormField label="Description" optional>
          {(control) => <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={1000} rows={2} />}
        </FormField>
        {!profile && scope === "personal" && (
          <p className="-mt-2 text-[0.8rem] text-muted-foreground">A personal profile changes only how compliance looks to you. Files everyone shares follow the profiles assigned by quality managers.</p>
        )}

        <Group title="Tiers">
          <TierEditor settings={s} onChange={setSettings} codecs={options.codecs} errors={errors} maxTiers={options.max_tiers} maxRules={options.max_rules} />
        </Group>

        <Group title="Minimum and fallbacks" description="What counts when nothing reaches the preferred tiers.">
          <FormField label="Fallback mode" error={errors["fallback.mode"]} hint={FALLBACK_MODE_LABELS[s.fallback.mode].description}>
            {(control) => (
              <SelectField<FallbackMode>
                {...control}
                value={s.fallback.mode}
                onValueChange={(mode) => set("fallback", { mode })}
                options={FALLBACK_MODES.map((m) => ({ value: m, label: FALLBACK_MODE_LABELS[m].label }))}
                data-testid="quality-fallback-mode"
              />
            )}
          </FormField>
          <FormField label="Minimum tier" error={errors["fallback.minimum_tier"]} hint="Anything below it is below the minimum, whatever its kind.">
            {(control) => (
              <SelectField
                {...control}
                value={s.fallback.minimum_tier ?? KINDS}
                onValueChange={(v) => set("fallback", { minimum_tier: v === KINDS ? null : v })}
                options={[{ value: KINDS, label: "Decided by the fallback mode" }, ...tierOptions]}
              />
            )}
          </FormField>
        </Group>

        <Group title="Desired tier and upgrades" description="Searching for upgrades also needs an administrator to turn on monitoring in Quality settings, and the acquisition permissions.">
          <FormField label="Desired tier" error={errors["monitoring.target_tier"]} hint="Reaching it stops upgrade searches for a recording.">
            {(control) => (
              <SelectField
                {...control}
                value={s.monitoring.target_tier ?? FIRST_PREFERRED}
                onValueChange={(v) => set("monitoring", { target_tier: v === FIRST_PREFERRED ? null : v })}
                options={[{ value: FIRST_PREFERRED, label: "The first preferred tier" }, ...tierOptions]}
              />
            )}
          </FormField>
          <div className="rounded-lg border px-3">
            <SwitchRow
              title="Look for upgrades"
              description={
                scope === "personal"
                  ? "A personal profile shows how recordings measure up for you; it never puts recordings on the shared quality watchlist."
                  : "Recordings this profile applies to that are below the desired tier join the quality watchlist: searched within the server’s daily budget and offered, never downloaded unless automatic upgrades are allowed. Turning it off takes them off again; requests people made stay."
              }
              control={(c) => <Switch {...c} checked={s.monitoring.enabled} onCheckedChange={(enabled) => set("monitoring", { enabled })} />}
            />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Stop looking" hint={monitoringPolicyHint(s.monitoring.policy, s.improvement.min_tier_steps)}>
              {(control) => (
                <SelectField<MonitoringPolicy>
                  {...control}
                  value={s.monitoring.policy}
                  onValueChange={(policy) => set("monitoring", { policy })}
                  options={MONITORING_POLICIES.map((p) => ({ value: p, label: MONITORING_POLICY_LABELS[p] }))}
                />
              )}
            </FormField>
            <FormField label="Searches per recording" optional error={errors["monitoring.max_attempts"]} hint="Empty: the server’s limit.">
              {(control) => <NumberInput {...control} value={s.monitoring.max_attempts} onValueChange={(v) => set("monitoring", { max_attempts: Number.isNaN(v) ? null : v })} />}
            </FormField>
          </div>
        </Group>

        <Group title="What counts as an improvement" description="A higher bitrate, sample rate or bit depth alone is never enough, and converting lossy audio to lossless never counts.">
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Tiers better, at least" error={errors["improvement.min_tier_steps"]}>
              {(control) => <NumberInput {...control} value={s.improvement.min_tier_steps} onValueChange={(v) => set("improvement", { min_tier_steps: v })} />}
            </FormField>
            <FormField label="Within one format, a bitrate higher by" optional error={errors["improvement.bitrate_step_pct"]} hint="Empty: a higher bitrate in the same tier never counts.">
              {(control) => <NumberInput {...control} value={s.improvement.bitrate_step_pct} onValueChange={(v) => set("improvement", { bitrate_step_pct: Number.isNaN(v) ? null : v })} suffix="%" />}
            </FormField>
          </div>
          <div className="divide-y rounded-lg border px-3">
            <SwitchRow
              title="A verified intact file improves on a damaged one"
              description="In the same tier, replacing a file whose check failed counts."
              control={(c) => <Switch {...c} checked={s.improvement.integrity} onCheckedChange={(integrity) => set("improvement", { integrity })} />}
            />
            <SwitchRow
              title="A file that plays directly improves on one that needs converting"
              description="In the same tier."
              control={(c) => <Switch {...c} checked={s.improvement.compatibility} onCheckedChange={(compatibility) => set("improvement", { compatibility })} />}
            />
            <SwitchRow
              title="Ask before every upgrade"
              description="Even eligible upgrades wait for a person."
              control={(c) => <Switch {...c} checked={s.improvement.require_approval} onCheckedChange={(require_approval) => set("improvement", { require_approval })} />}
            />
          </div>
        </Group>

        <Group title="Mastering" description="Another mastering is never an improvement by itself.">
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Preference" hint={MASTERING_HINTS[s.mastering.preference]}>
              {(control) => (
                <SelectField
                  {...control}
                  value={s.mastering.preference}
                  onValueChange={(preference) => set("mastering", { preference: preference as QualityProfileSettings["mastering"]["preference"] })}
                  options={Object.entries(MASTERING_LABELS).map(([value, label]) => ({ value, label }))}
                />
              )}
            </FormField>
            <FormField label="A candidate of another mastering">
              {(control) => (
                <SelectField
                  {...control}
                  value={s.mastering.cross_mastering}
                  onValueChange={(cross_mastering) => set("mastering", { cross_mastering: cross_mastering as "ask" | "never" })}
                  options={[
                    { value: "ask", label: "Ask a person" },
                    { value: "never", label: "Never offer it" },
                  ]}
                />
              )}
            </FormField>
          </div>
        </Group>

        <Group title="Integrity and authenticity" description="Unknown is never a pass: a file that hasn’t been checked is “not assessable” when these ask for a check.">
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Integrity">
              {(control) => (
                <SelectField<IntegrityMinimum>
                  {...control}
                  value={s.integrity_min}
                  onValueChange={(integrity_min) => setSettings((p) => ({ ...p, integrity_min }))}
                  options={options.integrity_minimums.map((v) => ({ value: v, label: INTEGRITY_LABELS[v] }))}
                />
              )}
            </FormField>
            <FormField label="Authenticity" hint="Analysis results are indicators, never proof.">
              {(control) => (
                <SelectField<AuthenticityMinimum>
                  {...control}
                  value={s.authenticity_min}
                  onValueChange={(authenticity_min) => setSettings((p) => ({ ...p, authenticity_min }))}
                  options={options.authenticity_minimums.map((v) => ({ value: v, label: AUTHENTICITY_LABELS[v] }))}
                />
              )}
            </FormField>
          </div>
        </Group>

        <Group title="Replacing files" description="Used when an upgrade is promoted. Empty choices follow the server’s Quality settings.">
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField
              label="The old file"
              error={errors.replacement}
              hint={!options.replace_without_backup_allowed ? "Replacing without a backup is off on this server (Quality settings)." : s.replacement === "replace_without_backup" ? "The old file is deleted once the new one is verified. It can’t be undone." : undefined}
            >
              {(control) => (
                <SelectField
                  {...control}
                  value={s.replacement ?? SERVER_DEFAULT}
                  onValueChange={(v) => setSettings((p) => ({ ...p, replacement: v === SERVER_DEFAULT ? null : (v as Replacement) }))}
                  options={[
                    { value: SERVER_DEFAULT, label: "The server default" },
                    ...REPLACEMENTS.filter((r) => r !== "replace_without_backup" || options.replace_without_backup_allowed || s.replacement === r).map((r) => ({ value: r, label: REPLACEMENT_LABELS[r] })),
                  ]}
                />
              )}
            </FormField>
            <FormField label="Keep backups" error={errors["retention.policy"]}>
              {(control) => (
                <SelectField
                  {...control}
                  value={s.retention.policy ?? SERVER_DEFAULT}
                  onValueChange={(v) => set("retention", { policy: v === SERVER_DEFAULT ? null : v })}
                  options={[{ value: SERVER_DEFAULT, label: "The server default" }, ...options.retentions.map((r) => ({ value: r, label: RETENTION_LABELS[r] ?? r }))]}
                />
              )}
            </FormField>
            {s.retention.policy === "custom" && (
              <FormField label="Days" error={errors["retention.days"]}>
                {(control) => <NumberInput {...control} value={s.retention.days} onValueChange={(v) => set("retention", { days: Number.isNaN(v) ? null : v })} suffix="days" />}
              </FormField>
            )}
            {s.retention.policy === "keep_versions" && (
              <FormField label="Versions" error={errors["retention.keep_versions"]}>
                {(control) => <NumberInput {...control} value={s.retention.keep_versions} onValueChange={(v) => set("retention", { keep_versions: Number.isNaN(v) ? null : v })} />}
              </FormField>
            )}
            <FormField label="Backup protection">
              {(control) => (
                <SelectField
                  {...control}
                  value={s.retention.protection ?? SERVER_DEFAULT}
                  onValueChange={(v) => set("retention", { protection: v === SERVER_DEFAULT ? null : (v as "protected" | "standard") })}
                  options={[
                    { value: SERVER_DEFAULT, label: "The server default" },
                    { value: "protected", label: "Protected" },
                    { value: "standard", label: "Standard" },
                  ]}
                />
              )}
            </FormField>
          </div>
        </Group>
      </fieldset>

      <ProfilePreview settings={s} disabled={save.isPending} />

      <DialogFooter>
        {profile && !readOnly && <RevisionsLink entityType="quality_profile" entityId={profile.id} what={`“${profile.name}”`} className="sm:mr-auto" />}
        <Button type="button" variant="outline" onClick={() => onDone(null)} disabled={save.isPending}>
          {readOnly ? "Close" : "Cancel"}
        </Button>
        {readOnly ? (
          <Button type="button" onClick={() => onCopy(profile)}>
            Copy to edit
          </Button>
        ) : (
          <Button type="submit" disabled={save.isPending} data-testid="quality-profile-save">
            {save.isPending ? "Saving…" : profile ? "Save" : "Create profile"}
          </Button>
        )}
      </DialogFooter>
    </form>
  );
}

export function ProfileEditorDialog({
  target,
  onClose,
  defaults,
  options,
  onCopy,
}: {
  target: EditorTarget | null;
  onClose: () => void;
  defaults: QualityProfileSettings;
  options: ProfileOptions;
  onCopy: (profile: QualityProfile) => void;
}) {
  return (
    <Dialog open={target !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[94dvh] overflow-y-auto sm:max-w-3xl" data-testid="quality-profile-dialog">
        {target && <ProfileForm key={target.profile?.id ?? "new"} profile={target.profile} defaults={defaults} options={options} onDone={onClose} onCopy={onCopy} />}
      </DialogContent>
    </Dialog>
  );
}
