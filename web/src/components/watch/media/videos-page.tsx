"use client";

/**
 * Sonara Watch (Phase 37), WM: `/watch/videos` (§53.20). The YouTube channels you watch, and the music videos found
 * for them and for the artists you monitor, newest discovery first (videos have no reliable release dates). Owned by WM.
 */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Film } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatDuration, formatRelativeTime } from "@/lib/utils/format";
import { watchKeys } from "@/lib/watch/api";
import {
  VIDEO_KINDS,
  VIDEO_KIND_LABELS,
  VIDEO_POLICY_INFO,
  VIDEO_STATE_INFO,
  mediaKeys,
  videosApi,
  type VideoAction,
  type VideoKind,
  type VideoListParams,
  type WatchVideo,
} from "@/lib/watch/media";
import { WatchedChannels } from "./channels";

type KindFilter = "any" | VideoKind | "unclassified";
type StateFilter = "default" | "open" | "wishlisted" | "acquiring" | "acquired" | "deferred" | "dismissed" | "all";

const KIND_OPTIONS: { value: KindFilter; label: string }[] = [
  { value: "any", label: "All kinds" },
  ...VIDEO_KINDS.map((k) => ({ value: k as KindFilter, label: VIDEO_KIND_LABELS[k] })),
  { value: "unclassified", label: "Unclassified" },
];

const STATE_OPTIONS: { value: StateFilter; label: string }[] = [
  { value: "default", label: "Everything but dismissed" },
  { value: "open", label: "Not decided yet" },
  { value: "wishlisted", label: "Saved for later" },
  { value: "acquiring", label: "Downloading" },
  { value: "acquired", label: "Downloaded" },
  { value: "deferred", label: "Waiting" },
  { value: "dismissed", label: "Dismissed" },
  { value: "all", label: "All" },
];

const ACTION_LABELS: Partial<Record<VideoAction, string>> = { wishlist: "Save for later", acquire: "Download", dismiss: "Dismiss" };

function links(video: WatchVideo): string | null {
  const statuses = Object.values(video.link_statuses ?? {});
  const confirmed = statuses.filter((s) => s === "confirmed").length;
  const suggested = statuses.filter((s) => s === "suggested").length;
  if (confirmed) return confirmed === 1 ? "The video of a song in your library" : `The video of ${confirmed} songs in your library`;
  if (suggested) return suggested === 1 ? "Possibly the video of a song in your library (waits for review)" : `Possibly the video of ${suggested} songs in your library`;
  return null;
}

export function VideoRow({ video }: { video: WatchVideo }) {
  const queryClient = useQueryClient();
  const act = useMutation({
    mutationFn: (action: Exclude<VideoAction, "view_source" | "link" | "unlink">) => videosApi.act(video.id, action),
    onSuccess: (updated, action) => {
      toast.success(action === "dismiss" ? "Dismissed" : action === "wishlist" ? "Saved for later" : updated.state === "acquired" ? "Already downloaded" : "Downloading the video");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: watchKeys.videos }),
  });
  const state = video.state ? VIDEO_STATE_INFO[video.state] : null;
  const linked = links(video);
  const buttons = (["wishlist", "acquire", "dismiss"] as const).filter((a) => video.actions.includes(a));
  return (
    <li className="grid min-w-0 gap-2 p-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start" data-testid="watch-video">
      <div className="grid min-w-0 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {video.url ? (
            <a href={video.url} target="_blank" rel="noopener noreferrer" className="inline-flex min-w-0 items-center gap-1 rounded-sm font-medium underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
              <span className="truncate">{video.title}</span> <ExternalLink className="size-3 shrink-0" aria-hidden />
            </a>
          ) : (
            <span className="min-w-0 truncate font-medium">{video.title}</span>
          )}
          <ToneBadge tone="neutral">{video.kind ? VIDEO_KIND_LABELS[video.kind] : "Unclassified"}</ToneBadge>
          {state && <ToneBadge tone={state.tone}>{state.label}</ToneBadge>}
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
          {video.channel && <span>{video.channel}</span>}
          <span>
            · found {formatRelativeTime(video.discovered_at)}
            <span className="sr-only"> (dated by when Sonara found it; videos have no release dates)</span>
          </span>
          {video.duration ? <span>· {formatDuration(video.duration)}</span> : null}
          <span>· {video.origin === "artist" ? "an artist you monitor" : "a channel you watch"}</span>
          {video.policy && <span>· {VIDEO_POLICY_INFO[video.policy].label}</span>}
        </p>
        {linked && <p className="text-xs text-muted-foreground">{linked}</p>}
        {video.message && <p className="text-xs text-muted-foreground">{video.message}</p>}
      </div>
      {buttons.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {buttons.map((action) => (
            <Button key={action} size="sm" variant="outline" disabled={act.isPending} onClick={() => act.mutate(action)} aria-label={`${ACTION_LABELS[action]}: ${video.title}`}>
              {ACTION_LABELS[action]}
            </Button>
          ))}
        </div>
      )}
    </li>
  );
}

export function DiscoveredVideos() {
  const [kind, setKind] = useState<KindFilter>("any");
  const [state, setState] = useState<StateFilter>("default");
  const params: VideoListParams = { kind: kind === "any" ? undefined : kind, state: state === "default" ? undefined : state, limit: 30 };
  const list = useInfiniteQuery({
    queryKey: mediaKeys.videos(params),
    queryFn: ({ pageParam }) => videosApi.list({ ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const videos = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid gap-3">
      <div className="grid gap-3 sm:grid-cols-2 md:max-w-xl">
        <FormField label="Kind">{(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={KIND_OPTIONS} />}</FormField>
        <FormField label="Show">{(control) => <SelectField {...control} value={state} onValueChange={setState} options={STATE_OPTIONS} />}</FormField>
      </div>
      {list.isPending ? (
        <LoadingRegion label="Loading videos">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the videos" onRetry={() => void list.refetch()} />
      ) : videos.length === 0 ? (
        <EmptyState
          icon={Film}
          title="No music videos here yet"
          description="Videos appear when a channel you watch uploads one, or when Sonara finds one of a song by an artist you monitor with videos on."
        />
      ) : (
        <>
          <ul className="divide-y rounded-xl border" aria-label="Discovered videos">
            {videos.map((v) => (
              <VideoRow key={v.id} video={v} />
            ))}
          </ul>
          {list.hasNextPage && (
            <div>
              <Button variant="outline" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                Show more
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function MusicVideosPage() {
  const user = useCurrentUser();
  const canMonitor = hasPermission(user, "collections.use");
  return (
    <div className="grid gap-8" data-testid="watch-videos">
      <p className="max-w-prose text-sm text-muted-foreground">
        Music videos found for the channels you watch and the artists you monitor, newest first. Videos have no reliable release dates, so they’re listed by when Sonara found them. Nothing is
        downloaded unless you chose that for a channel or an artist.
      </p>
      {canMonitor && (
        <section aria-labelledby="watched-channels" className="grid gap-3">
          <h2 id="watched-channels" className="text-base font-semibold">
            Watched channels
          </h2>
          <WatchedChannels />
        </section>
      )}
      <section aria-labelledby="discovered-videos" className="grid gap-3">
        <h2 id="discovered-videos" className="text-base font-semibold">
          Discovered videos
        </h2>
        <DiscoveredVideos />
      </section>
    </div>
  );
}
