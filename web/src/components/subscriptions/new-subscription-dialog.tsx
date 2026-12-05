"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Folder } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { FolderPicker } from "@/components/playlists/folder-picker";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { subscriptionsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { isSpotifyPlaylistLink } from "@/lib/integrations/spotify";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { NO_FOLDER, folderFields, folderLabel, targetFor, type FolderChoice, type FolderTarget } from "@/lib/playlists/folders";
import type { SubscriptionAcquisitionMode } from "@/lib/api/types";
import { ACQUISITION_INFO, validateSubscriptionForm } from "@/lib/subscriptions/format";
import { SubscriptionFields, initialFormState, settingsBody, type SubscriptionFormState } from "./subscription-fields";

/** One source to follow when several are monitored at once (e.g. ticked Spotify playlists). */
export interface SubscriptionSource {
  url: string;
  name: string;
  folder: FolderTarget;
}

export function NewSubscriptionDialog({
  open,
  onOpenChange,
  initialUrl,
  initialName,
  initialFolder,
  sources,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Prefills the link (e.g. "Monitor" on a Spotify playlist). */
  initialUrl?: string;
  initialName?: string;
  initialFolder?: FolderTarget;
  /** Two or more sources subscribed with the same settings, each with its own name and folder. */
  sources?: SubscriptionSource[];
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl">
        {open && (
          <NewSubscriptionForm
            onDone={() => onOpenChange(false)}
            initialUrl={initialUrl}
            initialName={initialName}
            initialFolder={initialFolder}
            sources={sources && sources.length > 1 ? sources : undefined}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** What the person's monitoring profile does with a new playlist, said plainly. */
export function profileNote(acquisition: SubscriptionAcquisitionMode | null, turnsOn: readonly string[]): string {
  const parts = [
    ...(acquisition ? [`missing tracks: ${ACQUISITION_INFO[acquisition].label.toLowerCase()}`] : []),
    ...turnsOn.map((b) => (b === "notify" ? "notifications when the playlist changes" : "a playlist of its new finds")),
  ];
  return `From your monitoring profile (Watch): ${parts.join("; ")}. Within your limit of watched playlists; you can change it on the playlist in Watch afterwards.`;
}

function NewSubscriptionForm({
  onDone,
  initialUrl,
  initialName,
  initialFolder,
  sources,
}: {
  onDone: () => void;
  initialUrl?: string;
  initialName?: string;
  initialFolder?: FolderTarget;
  sources?: SubscriptionSource[];
}) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const folders = usePlaylistsIndex().data?.folders ?? [];
  const canAcquire = hasPermission(user, "acquisition.request");
  const canAuthorize = hasPermission(user, "acquisition.manage");
  const [draft, setState] = useState<SubscriptionFormState>(() => ({
    ...initialFormState(canAcquire),
    url: sources?.[0]?.url ?? initialUrl ?? "",
    name: initialName ?? "",
  }));
  // New subscriptions start with the server's default schedule (Settings → Subscriptions) unless changed here.
  const defaults = useQuery({ queryKey: ["subscriptions", "defaults"], queryFn: subscriptionsApi.defaults, staleTime: 60_000 });
  const [scheduleTouched, setScheduleTouched] = useState(false);
  // Sonara Watch: what the person's monitoring profile does with new playlists. Its mode for missing tracks is shown
  // until changed here, and then left out of the request, so the server applies it as the profile's (within the
  // shared acquisition limit and the cap on watched playlists).
  const [acquisitionTouched, setAcquisitionTouched] = useState(false);
  const profileAcquisition = acquisitionTouched ? null : (defaults.data?.acquisition_mode ?? null);
  const withSchedule: SubscriptionFormState =
    scheduleTouched || !defaults.data ? draft : { ...draft, schedule: defaults.data.schedule, cron: defaults.data.cron ?? draft.cron };
  const state: SubscriptionFormState = profileAcquisition ? { ...withSchedule, acquisition_mode: profileAcquisition } : withSchedule;
  const profileTurnsOn = (defaults.data?.behaviours ?? []).filter((b) => b === "notify" || b === "discovery_playlist");
  const [folder, setFolder] = useState<FolderChoice>(initialFolder ?? NO_FOLDER);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [existingId, setExistingId] = useState<string | null>(null);

  const requestFor = (url: string) => {
    const body = settingsBody(state, canAcquire, profileAcquisition ?? undefined);
    // Spotify links have nothing to authorize; the backend rejects authorize_source for them. Only downloading modes need it.
    const downloads = state.mode !== "metadata_only" && (state.acquisition_mode === "manual_approval" || state.acquisition_mode === "automatic");
    const authorize = canAuthorize && downloads && state.authorize_source && !isSpotifyPlaylistLink(url);
    return { url: url.trim(), ...body, ...(authorize ? { authorize_source: true } : {}) };
  };

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
    void queryClient.invalidateQueries({ queryKey: queryKeys.acquisitionSources });
    // Settings → Integrations marks (and hides) the Spotify playlists you monitor.
    void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyPlaylists });
  };

  const create = useMutation({
    mutationFn: () => subscriptionsApi.create({ ...requestFor(state.url), ...folderFields(targetFor(folder, "", folders)) }),
    onSuccess: (sub) => {
      refresh();
      toast.success(`Subscribed to “${sub.name}”. The first sync is running.`);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 409) {
        const id = error.details?.subscription_id;
        setExistingId(typeof id === "string" ? id : null);
        setErrors({ form: error.message || "You already subscribe to this source." });
        return;
      }
      setExistingId(null);
      // Field messages arrive in sentence-fragment form ("connect your Spotify account …").
      if (isApiError(error) && Object.keys(error.fields).length)
        setErrors(Object.fromEntries(Object.entries(error.fieldErrors).map(([field, message]) => [field, message.charAt(0).toUpperCase() + message.slice(1)])));
      else setErrors({ form: errorMessage(error, "Couldn’t create the subscription.") });
    },
  });

  // Several at once: one after another (a folder named for the first is found, not made again, by the next).
  const [progress, setProgress] = useState(0);
  const createAll = useMutation({
    mutationFn: async (list: SubscriptionSource[]) => {
      const result = { created: 0, existing: 0, failed: [] as string[] };
      for (const [i, source] of list.entries()) {
        setProgress(i + 1);
        try {
          await subscriptionsApi.create({ ...requestFor(source.url), name: source.name, ...folderFields(source.folder) });
          result.created += 1;
        } catch (error) {
          if (isApiError(error) && error.status === 409) result.existing += 1;
          else result.failed.push(`${source.name}: ${errorMessage(error, "couldn’t subscribe")}`);
        }
      }
      return result;
    },
    onSuccess: ({ created, existing, failed }) => {
      refresh();
      const parts = [
        created ? `Subscribed to ${created} playlist${created === 1 ? "" : "s"}; the first syncs are running.` : null,
        existing ? `${existing} ${existing === 1 ? "was" : "were"} already subscribed.` : null,
      ].filter(Boolean);
      if (parts.length) toast.success(parts.join(" "));
      if (failed.length) {
        setErrors({ form: `Couldn’t subscribe to ${failed.length}: ${failed.join(" · ")}` });
        return;
      }
      onDone();
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setExistingId(null);
    const next = validateSubscriptionForm(state, { requireUrl: !sources });
    if (!sources && folder.kind === "new" && !folder.name.trim()) next.folder = "Name the new folder, or choose another.";
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    if (sources) createAll.mutate(sources);
    else create.mutate();
  };

  const pending = create.isPending || createAll.isPending;
  return (
    <form noValidate className="grid gap-5" onSubmit={submit}>
      <DialogHeader>
        <DialogTitle>{sources ? `Monitor ${sources.length} playlists` : "New subscription"}</DialogTitle>
        <DialogDescription>
          {sources
            ? "Each playlist gets its own subscription with the settings below. Sonara checks them on your schedule and keeps a playlist that mirrors each one, matching against your library first."
            : "Follow a YouTube playlist or channel, one of your Spotify playlists, or an RSS or podcast feed. Sonara checks it on your schedule and keeps a playlist that mirrors it, matching against your library first."}
        </DialogDescription>
      </DialogHeader>
      {errors.form && (
        <FormAlert>
          {errors.form}
          {existingId && (
            <>
              {" "}
              <Link href={`/subscriptions/${existingId}`} className="font-medium underline-offset-4 hover:underline" onClick={onDone}>
                Open the existing subscription
              </Link>
            </>
          )}
        </FormAlert>
      )}
      <SubscriptionFields
        state={state}
        onChange={(patch) => {
          if ("schedule" in patch || "cron" in patch) setScheduleTouched(true);
          if ("acquisition_mode" in patch) setAcquisitionTouched(true);
          // The schedule shown (the default until changed) becomes the draft's once anything is changed.
          setState({ ...state, ...patch });
        }}
        errors={errors}
        mode="create"
        canAcquire={canAcquire}
        canAuthorize={canAuthorize}
        sources={
          sources && (
            <ul className="grid max-h-48 gap-1 overflow-y-auto rounded-xl border bg-background/40 p-2 text-sm" data-testid="subscription-sources">
              {sources.map((source) => {
                const label = folderLabel(source.folder, folders);
                return (
                  <li key={source.url} className="flex min-w-0 items-center justify-between gap-3 px-1 py-0.5">
                    <span className="truncate">{source.name}</span>
                    <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
                      {label ? (
                        <>
                          <Folder className="size-3.5" aria-hidden /> {label}
                          {source.folder.kind === "new" && " (new)"}
                        </>
                      ) : (
                        "No folder"
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          )
        }
        folderField={
          !sources && (
            <FormField label="Folder" optional error={errors.folder} hint="Where the mirrored playlist appears in your library.">
              {(control) => <FolderPicker {...control} value={folder} onChange={setFolder} folders={folders} />}
            </FormField>
          )
        }
      />
      {(profileAcquisition || profileTurnsOn.length > 0) && (
        <p className="text-xs text-muted-foreground" data-testid="subscription-profile-note">
          {profileNote(profileAcquisition, profileTurnsOn)}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={pending}>
          {createAll.isPending ? `Subscribing ${progress} of ${sources?.length ?? 0}…` : create.isPending ? "Subscribing…" : sources ? `Subscribe to ${sources.length}` : "Subscribe"}
        </Button>
      </DialogFooter>
    </form>
  );
}
