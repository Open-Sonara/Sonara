"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Clapperboard, Download, ExternalLink, EyeOff, Heart, HeartOff, Headphones, ListMusic, MoreHorizontal, Pause, Play, Search, Tags, ThumbsDown, ThumbsUp, UserPlus, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { DiscoveryCandidate, DiscoveryFeedbackAction, Playlist, WishlistEntry } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { candidateActions, candidateGenres, confidenceWords, DISMISSING_FEEDBACK, feedbackMessage, WISHLIST_STATUS } from "@/lib/discovery/external";
import { invalidatePlaylist, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { addablePlaylists } from "@/lib/playlists/sharing";
import { youtubeEmbedUrl } from "@/lib/videos/videos";
import { formatDuration } from "@/lib/utils/format";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { usePlayerStore } from "@/stores/player-store";

/** One preview at a time: the services' 30-second clips in a plain <audio>; the main player pauses. */
export function usePreview() {
  const ref = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  useEffect(
    () => () => {
      ref.current?.pause();
      ref.current?.remove();
    },
    [],
  );
  const toggle = (id: string, url: string) => {
    if (!ref.current) {
      // A hidden element in the page (not a detached Audio), so the preview is inspectable and tidy.
      const el = document.createElement("audio");
      el.hidden = true;
      el.preload = "none";
      el.dataset.testid = "preview-audio";
      el.addEventListener("ended", () => setPlaying(null));
      el.addEventListener("pause", () => setPlaying(null));
      document.body.appendChild(el);
      ref.current = el;
    }
    const a = ref.current;
    if (playing === id) {
      a.pause();
      return;
    }
    usePlayerStore.getState().pause();
    a.src = url;
    void a.play().then(
      () => setPlaying(id),
      () => {
        setPlaying(null);
        toast.error("The preview couldn’t be played.");
      },
    );
    setPlaying(id);
  };
  return { playing, toggle, audio: ref };
}

const WISHLIST_TOAST: Record<string, string> = {
  awaiting_approval: "Requested; it waits for an administrator’s approval.",
  queued: "Requested; it’s in the download queue.",
  processing: "Requested; it’s downloading.",
  source_available: "Found a source. Request it from your wishlist.",
  added: "It’s in your library already.",
};

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Follow a background source search until it is done (about a minute at most), then say what it found. */
async function awaitSearch(entryId: string, title: string): Promise<WishlistEntry | null> {
  const id = toast.loading(`Searching sources for “${title}”…`);
  for (let i = 0; i < 30; i++) {
    await sleep(2000);
    const entry = (await discoveryApi.wishlist()).items.find((e) => e.id === entryId);
    if (!entry || entry.status !== "searching") {
      if (entry?.status === "source_available") toast.success("Found an authorized source. It’s on your wishlist, ready to request.", { id });
      else toast.info(entry?.message || "No authorized source has it.", { id });
      return entry ?? null;
    }
  }
  toast.info("Still searching. The result will show on your wishlist.", { id });
  return null;
}

/** Wishlist, acquire, find sources, follow and feedback for suggestions; caches are refreshed afterwards. */
export function useCandidateActions(onGone?: (candidate: DiscoveryCandidate) => void) {
  const queryClient = useQueryClient();
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] });
    void queryClient.invalidateQueries({ queryKey: ["discover", "external"] });
  };
  const wishlist = async (c: DiscoveryCandidate): Promise<WishlistEntry | null> => {
    try {
      const entry = await discoveryApi.addWishlist({ recording_id: c.recording.id });
      refresh();
      return entry;
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add it to your wishlist."));
      return null;
    }
  };
  return {
    wishlist: async (c: DiscoveryCandidate) => {
      if (await wishlist(c)) toast.success(`“${c.recording.title}” is on your wishlist.`);
    },
    acquire: async (c: DiscoveryCandidate) => {
      const entry = await wishlist(c);
      if (!entry) return;
      try {
        const done = await discoveryApi.acquire(entry.id);
        refresh();
        if (done.status === "unavailable") toast.info(done.message || "No authorized source has it.");
        else toast.success(WISHLIST_TOAST[done.status] ?? `Status: ${WISHLIST_STATUS[done.status]?.label ?? done.status}.`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t request it."));
      }
    },
    findSource: async (c: DiscoveryCandidate) => {
      const entry = await wishlist(c);
      if (!entry) return;
      try {
        const started = await discoveryApi.findSource(entry.id);
        refresh();
        if (started.status === "searching") await awaitSearch(entry.id, c.recording.title);
        else toast.info(started.message || `${WISHLIST_STATUS[started.status]?.label ?? started.status}.`);
        refresh();
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t look for sources."));
      }
    },
    addToPlaylist: async (c: DiscoveryCandidate, playlist: Pick<Playlist, "id" | "name">) => {
      try {
        const done = await discoveryApi.addExternalEntry(playlist.id, c.recording.id);
        invalidatePlaylist(queryClient, playlist.id);
        toast.success(done.in_library ? `Added to “${playlist.name}”.` : `Added to “${playlist.name}”. It shows as not in your library until the music arrives.`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t add it to the playlist."));
      }
    },
    follow: async (name: string) => {
      try {
        await discoveryApi.follow({ name });
        void queryClient.invalidateQueries({ queryKey: ["me", "following"] });
        toast.success(`Following ${name}. New releases appear in Discover.`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t follow the artist."));
      }
    },
    feedback: async (c: DiscoveryCandidate, action: DiscoveryFeedbackAction, subject: "recording" | "artist" | "genre" = "recording", genre?: string) => {
      const key = subject === "artist" ? c.recording.artists[0] : subject === "genre" ? (genre ?? "") : c.recording.id;
      const label = subject === "artist" ? c.recording.artists[0] : subject === "genre" ? (genre ?? "") : `${c.recording.title} — ${c.recording.artists.join(", ")}`;
      try {
        await discoveryApi.feedback({ subject, key, action, label });
        void queryClient.invalidateQueries({ queryKey: ["discover", "feedback"] });
        // Hiding an artist or a genre dismisses more than this card on the server: reload the sections too.
        if (subject !== "recording") void queryClient.invalidateQueries({ queryKey: ["discover", "external"] });
        if (subject === "artist" || (subject === "recording" && DISMISSING_FEEDBACK.includes(action))) onGone?.(c);
        toast.success(feedbackMessage(action, label, subject));
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t save that."));
      }
    },
  };
}

/** Where a suggestion comes from and why, in the server's own words. */
function WhyPopover({ c }: { c: DiscoveryCandidate }) {
  if (c.reasons.length === 0 && c.recording.links.length === 0) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="xs" variant="ghost" className="h-6 px-1.5 text-xs" aria-label={`Why “${c.recording.title}”?`}>
          Why?
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 text-sm" data-testid="candidate-why">
        {c.reasons.length > 0 && (
          <ul className="grid list-disc gap-1 pl-4">
            {c.reasons.map((r, i) => (
              <li key={`${r.code}-${i}`}>{r.text}</li>
            ))}
          </ul>
        )}
        {c.recording.links.length > 0 && (
          <p className="mt-2 text-xs text-muted-foreground">
            From{" "}
            {c.recording.links.map((l, i) => (
              <span key={l.url}>
                {i > 0 && ", "}
                <a href={l.url} target="_blank" rel="noopener noreferrer" className="underline-offset-4 hover:underline">
                  {l.name}
                </a>
              </span>
            ))}
          </p>
        )}
      </PopoverContent>
    </Popover>
  );
}

/** The music video MusicBrainz links to a recording found outside the library, in YouTube's own embedded player. */
function RecordingVideoDialog({ c, onClose }: { c: DiscoveryCandidate; onClose: () => void }) {
  const videos = useQuery({ queryKey: ["discover", "videos", c.recording.id], queryFn: () => discoveryApi.recordingVideos(c.recording.id), staleTime: 600_000 });
  const first = videos.data?.items[0];
  const src = first && typeof window !== "undefined" ? youtubeEmbedUrl(first.embed_url, 0, window.location.origin) : null;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-2xl" data-testid="recording-video">
        <DialogHeader>
          <DialogTitle className="truncate">{c.recording.title}</DialogTitle>
          <DialogDescription>The music video MusicBrainz links to this recording, played by YouTube.</DialogDescription>
        </DialogHeader>
        {videos.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            Looking it up on MusicBrainz…
          </p>
        ) : videos.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(videos.error, "Couldn’t look up the video.")}
          </p>
        ) : !src ? (
          <p className="text-sm text-muted-foreground">{videos.data?.reason ?? "No music video is linked to this recording."}</p>
        ) : (
          <div className="grid gap-2">
            <div className="aspect-video w-full overflow-hidden rounded-lg bg-black">
              <iframe
                src={src}
                title={`Video: ${c.recording.title}`}
                className="size-full border-0"
                allow="autoplay; encrypted-media; picture-in-picture; fullscreen"
                allowFullScreen
                referrerPolicy="strict-origin-when-cross-origin"
                data-testid="recording-video-embed"
              />
            </div>
            <a href={first!.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-4 hover:underline">
              <ExternalLink className="size-3" aria-hidden /> Open on YouTube
            </a>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** "Add to playlist ▸": your playlists that take additions; the recording shows as not in your library until it is. */
function AddToPlaylistMenu({ c, actions }: { c: DiscoveryCandidate; actions: ReturnType<typeof useCandidateActions> }) {
  const playlists = usePlaylistsIndex();
  const own = addablePlaylists(playlists.data?.playlists ?? []).filter((p) => p.kind !== "smart");
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>
        <ListMusic aria-hidden /> Add to playlist
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent className="max-h-80 w-60 overflow-y-auto">
        {playlists.isPending ? (
          <DropdownMenuLabel className="font-normal text-muted-foreground">Loading playlists…</DropdownMenuLabel>
        ) : own.length === 0 ? (
          <DropdownMenuLabel className="font-normal text-muted-foreground">No playlists you can add to</DropdownMenuLabel>
        ) : (
          own.map((p) => (
            <DropdownMenuItem key={p.id} onSelect={() => void actions.addToPlaylist(c, p)}>
              <span className="truncate">{p.name}</span>
            </DropdownMenuItem>
          ))
        )}
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  );
}

/** A suggestion from a service: artwork, details, whether you have it, sources, reasons and what you can do. */
export function CandidateCard({ c, preview, actions }: { c: DiscoveryCandidate; preview: ReturnType<typeof usePreview>; actions: ReturnType<typeof useCandidateActions> }) {
  const user = useCurrentUser();
  const openMetadata = useMetadataDialogStore((s) => s.open);
  const available = candidateActions(c, { canAcquire: hasPermission(user, "acquisition.request") });
  const has = (a: (typeof available)[number]) => available.includes(a);
  const findDemo = useDemoRestriction("acquisition");
  const r = c.recording;
  const playing = preview.playing === c.id;
  const artist = r.artists[0];
  const genres = candidateGenres(c);
  const [watching, setWatching] = useState(false);
  return (
    <article className="grid min-w-0 content-start gap-2" data-testid="candidate-card" aria-label={`${r.title} by ${r.artists.join(", ")}`}>
      <div className="relative">
        <Artwork src={r.artwork_url} alt="" className="aspect-square w-full" rounded="rounded-xl" sizes="(min-width: 1024px) 200px, 45vw" />
        {has("preview") && (
          <Button
            size="icon"
            className="absolute right-2 bottom-2 rounded-full shadow-lg"
            aria-label={playing ? `Stop the preview of ${r.title}` : `Preview ${r.title}`}
            aria-pressed={playing}
            onClick={() => preview.toggle(c.id, r.preview_url!)}
            data-testid="candidate-preview"
          >
            {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
          </Button>
        )}
      </div>
      <div className="grid min-w-0 gap-0.5">
        <p className="truncate text-sm font-medium" title={r.title}>
          {r.title}
        </p>
        <p className="truncate text-xs text-muted-foreground">{[r.artists.join(", "), r.album, r.release_year].filter(Boolean).join(" · ")}</p>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-1">
        {c.local_track ? (
          <Link href={`/tracks/${c.local_track.id}`} className="rounded-full border border-success/40 bg-success/10 px-2 py-px text-[0.7rem] font-medium text-success hover:underline">
            In your library
          </Link>
        ) : (
          <ToneBadge tone="neutral" className="text-[0.7rem]">
            Not in your library
          </ToneBadge>
        )}
        {c.wishlisted && <ToneBadge tone="good" className="text-[0.7rem]">On your wishlist</ToneBadge>}
        {c.confidence !== null && c.related_track_id && <span className="text-[0.7rem] text-muted-foreground">{confidenceWords(c.confidence)}</span>}
      </div>
      <p className="truncate text-xs text-muted-foreground" data-testid="candidate-reason" title={c.reasons.map((x) => x.text).join(" ")}>
        {c.reasons[0]?.text}
      </p>
      <div className="flex items-center gap-1">
        {has("wishlist") && (
          <Button size="icon-sm" variant="ghost" aria-label={`Save ${r.title} to your wishlist`} onClick={() => void actions.wishlist(c)}>
            <BookmarkPlus aria-hidden />
          </Button>
        )}
        <WhyPopover c={c} />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" className="ml-auto" aria-label={`More for ${r.title}`}>
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-60">
            {r.links.map((l) => (
              <DropdownMenuItem key={l.url} asChild>
                <a href={l.url} target="_blank" rel="noopener noreferrer">
                  <ExternalLink aria-hidden /> Open in {l.name}
                </a>
              </DropdownMenuItem>
            ))}
            {has("video") && (
              <DropdownMenuItem onSelect={() => (c.local_track ? openMetadata({ kind: "videos", trackId: c.local_track.id, title: c.local_track.title }) : setWatching(true))}>
                <Clapperboard aria-hidden /> {c.local_track ? "Watch the music video" : "Find the music video"}
              </DropdownMenuItem>
            )}
            {has("acquire") && (
              <DropdownMenuItem onSelect={() => void actions.acquire(c)}>
                <Download aria-hidden /> Request it
              </DropdownMenuItem>
            )}
            {has("find_source") && (
              <DropdownMenuItem onSelect={() => void actions.findSource(c)} disabled={Boolean(findDemo)}>
                <Search aria-hidden /> Find a source
                {findDemo && <span className="ml-auto text-xs text-muted-foreground">{findDemo}</span>}
              </DropdownMenuItem>
            )}
            {has("add_to_playlist") && <AddToPlaylistMenu c={c} actions={actions} />}
            {has("follow_artist") && artist && (
              <DropdownMenuItem onSelect={() => void actions.follow(artist)}>
                <UserPlus aria-hidden /> Follow {artist}
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={() => void actions.feedback(c, "like")}>
              <Heart aria-hidden /> Like
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void actions.feedback(c, "dislike")}>
              <HeartOff aria-hidden /> Dislike
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void actions.feedback(c, "more")}>
              <ThumbsUp aria-hidden /> More like this
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void actions.feedback(c, "less")}>
              <ThumbsDown aria-hidden /> Less like this
            </DropdownMenuItem>
            {has("heard") && (
              <DropdownMenuItem onSelect={() => void actions.feedback(c, "heard")}>
                <Headphones aria-hidden /> I’ve heard it
              </DropdownMenuItem>
            )}
            {has("own") && (
              <DropdownMenuItem onSelect={() => void actions.feedback(c, "own")}>
                <Check aria-hidden /> I own it already
              </DropdownMenuItem>
            )}
            <DropdownMenuItem onSelect={() => void actions.feedback(c, "not_interested")}>
              <X aria-hidden /> Not interested
            </DropdownMenuItem>
            {has("hide_artist") && artist && (
              <DropdownMenuItem onSelect={() => void actions.feedback(c, "hide", "artist")}>
                <EyeOff aria-hidden /> Hide {artist}
              </DropdownMenuItem>
            )}
            {has("hide_genre") &&
              genres.map((g) => (
                <DropdownMenuItem key={g} onSelect={() => void actions.feedback(c, "hide", "genre", g)}>
                  <Tags aria-hidden /> Hide the genre {g}
                </DropdownMenuItem>
              ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {watching && <RecordingVideoDialog c={c} onClose={() => setWatching(false)} />}
      {r.duration_ms ? <span className="sr-only">{formatDuration(r.duration_ms / 1000)}</span> : null}
    </article>
  );
}
