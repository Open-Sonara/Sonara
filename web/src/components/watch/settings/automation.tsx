"use client";

/**
 * Sonara Watch (Phase 37), WP: the default monitoring profile and how its keys combine (profile, follow, target and
 * collection overrides; `GET /collection-profiles/effective`, explained on `/watch/profiles`), and the person's Watch
 * data (export, delete). Acquisition stays opt-in: profiles choose it, the server and the person's permissions limit
 * it. Owned by WP.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { LabelledSelect } from "@/components/collections/monitoring-fields";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { monitoringKeys, profilesApi } from "@/lib/collections/monitoring";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { deletedText, WATCH_DATA_TEXT, watchDataApi, type WatchDataScope } from "@/lib/watch/automation";
import type { WatchSettingsPart } from "./types";
import { PrivacyNote } from "@/components/vault/recovery/privacy-note";

const NONE = "none";

function DefaultProfile() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list });
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get });
  const save = useMutation({
    mutationFn: (id: string | null) => watchPreferencesApi.update({ default_profile_id: id }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.all });
      toast.success("Your default monitoring profile is saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save your default profile.")),
  });
  const usable = (list.data?.items ?? []).filter((p) => !p.needs_review);
  const current = prefs.data?.default_profile_id ?? null;
  return (
    <div className="grid gap-2">
      <LabelledSelect label="Default monitoring profile" hint="Applies to anything you monitor that doesn’t choose a profile of its own. Your permissions and the server’s limits still apply.">
        {({ id, hintId }) => (
          <Select value={current ?? NONE} onValueChange={(v) => save.mutate(v === NONE ? null : v)} disabled={list.isPending || prefs.isPending || save.isPending}>
            <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0 sm:max-w-sm" data-testid="watch-default-profile">
              <SelectValue placeholder="Loading…" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>None (library defaults)</SelectItem>
              {usable.map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  {p.official ? `${p.name} (official)` : p.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </LabelledSelect>
      <p className="text-sm text-muted-foreground">
        <Link href="/watch/profiles" className="underline underline-offset-2">
          Monitoring profiles
        </Link>{" "}
        shows how your settings combine and lets you copy an official profile to edit it.
      </p>
    </div>
  );
}

function WatchData() {
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState<WatchDataScope | null>(null);
  const remove = useMutation({
    mutationFn: (scope: WatchDataScope) => watchDataApi.remove(scope),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.all });
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.all });
      toast.success(deletedText(result.deleted));
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete your Watch data.")),
  });
  const text = confirm ? WATCH_DATA_TEXT[confirm] : null;
  return (
    <div className="grid gap-2" data-testid="watch-data">
      <h3 className="text-sm font-medium">Your Watch data</h3>
      <p className="text-sm text-muted-foreground text-pretty">
        What you follow and monitor, reminders, notifications you got, Discovery Inbox decisions, calendar feeds (never their links) and your monitoring history are part of your data export. Only you see them.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" asChild>
          <a href={watchDataApi.exportUrl} download data-testid="watch-data-export">
            Export my data
          </a>
        </Button>
        <Button variant="outline" onClick={() => setConfirm("history")} disabled={remove.isPending} data-testid="watch-data-delete-history">
          Delete monitoring history
        </Button>
        <Button variant="outline" onClick={() => setConfirm("all")} disabled={remove.isPending} data-testid="watch-data-delete-all">
          Delete all Watch data
        </Button>
      </div>
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title={text?.title ?? ""}
        description={
          <>
            {text?.description ?? ""}
            <PrivacyNote kind="watch_deletion" />
          </>
        }
        confirmLabel={text?.confirm ?? "Delete"}
        destructive
        onConfirm={() => (confirm ? remove.mutateAsync(confirm).then(() => undefined) : undefined)}
      />
    </div>
  );
}

function AutomationPart() {
  const user = useCurrentUser();
  return (
    <div className="grid gap-5 rounded-2xl border bg-card p-4" data-testid="watch-settings-automation">
      {hasPermission(user, "collections.use") && <DefaultProfile />}
      <WatchData />
    </div>
  );
}

export const Automation: WatchSettingsPart = { available: true, heading: "Profiles and your data", Component: AutomationPart };
