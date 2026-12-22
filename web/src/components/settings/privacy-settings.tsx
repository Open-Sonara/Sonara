"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { AnalyticsData } from "@/components/insights/privacy/analytics-data";
import { ChoosePlays } from "@/components/insights/privacy/choose-plays";
import { KeptHowLong } from "@/components/insights/privacy/kept";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { historyApi, meApi, modulesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth, useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { INSIGHTS_SETTINGS } from "@/lib/insights/nav";
import { forgetAnswers } from "@/lib/insights/w1/offline";
import { forgetWaitingPlays } from "@/lib/player/play-reporting";
import { ImportedHistorySection } from "./imported-history";
import { useHashScroll } from "./service-keys";
import { HistoryImportSection, PublicProfileSection } from "./public-profile";
import { VisualizerPrivacySummary } from "@/components/visualizer/displays/privacy-summary";
import { PageIntro, SettingsSection } from "./settings-section";
import { PrivacyNote } from "@/components/vault/recovery/privacy-note";
import { TimeMachineDataSection } from "@/components/timemachine/settings/privacy-section";

type Scope = "all" | "1h" | "24h" | "7d" | "28d";

const SCOPES: { value: Scope; label: string; ms: number | null; phrase: string }[] = [
  { value: "1h", label: "The last hour", ms: 3_600_000, phrase: "from the last hour" },
  { value: "24h", label: "The last 24 hours", ms: 86_400_000, phrase: "from the last 24 hours" },
  { value: "7d", label: "The last 7 days", ms: 7 * 86_400_000, phrase: "from the last 7 days" },
  { value: "28d", label: "The last 4 weeks", ms: 28 * 86_400_000, phrase: "from the last 4 weeks" },
  { value: "all", label: "All of it", ms: null, phrase: "ever recorded" },
];

/** The moment "since" means for a scope, or undefined for everything. */
export function historySince(scope: Scope, now: number = Date.now()): Date | undefined {
  const ms = SCOPES.find((s) => s.value === scope)?.ms;
  return ms ? new Date(now - ms) : undefined;
}

function HistoryCollection() {
  const user = useCurrentUser();
  const { applyUser } = useAuth();
  const toggle = useMutation({
    mutationFn: (history_enabled: boolean) => meApi.update({ history_enabled }),
    onSuccess: (updated) => {
      applyUser(updated);
      toast.success(updated.history_enabled ? "Listening history is on" : "Listening history is off");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change history collection.")),
  });
  return (
    <SettingsSection title="Listening history">
      <SwitchRow
        className="py-0"
        title="Collect listening history"
        description="When on, Sonara records what you play for Recently Played, your statistics, Rewind and recommendations. When off, nothing new is recorded; what’s already there stays until you delete it."
        control={(p) => (
          <Switch {...p} checked={toggle.isPending ? toggle.variables : user.history_enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} />
        )}
      />
      <p className="text-sm text-pretty text-muted-foreground">
        What is recorded with a play, such as the name of the device, is in{" "}
        <Link href={`${INSIGHTS_SETTINGS}#privacy`} className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
          Insights’ settings
        </Link>
        .
      </p>
    </SettingsSection>
  );
}

function DeleteHistory() {
  const queryClient = useQueryClient();
  const [scope, setScope] = useState<Scope>("24h");
  const [confirming, setConfirming] = useState(false);
  const chosen = SCOPES.find((s) => s.value === scope)!;
  return (
    <SettingsSection title="Delete history" description="Removes plays and the statistics built from them. Per-track play counts are rebuilt from what remains. This can’t be undone.">
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Delete plays from" className="min-w-0 flex-1 basis-48 sm:max-w-xs">
          {(control) => <SelectField {...control} value={scope} onValueChange={setScope} options={SCOPES.map((s) => ({ value: s.value, label: s.label }))} />}
        </FormField>
        <Button variant="outline" className="text-destructive hover:text-destructive" onClick={() => setConfirming(true)} data-testid="delete-history">
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={scope === "all" ? "Delete all your listening history?" : `Delete plays ${chosen.phrase}?`}
        description={
          <>
            {scope === "all"
              ? "Every recorded play goes, and with it your statistics and Rewind. It can’t be undone."
              : `Plays that started ${chosen.phrase.replace("from ", "in ")} are deleted, and your statistics are rebuilt without them. It can’t be undone.`}
            <PrivacyNote kind="history_deletion" />
          </>
        }
        confirmLabel="Delete history"
        destructive
        onConfirm={async () => {
          try {
            const since = historySince(scope);
            await historyApi.clear(since);
            await forgetWaitingPlays(since);
            await forgetAnswers();
            void queryClient.invalidateQueries({ queryKey: queryKeys.history });
            void queryClient.invalidateQueries({ queryKey: queryKeys.statsAll });
            toast.success(scope === "all" ? "All listening history deleted" : `Plays ${chosen.phrase} deleted`);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete your history."));
            throw error;
          }
        }}
      />
    </SettingsSection>
  );
}

const SHARING_KEY = ["me", "module-sharing"] as const;

/** Phase 19: whether modules receive events about your own activity. Off by default. */
function ModuleSharing() {
  const queryClient = useQueryClient();
  const { applyPreferences } = useAuth();
  const sharing = useQuery({ queryKey: SHARING_KEY, queryFn: modulesApi.sharing });
  const toggle = useMutation({
    mutationFn: (on: boolean) => modulesApi.setSharing(on),
    onSuccess: (saved) => {
      queryClient.setQueryData(SHARING_KEY, saved);
      // The choice lives in your preferences too; refresh them so a later preferences save doesn't undo it.
      void meApi.preferences().then(applyPreferences, () => undefined);
      toast.success(saved.share_activity ? "Modules can receive your activity." : "Modules no longer receive your activity.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change that.")),
  });
  return (
    <SettingsSection title="Modules">
      <SwitchRow
        className="py-0"
        title="Share my activity with modules"
        description="Lets modules your administrator enabled with that permission receive events about what you do: playback, your playlists, Rewind and discovery. Off by default; turning it off stops new events at once."
        control={(p) => (
          <Switch
            {...p}
            checked={toggle.isPending ? Boolean(toggle.variables) : Boolean(sharing.data?.share_activity)}
            disabled={sharing.isPending || toggle.isPending}
            onCheckedChange={(v) => toggle.mutate(v)}
            data-testid="module-sharing"
          />
        )}
      />
    </SettingsSection>
  );
}

function DownloadData() {
  const [started, setStarted] = useState(false);
  return (
    <SettingsSection
      title="Download my data"
      description="One JSON file with everything Sonara keeps about you, and a readme in it that explains each part: your account and settings, your complete listening history, playlists, favorites and ratings, devices, downloads, and what Insights, Rewind, Time Machine, Blend, Watch, Flow and the other parts of Sonara keep about you. Passwords, sign-in tokens, keys, the addresses of your links and what other people made are never in it."
    >
      <div className="grid gap-2">
        <div>
          <Button asChild variant="outline">
            <a href={historyApi.exportUrl} download onClick={() => setStarted(true)} data-testid="download-my-data">
              <Download aria-hidden /> Download my data
            </a>
          </Button>
        </div>
        {/* The browser saves it and says how far it is; this page doesn't know. */}
        <p role="status" className="text-sm text-pretty text-muted-foreground">
          {started
            ? "Your browser was asked to download the file, and shows how far it is. You can go on using Sonara meanwhile."
            : "It’s put together while it downloads. With many years of listening that can take a minute and a few hundred megabytes."}
        </p>
      </div>
    </SettingsSection>
  );
}

export function PrivacySettingsPage() {
  const user = useCurrentUser();
  const canStream = hasPermission(user, "library.stream");
  useHashScroll(true);
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Privacy" description="What Sonara records about your listening, and how to remove it or take it with you." />
      {canStream && <HistoryCollection />}
      {canStream && <DeleteHistory />}
      {canStream && <ChoosePlays />}
      {canStream && hasPermission(user, "migration.use") && <HistoryImportSection />}
      {canStream && <ImportedHistorySection />}
      {canStream && <KeptHowLong />}
      <PublicProfileSection />
      <ModuleSharing />
      {canStream && <VisualizerPrivacySummary />}
      {canStream && <TimeMachineDataSection />}
      {canStream && <AnalyticsData />}
      <DownloadData />
    </div>
  );
}
