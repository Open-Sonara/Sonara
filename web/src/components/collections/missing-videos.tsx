"use client";

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Clapperboard, Download, Search } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { experienceApi, experienceKeys, formatBytes, VIDEO_KINDS, type VideoItem, type VideoKind, type VideoParams, type VideoState } from "@/lib/collections/experience";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const STATES: { value: VideoState; label: string }[] = [
  { value: "missing", label: "No video yet" },
  { value: "suggested", label: "Suggestions to review" },
  { value: "no_copy", label: "No local copy" },
  { value: "all", label: "All recordings" },
];

const KIND_LABELS: Record<VideoKind, string> = {
  official: "Official music video",
  lyric: "Lyric video",
  live: "Live performance",
  acoustic: "Acoustic video",
  visualizer: "Visualizer",
  user: "User-selected video",
  alternate: "Alternate music video",
};

const ITEM_STATE: Record<VideoItem["state"], { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  missing: { label: "No video", tone: "bad" },
  suggested: { label: "Suggestions to review", tone: "warning" },
  no_copy: { label: "No local copy", tone: "neutral" },
  complete: { label: "Has a video", tone: "good" },
};

function Summary({ kinds }: { kinds: VideoKind[] }) {
  const summary = useQuery({ queryKey: experienceKeys.videoSummary({ kind: kinds }), queryFn: () => experienceApi.videoSummary({ kind: kinds }) });
  if (summary.isPending) return <ListSkeleton rows={1} />;
  if (summary.isError) return <ErrorState error={summary.error} title="Couldn’t load the video numbers" onRetry={() => void summary.refetch()} />;
  const s = summary.data;
  const limits = s.limits;
  return (
    <section aria-label="Video completeness" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="videos-summary">
      <p className="text-sm">
        <span className="text-2xl font-semibold tabular-nums" data-testid="videos-percent">
          {s.percent === null ? "Not applicable" : `${s.percent} %`}
        </span>{" "}
        of {s.counts.recordings.toLocaleString("en-US")} recordings have a confirmed video
        {kinds.length ? ` (${kinds.map((k) => KIND_LABELS[k].toLowerCase()).join(", ")})` : ""}. This is separate from audio completeness: a missing video never makes an album
        incomplete unless a collection asks for videos.
      </p>
      <ul className="flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted-foreground">
        <li>{s.counts.missing.toLocaleString("en-US")} without a video</li>
        <li>{s.counts.suggested.toLocaleString("en-US")} with suggestions to review</li>
        <li>{s.counts.no_local_copy.toLocaleString("en-US")} without a local copy</li>
      </ul>
      {!limits.enabled ? (
        <p className="text-sm text-muted-foreground">Music videos are turned off on this server.</p>
      ) : (
        <p className="text-sm text-muted-foreground">
          Video storage: {formatBytes(limits.used_bytes)} of {formatBytes(limits.quota_bytes)}. Downloaded videos: {formatBytes(limits.downloaded_bytes)}
          {limits.collections_cap_bytes !== null ? ` of the ${formatBytes(limits.collections_cap_bytes)} Collections may use` : ""}. Your automatic video downloads:{" "}
          <Link href="/settings/videos" className="underline underline-offset-4">
            {s.auto_acquire === "never" ? "off" : s.auto_acquire}
          </Link>
          .
        </p>
      )}
    </section>
  );
}

function VideoRow({ item, canDownload }: { item: VideoItem; canDownload: boolean }) {
  const queryClient = useQueryClient();
  const keep = useMutation({
    mutationFn: (videoId: string) => experienceApi.downloadVideo(videoId),
    onSuccess: (r) => {
      toast.success(r.created ? "Downloading the video" : "This video is already being downloaded");
      void queryClient.invalidateQueries({ queryKey: ["collections", "videos"] });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t download the video.")),
  });
  const state = ITEM_STATE[item.state];
  const missingCopy = item.confirmed.find((v) => v.source_kind === "youtube" && !v.local_copy);
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-3" data-testid="video-row">
      <div className="grid min-w-0 gap-0.5">
        <span className="truncate font-medium">{item.title}</span>
        <span className="truncate text-xs text-muted-foreground">
          {[item.artist, item.album].filter(Boolean).join(" · ")}
          {item.confirmed.length > 0 && ` · ${item.confirmed.map((v) => v.kind_label).join(", ")}`}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
        {item.suggested > 0 && (
          <Link href="/library/videos" className="text-sm underline underline-offset-4">
            Review {item.suggested} suggestion{item.suggested === 1 ? "" : "s"}
          </Link>
        )}
        {missingCopy && canDownload && (
          <Button variant="outline" size="sm" onClick={() => keep.mutate(missingCopy.video_id)} disabled={keep.isPending} aria-label={`Download the video of ${item.title}`}>
            <Download aria-hidden /> Download
          </Button>
        )}
      </div>
    </li>
  );
}

/** `/collections/videos` (§51.16): owned recordings without music videos, suggestions to review and copies to keep. */
export function MissingVideos() {
  const user = useCurrentUser();
  const canDownload = hasPermission(user, "acquisition.request");
  const searchId = useId();
  const [state, setState] = useState<VideoState>("missing");
  const [kind, setKind] = useState<VideoKind | "any">("any");
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 300);
  const kinds = kind === "any" ? [] : [kind];
  const params: VideoParams = { state, kind: kinds, ...(q ? { q } : {}), limit: 50 };
  const list = useInfiniteQuery({
    queryKey: experienceKeys.videos(params),
    queryFn: ({ pageParam }) => experienceApi.videos({ ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-4" data-testid="missing-videos">
      <h2 className="text-xl font-semibold">Missing videos</h2>
      <Summary kinds={kinds} />
      <div className="flex flex-wrap items-end gap-2">
        <SelectField aria-label="Show" className="w-52" value={state} onValueChange={setState} options={STATES} />
        <SelectField
          aria-label="Kind of video"
          className="w-56"
          value={kind}
          onValueChange={setKind}
          options={[{ value: "any", label: "Any kind of video" }, ...VIDEO_KINDS.map((k) => ({ value: k, label: KIND_LABELS[k] }))]}
        />
        <div className="grid min-w-48 flex-1 gap-1">
          <Label htmlFor={searchId} className="sr-only">
            Search recordings
          </Label>
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input id={searchId} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search recordings" className="pl-8" />
          </div>
        </div>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={5} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the recordings" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Clapperboard} title={q ? `Nothing matches “${q}”` : "Nothing here"} description="Every recording in this view has what you asked for." />
      ) : (
        <>
          <ul className="grid divide-y rounded-2xl border bg-card">
            {items.map((item) => (
              <VideoRow key={item.track_id} item={item} canDownload={canDownload} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
    </div>
  );
}
