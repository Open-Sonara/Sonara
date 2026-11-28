"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, Link2, Play, ScanSearch, Star, Trash2, Upload, X } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { servicesApi, videosApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { VideoLink } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { providerName } from "@/lib/services/services";
import { openVideo } from "@/lib/videos/switch";
import { uploadVideo } from "@/lib/videos/upload";
import { offsetText, VIDEO_KIND_LABELS, VIDEO_SOURCE_LABELS, videoKindLabel, videoLinkSource } from "@/lib/videos/videos";
import { VideoCaptions } from "./video-captions";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";

export const trackVideosKey = (trackId: string) => ["videos", "track", trackId] as const;

function Thumb({ link }: { link: VideoLink }) {
  const v = link.video;
  const src = v.thumbnail_artwork_id ? `/api/v1/artwork/${encodeURIComponent(v.thumbnail_artwork_id)}?size=256` : v.thumbnail_url;
  return <Artwork src={src} alt="" sizes="128px" className="aspect-video w-28 shrink-0" rounded="rounded-lg" />;
}

/** One video linked to a track, with what this user may do with it. */
export function VideoLinkRow({ trackId, link, onChanged }: { trackId: string; link: VideoLink; onChanged: () => void }) {
  const user = useCurrentUser();
  const canEdit = hasPermission(user, "metadata.edit");
  const canAcquire = hasPermission(user, "acquisition.request");
  const v = link.video;
  const [offset, setOffset] = useState(link.sync_offset_ms);
  const [same, setSame] = useState(link.same_recording);
  const update = useMutation({
    mutationFn: (body: Parameters<typeof videosApi.update>[2]) => videosApi.update(trackId, v.id, body),
    onSuccess: onChanged,
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const unlink = useMutation({ mutationFn: () => videosApi.unlink(trackId, v.id), onSuccess: onChanged, onError: (error) => toast.error(errorMessage(error, "Couldn’t remove the video.")) });
  const keep = useMutation({
    mutationFn: () => videosApi.download(v.id),
    onSuccess: (r) => toast.success(r.created ? "A local copy is being made (see Downloads)." : "A local copy is already being made."),
    onError: (error) =>
      toast.error(isApiError(error) && error.code === "not_authorized" ? error.message || "Copies can only be made from sources an administrator authorized." : errorMessage(error, "Couldn’t request a local copy.")),
  });
  const syncDirty = offset !== link.sync_offset_ms || same !== link.same_recording;
  const offsetError = !Number.isFinite(offset) || Math.abs(offset) > 600_000 ? "Use −600,000 to 600,000 ms." : null;
  return (
    <li className={cn("grid min-w-0 gap-3 rounded-xl border bg-card p-3", link.status === "rejected" && "border-dashed")} data-testid="video-link">
      <div className="flex min-w-0 gap-3">
        <Thumb link={link} />
        <div className="grid min-w-0 flex-1 content-start gap-1">
          <p className="text-sm font-medium break-words">{v.title}</p>
          <ul className="flex flex-wrap items-center gap-1 text-[0.7rem]" aria-label="About this video">
            <li className="rounded-full border px-2 py-px">{videoKindLabel(v.kind)}</li>
            {v.official && <li className="rounded-full border border-brand/40 bg-brand/10 px-2 py-px text-brand-text">Official</li>}
            <li className="rounded-full border px-2 py-px text-muted-foreground">{VIDEO_SOURCE_LABELS[v.source] ?? v.source}</li>
            {link.status === "suggested" && <li className="rounded-full border border-warning/50 px-2 py-px text-warning">Suggested{link.confidence !== null ? ` · ${Math.round(link.confidence * 100)}%` : ""}</li>}
            {link.status === "rejected" && <li className="rounded-full border px-2 py-px">Rejected</li>}
            {link.is_default && <li className="rounded-full border px-2 py-px">Default</li>}
            {v.local_copy && <li className="rounded-full border px-2 py-px text-muted-foreground">Local copy</li>}
          </ul>
          <p className="text-xs text-muted-foreground">
            {[v.channel, v.duration_ms ? formatDuration(v.duration_ms / 1000) : null, link.same_recording ? `same recording (${offsetText(link.sync_offset_ms)})` : "a different version"].filter(Boolean).join(" · ")}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Button size="sm" onClick={() => openVideo(trackId, link)} aria-label={`Play the video “${v.title}”`} data-testid="video-play">
          <Play aria-hidden /> Play
        </Button>
        {canEdit && link.status === "suggested" && (
          <>
            <Button size="sm" variant="outline" onClick={() => update.mutate({ status: "confirmed" })} disabled={update.isPending} aria-label={`Confirm “${v.title}”`}>
              <Check aria-hidden /> Confirm
            </Button>
            <Button size="sm" variant="ghost" onClick={() => update.mutate({ status: "rejected" })} disabled={update.isPending} aria-label={`Reject “${v.title}”`}>
              <X aria-hidden /> Reject
            </Button>
          </>
        )}
        {canEdit && link.status === "confirmed" && !link.is_default && (
          <Button size="sm" variant="ghost" onClick={() => update.mutate({ is_default: true })} disabled={update.isPending} aria-label={`Make “${v.title}” the default video`}>
            <Star aria-hidden /> Set as default
          </Button>
        )}
        {canAcquire && v.source === "youtube" && !v.local_copy && (
          <Button size="sm" variant="ghost" onClick={() => keep.mutate()} disabled={keep.isPending} aria-label={`Keep a local copy of “${v.title}”`}>
            <Download aria-hidden /> Keep a local copy
          </Button>
        )}
        {canEdit && (
          <Button size="sm" variant="ghost" className="text-destructive" onClick={() => unlink.mutate()} disabled={unlink.isPending} aria-label={`Remove “${v.title}” from this track`}>
            <Trash2 aria-hidden /> Remove
          </Button>
        )}
      </div>
      {(v.source === "local" || v.source === "upload") && <VideoCaptions video={v} canEdit={canEdit} onChanged={onChanged} />}
      {canEdit && link.status !== "rejected" && (
        <details className="rounded-lg border bg-background/40 px-3 py-2">
          <summary className="cursor-pointer text-xs font-medium">Sync with the audio</summary>
          <div className="mt-2 grid gap-2">
            <div className="flex items-start gap-2">
              <Checkbox id={`same-${v.id}`} checked={same} onCheckedChange={(c) => setSame(c === true)} className="mt-0.5" />
              <Label htmlFor={`same-${v.id}`} className="grid gap-0.5 font-normal">
                <span className="text-sm">The same recording as the track</span>
                <span className="text-xs text-muted-foreground">Only then does switching keep your place. Videos with intros or other arrangements aren’t.</span>
              </Label>
            </div>
            <FormField label="Offset" hint="Video time = audio time + offset. Positive when the video has a longer intro." error={offsetError}>
              {(control) => <NumberInput {...control} className="max-w-40" value={offset} onValueChange={setOffset} suffix="ms" disabled={!same} />}
            </FormField>
            <div>
              <Button size="sm" variant="outline" disabled={!syncDirty || Boolean(offsetError) || update.isPending} onClick={() => update.mutate({ same_recording: same, sync_offset_ms: Math.round(offset) })}>
                Save sync
              </Button>
            </div>
          </div>
        </details>
      )}
    </li>
  );
}

function AddVideo({ trackId, onChanged }: { trackId: string; onChanged: () => void }) {
  const [url, setUrl] = useState("");
  const [kind, setKind] = useState("official");
  const [progress, setProgress] = useState<number | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const add = useMutation({
    mutationFn: () => videosApi.addLink(trackId, { url: url.trim(), kind }),
    onSuccess: () => {
      setUrl("");
      toast.success("Video linked.");
      onChanged();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t link that video.")),
  });
  const match = useMutation({
    mutationFn: () => videosApi.match(trackId),
    onSuccess: () => {
      toast.success("Looking for videos in the background. Suggestions appear here.");
      window.setTimeout(onChanged, 5000);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the search.")),
  });
  const upload = async (f: File) => {
    setProgress(0);
    try {
      await uploadVideo(f, trackId, setProgress);
      toast.success("Uploaded and linked.");
      onChanged();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t upload the video."));
    } finally {
      setProgress(null);
      if (file.current) file.current.value = "";
    }
  };
  const source = videoLinkSource(url);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (source) add.mutate();
  };
  return (
    <div className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="add-video">
      <form onSubmit={submit} noValidate className="flex flex-wrap items-end gap-2">
        <FormField
          label="Video link"
          className="min-w-56 flex-1"
          error={url.trim() && !source ? "Paste a YouTube, Vimeo (vimeo.com/…) or Dailymotion (dailymotion.com/video/… or dai.ly/…) link." : null}
          hint={source ? `${VIDEO_SOURCE_LABELS[source]} video` : "YouTube, Vimeo or Dailymotion. Each plays in its own player."}
        >
          {(control) => <Input {...control} type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.youtube.com/watch?v=… or https://vimeo.com/…" autoComplete="off" spellCheck={false} />}
        </FormField>
        <FormField label="Kind" className="w-40">
          {(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={Object.entries(VIDEO_KIND_LABELS).filter(([k]) => k !== "user").map(([value, label]) => ({ value, label }))} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!source || add.isPending}>
          <Link2 aria-hidden /> {add.isPending ? "Linking…" : "Link"}
        </Button>
      </form>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={() => match.mutate()} disabled={match.isPending}>
          <ScanSearch aria-hidden /> Find videos
        </Button>
        <input
          ref={file}
          type="file"
          accept="video/mp4,video/webm,video/quicktime,video/x-m4v,video/x-matroska,.mkv"
          className="sr-only"
          id={`upload-${trackId}`}
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) void upload(f);
          }}
        />
        <Button variant="outline" size="sm" asChild disabled={progress !== null}>
          <label htmlFor={`upload-${trackId}`} className="cursor-pointer">
            <Upload aria-hidden /> Upload a file
          </label>
        </Button>
        {progress !== null && (
          <div className="flex min-w-40 flex-1 items-center gap-2" aria-live="polite">
            <Progress value={Math.round(progress * 100)} aria-label="Upload progress" className="h-2" />
            <span className="text-xs tabular-nums">{Math.round(progress * 100)}%</span>
          </div>
        )}
      </div>
      <p className="text-xs text-muted-foreground">MP4, WebM, MOV or MKV. Files browsers can’t play directly are converted once, in the background.</p>
    </div>
  );
}

export function TrackVideosPanel({ trackId }: { trackId: string }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canEdit = hasPermission(user, "metadata.edit");
  const [rejected, setRejected] = useState(false);
  const videos = useQuery({ queryKey: [...trackVideosKey(trackId), rejected], queryFn: () => videosApi.forTrack(trackId, rejected) });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: trackVideosKey(trackId) });
  return (
    <div className="grid min-w-0 gap-3" data-testid="track-videos">
      {videos.isPending ? (
        <Skeleton className="h-28" />
      ) : videos.isError ? (
        <ErrorState error={videos.error} title="Couldn’t load the videos" onRetry={() => void videos.refetch()} />
      ) : videos.data.items.length === 0 ? (
        <EmptyState title="No videos for this track" description={canEdit ? "Link a YouTube, Vimeo or Dailymotion video, find matches or upload a file below." : "None has been linked yet."} />
      ) : (
        <ul className="grid gap-2">
          {videos.data.items.map((link) => (
            <VideoLinkRow key={`${link.video.id}-${link.status}-${link.sync_offset_ms}-${link.same_recording}`} trackId={trackId} link={link} onChanged={refresh} />
          ))}
        </ul>
      )}
      {canEdit && (
        <div className="flex items-center gap-2">
          <Checkbox id={`rejected-${trackId}`} checked={rejected} onCheckedChange={(v) => setRejected(v === true)} />
          <Label htmlFor={`rejected-${trackId}`} className="text-sm font-normal">
            Show rejected suggestions
          </Label>
        </div>
      )}
      {canEdit && <AddVideo trackId={trackId} onChanged={refresh} />}
    </div>
  );
}

export function TrackIdentifiersPanel({ trackId }: { trackId: string }) {
  const ids = useQuery({ queryKey: ["tracks", "identifiers", trackId], queryFn: () => servicesApi.identifiers(trackId) });
  if (ids.isPending) return <Skeleton className="h-24" />;
  if (ids.isError) return <ErrorState error={ids.error} title="Couldn’t load the identifiers" onRetry={() => void ids.refetch()} />;
  const d = ids.data;
  return (
    <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]" data-testid="track-identifiers">
      <dt className="text-muted-foreground">ISRC</dt>
      <dd className="font-mono break-all">{d.isrc ?? "—"}</dd>
      <dt className="text-muted-foreground">MusicBrainz recording</dt>
      <dd className="break-all">
        {d.musicbrainz_recording_id ? (
          <a href={`https://musicbrainz.org/recording/${encodeURIComponent(d.musicbrainz_recording_id)}`} target="_blank" rel="noreferrer" className="font-mono underline-offset-4 hover:underline">
            {d.musicbrainz_recording_id}
          </a>
        ) : (
          "—"
        )}
      </dd>
      <dt className="text-muted-foreground">Fingerprint</dt>
      <dd>{d.fingerprinted ? "Fingerprinted" : "Not fingerprinted yet"}</dd>
      <dt className="text-muted-foreground">At other services</dt>
      <dd>
        {d.external_ids.length === 0 ? (
          <span className="text-muted-foreground">None known yet. They’re remembered from imports and downloads.</span>
        ) : (
          <ul className="grid gap-1">
            {d.external_ids.map((x) => (
              <li key={`${x.provider}-${x.id}`} className="flex min-w-0 flex-wrap gap-x-2">
                <span className="font-medium">{providerName(x.provider)}</span>
                {x.url ? (
                  <a href={x.url} target="_blank" rel="noreferrer" className="font-mono text-xs break-all underline-offset-4 hover:underline">
                    {x.id}
                  </a>
                ) : (
                  <span className="font-mono text-xs break-all">{x.id}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </dd>
    </dl>
  );
}

/** Videos and identifiers for one track, opened from its menu. */
export function TrackExtrasDialog({ trackId, title, tab, onClose }: { trackId: string; title: string; tab: "videos" | "identifiers"; onClose: () => void }) {
  const [current, setCurrent] = useState(tab);
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="track-extras">
        <DialogHeader>
          <DialogTitle className="break-words">{title}</DialogTitle>
          <DialogDescription>Music videos for this track, and its identifiers at other services.</DialogDescription>
        </DialogHeader>
        <Tabs value={current} onValueChange={(v) => setCurrent(v as typeof current)} className="min-w-0 gap-4">
          <TabsList>
            <TabsTrigger value="videos">Videos</TabsTrigger>
            <TabsTrigger value="identifiers">Identifiers</TabsTrigger>
          </TabsList>
          <TabsContent value="videos" className="min-w-0">
            <TrackVideosPanel trackId={trackId} />
          </TabsContent>
          <TabsContent value="identifiers" className="min-w-0">
            <TrackIdentifiersPanel trackId={trackId} />
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
