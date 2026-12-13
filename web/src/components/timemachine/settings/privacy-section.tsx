"use client";

/**
 * Sonara Time Machine (Phase 41), W1: "Time Machine data" in Settings → Privacy: what Time Machine keeps about you,
 * what you keep out of it (exclusions: tracks, artists, albums, recordings and dates; `GET`/`POST`/`DELETE
 * /timemachine/exclusions`, while Time Machine is on), that the personal export includes it, and deleting all of it
 * (`DELETE /timemachine/data`, a job; it answers while Time Machine is off). Your listening history and preferences
 * stay; backups keep earlier copies for as long as Vault says.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ToneBadge } from "@/components/ui/tone-badge";
import { PrivacyNote } from "@/components/vault/recovery/privacy-note";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineKeys } from "@/lib/timemachine/api";
import { formatInstantDay } from "@/lib/timemachine/format";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { EXCLUSION_KIND_LABELS, EXCLUSION_REASON_LABELS, exclusionKeys, exclusionsApi, exclusionText, isApproxDate, timeMachineDataApi } from "@/lib/timemachine/settings";

/** What Time Machine keeps (decisions §10). */
export const STORED = [
  "Counts of your listening per day and recording, made from your listening history",
  "Soundtracks and their snapshots",
  "Listening eras, life chapters and memories, with their images",
  "What you keep out of Time Machine, and what you shared with others",
  "Your Time Machine settings",
];

function RangeExclusion() {
  const queryClient = useQueryClient();
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => exclusionsApi.create({ kind: "range", start: start.trim(), end: end.trim() || start.trim() }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      setStart("");
      setEnd("");
      toast.success("Those dates are left out of Time Machine");
    },
    onError: (e) => setError(isApiError(e) ? (Object.values(e.fieldErrors)[0] ?? e.message) : errorMessage(e, "Couldn’t leave them out.")),
  });
  return (
    <form
      className="flex flex-wrap items-end gap-3"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        if (!isApproxDate(start) || (end.trim() && !isApproxDate(end))) return setError("Enter a year (2015), a month (2015-09) or a day (2015-09-01).");
        if (end.trim() && end.trim() < start.trim()) return setError("The end is before the start.");
        setError(null);
        add.mutate();
      }}
    >
      <FormField label="From" className="w-36" hint="2015, 2015-09 or 2015-09-01">
        {(control) => <Input {...control} value={start} onChange={(e) => setStart(e.target.value)} placeholder="2015-09" data-testid="tm-exclusion-start" />}
      </FormField>
      <FormField label="To" className="w-36" optional hint="Empty: the same as From">
        {(control) => <Input {...control} value={end} onChange={(e) => setEnd(e.target.value)} placeholder="2015-12" data-testid="tm-exclusion-end" />}
      </FormField>
      <Button type="submit" variant="outline" disabled={add.isPending} data-testid="tm-exclusion-add">
        Leave out these dates
      </Button>
      {error && (
        <p className="basis-full text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

function Exclusions() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: exclusionKeys.all, queryFn: exclusionsApi.list, retry: retryUnlessDisabled });
  const remove = useMutation({
    mutationFn: (id: string) => exclusionsApi.remove(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      toast.success("Back in Time Machine");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t bring it back.")),
  });
  if (list.isError) {
    return (
      <p className="text-sm text-muted-foreground">
        {disabledReason(list.error) ? "Time Machine is off, so what you keep out of it can’t be changed now. It’s kept." : errorMessage(list.error, "Couldn’t load what you keep out of Time Machine.")}
      </p>
    );
  }
  const items = list.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="tm-exclusions">
      <p className="text-sm text-muted-foreground">Left out means Time Machine doesn’t count or show it anywhere. Your listening history itself doesn’t change.</p>
      {list.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">Nothing is kept out of Time Machine.</p>}
      {items.length > 0 && (
        <ul className="divide-y rounded-xl border">
          {items.map((x) => {
            const text = exclusionText(x);
            return (
              <li key={x.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm" data-testid="tm-exclusion">
                <div className="grid min-w-0 gap-0.5">
                  <span className="min-w-0 break-words font-medium">{text}</span>
                  <span className="text-xs text-muted-foreground">
                    {EXCLUSION_KIND_LABELS[x.kind]} · {EXCLUSION_REASON_LABELS[x.reason]} · since {formatInstantDay(x.created_at)}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  {x.status === "gone" && <ToneBadge tone="neutral">No longer in your library</ToneBadge>}
                  <Button variant="ghost" size="sm" onClick={() => remove.mutate(x.id)} disabled={remove.isPending} aria-label={`Bring back ${text}`}>
                    <X aria-hidden /> Bring back
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {list.isSuccess && <RangeExclusion />}
    </div>
  );
}

export function TimeMachineDataSection() {
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const remove = async () => {
    try {
      await timeMachineDataApi.remove();
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      toast.success("Deleting your Time Machine data", { description: "Your listening history and settings stay." });
      setConfirm(false);
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t delete your Time Machine data."));
    }
  };
  return (
    <SettingsSection title="Time Machine data" description="What Time Machine keeps about you, what you keep out of it, and how to remove it.">
      <div className="grid gap-5" data-testid="tm-privacy">
        <div className="grid gap-1.5">
          <h3 className="text-sm font-medium">What’s stored</h3>
          <ul className="list-disc pl-5 text-sm text-muted-foreground">
            {STORED.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ul>
          <p className="text-sm text-muted-foreground">
            It’s private: only you see it, unless you share something with people on this server.
            {timeMachinePageBuilt("settings") && (
              <>
                {" "}
                <Link href="/time-machine/settings" className="font-medium text-foreground underline-offset-4 hover:underline focus-visible:underline">
                  Time Machine settings
                </Link>{" "}
                turn it off without deleting anything.
              </>
            )}
          </p>
        </div>
        <div className="grid gap-1.5">
          <h3 className="text-sm font-medium">Kept out of Time Machine</h3>
          <Exclusions />
        </div>
        <div className="grid gap-1.5">
          <h3 className="text-sm font-medium">Export</h3>
          <p className="text-sm text-muted-foreground">“Download my data” below includes your Time Machine data.</p>
        </div>
        <div className="grid gap-2">
          <h3 className="text-sm font-medium">Delete</h3>
          <p className="text-sm text-muted-foreground">Deletes everything Time Machine made and keeps for you, including its counts of your listening. Your listening history, playlists saved from soundtracks and your Time Machine settings stay.</p>
          <div>
            <Button variant="destructive" onClick={() => setConfirm(true)} data-testid="tm-delete-data">
              <Trash2 aria-hidden /> Delete Time Machine data
            </Button>
          </div>
        </div>
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Delete your Time Machine data?"
        description={
          <>
            Soundtracks, listening eras, life chapters, memories and their images, milestones, exclusions, shares and Time Machine’s counts are deleted, and its running jobs stop. This can’t be undone. Your listening history and settings stay.
            <PrivacyNote kind="timemachine_deletion" />
          </>
        }
        confirmLabel="Delete Time Machine data"
        destructive
        onConfirm={remove}
      />
    </SettingsSection>
  );
}
