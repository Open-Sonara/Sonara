"use client";

/**
 * Sonara Watch (Phase 37), WM: music videos and external playlists on `/watch/settings`. Policies are set per channel
 * and per playlist on their pages (and as defaults in monitoring profiles); people who may change the server's Watch
 * settings also get reading channel feeds on or off, the channels per person and the external playlists per person Watch
 * acts on (the `watch` group, read-modify-write: `PUT /settings/watch` replaces the whole group). Owned by WM.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { mediaKeys, watchSettingsApi, type MediaServerSettings } from "@/lib/watch/media";
import type { WatchSettingsPart, WatchSettingsPartProps } from "./types";

export const MAX_CHANNELS_LIMIT = 1000;
export const MAX_PLAYLISTS_LIMIT = 1000;

function readMedia(group: Record<string, unknown>): MediaServerSettings {
  return {
    channel_feeds_enabled: group.channel_feeds_enabled !== false,
    max_channels_per_user: typeof group.max_channels_per_user === "number" ? group.max_channels_per_user : 25,
    max_monitored_playlists_per_user: typeof group.max_monitored_playlists_per_user === "number" ? group.max_monitored_playlists_per_user : 25,
  };
}

const wholeError = (n: number, max: number) => (Number.isInteger(n) && n >= 0 && n <= max ? null : `A whole number from 0 to ${max}.`);

function ServerMediaSettings() {
  const queryClient = useQueryClient();
  const group = useQuery({ queryKey: mediaKeys.settings, queryFn: watchSettingsApi.get });
  const [draft, setDraft] = useState<MediaServerSettings | null>(null);
  const save = useMutation({
    mutationFn: (values: MediaServerSettings) => watchSettingsApi.saveMedia(values),
    onSuccess: () => {
      toast.success("Saved the video and playlist settings");
      setDraft(null);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the settings.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: mediaKeys.settings }),
  });
  if (group.isPending) {
    return (
      <LoadingRegion label="Loading the server’s settings">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (group.isError) return <ErrorState error={group.error} title="Couldn’t load the server’s Watch settings" onRetry={() => void group.refetch()} />;
  const values = draft ?? readMedia(group.data);
  const cap = values.max_channels_per_user;
  const capError = wholeError(cap, MAX_CHANNELS_LIMIT);
  const playlistCap = values.max_monitored_playlists_per_user;
  const playlistCapError = wholeError(playlistCap, MAX_PLAYLISTS_LIMIT);
  const invalid = capError !== null || playlistCapError !== null;
  return (
    <form
      className="grid gap-3 rounded-xl border p-4"
      aria-label="Video channels and external playlists on this server"
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid) save.mutate(values);
      }}
    >
      <p className="text-sm font-medium">This server</p>
      <SwitchRow
        title="Read video channels’ feeds"
        description="Off: nobody can watch a YouTube channel and no channel is checked. Videos of monitored artists still come through the video matching."
        control={(c) => <Switch {...c} checked={values.channel_feeds_enabled} onCheckedChange={(v) => setDraft({ ...values, channel_feeds_enabled: v })} />}
        className="py-1"
      />
      <FormField label="Channels each person may watch" error={capError} className="max-w-xs">
        {(control) => <NumberInput {...control} value={cap} onValueChange={(v) => setDraft({ ...values, max_channels_per_user: v })} />}
      </FormField>
      <FormField
        label="External playlists each person may watch"
        error={playlistCapError}
        hint="Playlists with notifications, a playlist of new finds, or the wishlist or downloads chosen in Watch. A lower limit keeps what’s on; nothing new turns on until there’s room."
        className="max-w-md"
      >
        {(control) => <NumberInput {...control} value={playlistCap} onValueChange={(v) => setDraft({ ...values, max_monitored_playlists_per_user: v })} data-testid="watch-playlist-cap" />}
      </FormField>
      <div>
        <Button type="submit" disabled={save.isPending || draft === null || invalid}>
          Save
        </Button>
      </div>
    </form>
  );
}

function MediaPart({ canManageServer }: WatchSettingsPartProps) {
  return (
    <div className="grid gap-3">
      <p className="max-w-prose text-sm text-muted-foreground">
        What happens with a new music video is set for each channel on the{" "}
        <Link href="/watch/videos" className="underline">
          Music videos
        </Link>{" "}
        page, and for monitored artists in their monitoring settings. What happens with a playlist’s new songs is set for each playlist on the{" "}
        <Link href="/watch/playlists" className="underline">
          External playlists
        </Link>{" "}
        page.
      </p>
      {canManageServer && <ServerMediaSettings />}
    </div>
  );
}

export const Media: WatchSettingsPart = { available: true, heading: "Music videos and external playlists", Component: MediaPart };
