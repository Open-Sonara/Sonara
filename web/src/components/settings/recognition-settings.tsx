"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Copy, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { Input } from "@/components/ui/input";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { formatTileCount } from "@/lib/admin/admin";
import { duplicatesApi, recognitionApi, serviceKeysApi, settingsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { DuplicateAction, DuplicateSettings, RecognitionService, RecognitionSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { DUPLICATE_ACTIONS, duplicateChoice } from "@/lib/library/duplicates";
import { paidUsageText } from "@/lib/library/recognition";
import { fractionToPercent, percentToFraction, validateDuplicateSettings, validateRecognitionSettings } from "@/lib/library/recognition-settings";
import { ServiceKeys, useHashScroll } from "./service-keys";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

function SaveFooter({ dirty, saving, onReset }: { dirty: boolean; saving: boolean; onReset: () => void }) {
  return (
    <>
      {dirty && (
        <Button type="button" variant="ghost" onClick={onReset}>
          Discard changes
        </Button>
      )}
      <Button type="submit" disabled={!dirty || saving}>
        {saving ? "Saving…" : "Save changes"}
      </Button>
    </>
  );
}

/** " Not set up yet." when the summary says a paid service has no keys. */
function serviceNote(services: RecognitionService[] | undefined, id: string): string {
  const service = services?.find((s) => s.id === id);
  return service && !service.configured ? " Not set up yet." : "";
}

function RecognitionSettingsCard({ isAdmin }: { isAdmin: boolean }) {
  const settings = useSettingsGroup("recognition", validateRecognitionSettings);
  const queryClient = useQueryClient();
  const summary = useQuery({ queryKey: queryKeys.recognitionSummary, queryFn: recognitionApi.summary, staleTime: 30_000 });
  const services = summary.data?.services;
  // Administrators add the keys right below; others are told where an administrator does.
  const keys = isAdmin ? "API keys, below" : "Settings → Integrations → API keys";
  const value = settings.value;
  const set = (patch: Partial<RecognitionSettings>) => settings.setDraft((c) => ({ ...c, ...patch }));
  const paidOn = value ? value.audd || value.acrcloud : false;
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        if (await settings.save()) void queryClient.invalidateQueries({ queryKey: queryKeys.recognitionAll });
      }}
    >
      <SettingsSection
        title="Recognition"
        description="Recognizes tracks without a MusicBrainz id whose title came from the file name, is a placeholder like “track01”, or that have no artist."
        footer={value && <SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}
      >
        {settings.query.isPending ? (
          <Skeleton className="h-48" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load recognition settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          value && (
            <div className="grid gap-2" data-testid="recognition-settings">
              <SwitchRow
                className="pt-0"
                title="Recognize unidentified music"
                description="Runs every 30 minutes and right after fingerprinting. Off: nothing is recognized, and queued tracks wait."
                control={(p) => <Switch {...p} checked={value.enabled} onCheckedChange={(enabled) => set({ enabled })} />}
              />
              <SwitchRow
                title="Find unidentified tracks automatically"
                description="Off: only tracks you queue (from a track’s menu or the recognition page) are recognized."
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.auto_queue} disabled={!value.enabled} onCheckedChange={(auto_queue) => set({ auto_queue })} />}
              />
              <SwitchRow
                title="Look tracks up on AcoustID"
                description={`Needs an AcoustID application key (${keys}). Sends the compressed fingerprint and duration, never audio. Free for non-commercial use.${summary.data && !summary.data.acoustid_configured ? " Not set up yet." : ""}`}
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.acoustid} disabled={!value.enabled} onCheckedChange={(acoustid) => set({ acoustid })} />}
              />
              <SwitchRow
                title="Ask AudD"
                description={`Paid, with your own AudD API token (${keys}). Gets a 15-second clip only when your fingerprint database and AcoustID weren’t conclusive.${serviceNote(services, "audd")}`}
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.audd} disabled={!value.enabled} onCheckedChange={(audd) => set({ audd })} />}
              />
              <SwitchRow
                title="Ask ACRCloud"
                description={`Paid, with your own ACRCloud host and keys (${keys}). Asked after AudD, under the same rule.${serviceNote(services, "acrcloud")}`}
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.acrcloud} disabled={!value.enabled} onCheckedChange={(acrcloud) => set({ acrcloud })} />}
              />
              <FormField
                label="Paid requests per day"
                error={settings.errors.paid_daily_limit}
                hint={`0–100,000, AudD and ACRCloud together, for the library and the microphone. 0 stops paid requests.${summary.data ? ` ${paidUsageText(summary.data.paid_used_today, summary.data.paid_daily_limit).replace(/\.?$/, ".")}` : ""}`}
              >
                {(control) => (
                  <NumberInput
                    {...control}
                    className="max-w-48"
                    value={value.paid_daily_limit}
                    onValueChange={(paid_daily_limit) => set({ paid_daily_limit })}
                    suffix="a day"
                    disabled={!value.enabled || !paidOn}
                  />
                )}
              </FormField>
              <SwitchRow
                title="Identify songs with the microphone"
                description="Lets people record a few seconds in the browser (Identify a song, in the top bar) to find out what’s playing nearby. Needs AudD or ACRCloud; recordings are sent to them and not kept."
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.microphone} disabled={!value.enabled} onCheckedChange={(microphone) => set({ microphone })} />}
              />
              <SwitchRow
                title="Apply confident matches automatically"
                description="A match at or above the score below, clearly ahead of any other song, is applied without asking. Off: every match waits for review."
                disabled={!value.enabled}
                control={(p) => <Switch {...p} checked={value.auto_apply} disabled={!value.enabled} onCheckedChange={(auto_apply) => set({ auto_apply })} />}
              />
              <FormField
                label="Apply automatically from"
                error={settings.errors.auto_apply_score}
                hint="50–100%. Matches from 50% up to this score wait for review; below 50% counts as not found."
              >
                {(control) => (
                  <NumberInput
                    {...control}
                    className="max-w-40"
                    value={fractionToPercent(value.auto_apply_score)}
                    onValueChange={(v) => set({ auto_apply_score: percentToFraction(v) })}
                    suffix="% match"
                    disabled={!value.enabled || !value.auto_apply}
                  />
                )}
              </FormField>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

function FingerprintCard() {
  const queryClient = useQueryClient();
  const counts = useQuery({ queryKey: queryKeys.fingerprints, queryFn: recognitionApi.fingerprints });
  const [confirm, setConfirm] = useState<"orphaned" | "all" | null>(null);
  const remove = useMutation({
    mutationFn: (scope: "orphaned" | "all") => recognitionApi.deleteFingerprints(scope),
    onSuccess: ({ deleted }) => {
      toast.success(`Deleted ${deleted.toLocaleString()} fingerprint${deleted === 1 ? "" : "s"}.`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.recognitionAll });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the fingerprints.")),
  });
  const data = counts.data;
  return (
    <SettingsSection
      title="Fingerprint database"
      description="Sonara keeps a fingerprint of every file it fingerprints, also after the file is gone, so a recording that comes back under another name is recognized without asking anyone."
    >
      {counts.isPending ? (
        <Skeleton className="h-24" />
      ) : counts.isError ? (
        <ErrorState error={counts.error} title="Couldn’t load the fingerprint database" onRetry={() => void counts.refetch()} />
      ) : (
        <div className="grid min-w-0 gap-4" data-testid="fingerprint-database">
          <dl className="grid grid-cols-3 gap-px overflow-hidden rounded-xl border bg-border">
            {(
              [
                ["Fingerprints", data!.total],
                ["Identified", data!.identified],
                ["Without a file", data!.orphaned],
              ] as const
            ).map(([label, n]) => (
              <div key={label} className="grid gap-0.5 bg-card px-3 py-2">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="font-mono text-sm tabular-nums">{formatTileCount(n)}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" disabled={data!.orphaned === 0 || remove.isPending} onClick={() => setConfirm("orphaned")}>
              <Trash2 aria-hidden /> Delete orphaned fingerprints
            </Button>
            <Button type="button" variant="outline" className="text-destructive" disabled={data!.total === 0 || remove.isPending} onClick={() => setConfirm("all")}>
              <Trash2 aria-hidden /> Delete all fingerprints
            </Button>
          </div>
        </div>
      )}
      <ConfirmDialog
        open={confirm === "orphaned"}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={`Delete ${formatTileCount(data?.orphaned ?? 0)} orphaned fingerprint${data?.orphaned === 1 ? "" : "s"}?`}
        description="These belong to files that are no longer in your library. Without them, Sonara can’t recognize those recordings by itself if they come back under another name. Fingerprints of files in your library are kept."
        confirmLabel="Delete orphaned fingerprints"
        destructive
        onConfirm={() => remove.mutateAsync("orphaned")}
      />
      <ConfirmDialog
        open={confirm === "all"}
        onOpenChange={(open) => !open && setConfirm(null)}
        title="Delete every fingerprint?"
        description="Sonara’s own fingerprint database is emptied: the fingerprints of files in your library and of recordings whose files are gone. Until it fills up again, recognition can’t match music by sound against what Sonara knew. Tags, identities already applied and duplicate decisions don’t change. This can’t be undone."
        confirmLabel="Delete all fingerprints"
        destructive
        onConfirm={() => remove.mutateAsync("all")}
      />
    </SettingsSection>
  );
}

export function RecognitionSettingsPage() {
  const user = useCurrentUser();
  const isAdmin = hasPermission(user, "system.manage");
  // `#recognition-keys` (from the recognition page) lands on the keys once the settings above them have loaded.
  const recognition = useQuery({ queryKey: queryKeys.settingsGroup("recognition"), queryFn: () => settingsApi.get("recognition") });
  const keys = useQuery({ queryKey: queryKeys.serviceKeys, queryFn: serviceKeysApi.get, enabled: isAdmin });
  useHashScroll(isAdmin && !recognition.isPending && !keys.isPending);
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Recognition"
        description="Identifies music by its sound with Chromaprint fingerprints: first against your own library and fingerprint database, then on AcoustID, AudD or ACRCloud when their keys are set."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/library/recognition">
              <AudioLines aria-hidden /> Open recognition
            </Link>
          </Button>
        }
      />
      <RecognitionSettingsCard isAdmin={isAdmin} />
      {isAdmin && (
        <SettingsSection
          id="recognition-keys"
          className="scroll-mt-20"
          title="API keys"
          description="Your own keys for AcoustID, AudD and ACRCloud, saved on their own (not with the settings above). They’re also in Settings → Integrations → API keys."
        >
          <ServiceKeys ids={["acoustid", "audd", "acrcloud"]} />
        </SettingsSection>
      )}
      {isAdmin && <FingerprintCard />}
    </div>
  );
}

// --- duplicates -----------------------------------------------------------------------------------------------

function DuplicateSettingsCard() {
  const settings = useSettingsGroup("duplicates", validateDuplicateSettings);
  const queryClient = useQueryClient();
  const value = settings.value;
  // The folder in use now, to show what an empty field means.
  const backups = useQuery({ queryKey: queryKeys.duplicateBackups("folder"), queryFn: () => duplicatesApi.backups({ limit: 1 }) });
  // Changing either control writes both, so the older "quarantine" rule becomes "keep the best" with moving on.
  const set = (patch: Partial<DuplicateSettings>) =>
    settings.setDraft((c) => {
      const choice = duplicateChoice(c);
      return { ...c, action: choice.action, move_files: choice.moveFiles, ...patch };
    });
  const choice = value ? duplicateChoice(value) : null;
  const action = DUPLICATE_ACTIONS.find((a) => a.value === choice?.action);
  const automatic = choice ? choice.action !== "ask" && choice.action !== "ignore" : false;
  const defaultFolder = value?.backup_folder ? null : backups.data?.folder;
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        if (await settings.save()) void queryClient.invalidateQueries({ queryKey: queryKeys.duplicatesAll });
      }}
    >
      <SettingsSection
        title="Automatic decisions"
        description="What Sonara does on its own when it finds duplicates. Everything it doesn’t decide waits on the duplicates page."
        footer={value && <SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}
      >
        {settings.query.isPending ? (
          <Skeleton className="h-48" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load duplicate settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          value &&
          choice && (
            <div className="grid gap-4" data-testid="duplicate-settings">
              <p className="rounded-xl border bg-background/40 p-3 text-sm text-pretty" role="note">
                Automatic actions only ever apply to <span className="font-medium">exact copies</span> and <span className="font-medium">identical recordings</span> (tiers 1
                and 2) that are at least as confident as the minimum below. Probable duplicates and related versions always wait for a person. Files are never deleted:
                merged files stay as extra files of the kept track, or move to the backup folder.
              </p>
              <FormField label="When duplicates are found" hint={action?.description}>
                {(control) => (
                  <SelectField
                    {...control}
                    className="max-w-md"
                    value={choice.action}
                    onValueChange={(v: DuplicateAction) => set({ action: v })}
                    options={DUPLICATE_ACTIONS.map((a) => ({ value: a.value, label: a.label }))}
                  />
                )}
              </FormField>
              <FormField
                label="Minimum confidence"
                error={settings.errors.min_confidence}
                hint={automatic ? "90–100%. Exact copies are always 100%; identical recordings use their weakest fingerprint match." : "90–100%. Used when an automatic action is chosen."}
              >
                {(control) => (
                  <NumberInput
                    {...control}
                    className="max-w-40"
                    value={fractionToPercent(value.min_confidence)}
                    onValueChange={(v) => set({ min_confidence: percentToFraction(v) })}
                    suffix="%"
                  />
                )}
              </FormField>
              <SwitchRow
                title="Move the other copies out of the library"
                description="When Sonara merges duplicates on its own, the copies it doesn’t keep move to the backup folder below, which Sonara doesn’t scan. You can put them back from the duplicates page (Backed up). Files in read-only libraries stay where they are. Merging by hand asks each time, with this as the default."
                control={(p) => <Switch {...p} checked={choice.moveFiles} onCheckedChange={(move_files) => set({ move_files })} />}
              />
              <FormField
                label="Backup folder"
                error={settings.errors.backup_folder}
                hint={
                  <>
                    Where moved copies go, sorted by date and library. Leave it empty for Sonara’s own folder
                    {defaultFolder ? (
                      <>
                        {" "}
                        (<code className="break-all">{defaultFolder}</code>)
                      </>
                    ) : null}
                    . Another folder must be outside your libraries and inbox folders; in Docker, mount it inside <code>/data</code> or your music location first.
                  </>
                }
              >
                {(control) => (
                  <Input
                    {...control}
                    className="max-w-xl font-mono text-sm"
                    value={value.backup_folder ?? ""}
                    placeholder={defaultFolder ?? "/data/quarantine/duplicates"}
                    onChange={(e) => set({ backup_folder: e.target.value.trim() ? e.target.value : null })}
                    spellCheck={false}
                    autoComplete="off"
                  />
                )}
              </FormField>
              <SwitchRow
                title="Show related versions"
                description="List other versions of the same song (live, remix, edit) on their own tab. They’re never merged, only dismissed."
                control={(p) => <Switch {...p} checked={value.show_related} onCheckedChange={(show_related) => set({ show_related })} />}
              />
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function DuplicateSettingsPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Duplicates"
        description="Exact copies, identical recordings, probable duplicates and related versions."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/library/duplicates">
              <Copy aria-hidden /> Open duplicates
            </Link>
          </Button>
        }
      />
      <DuplicateSettingsCard />
    </div>
  );
}
