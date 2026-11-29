"use client";

import { useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Clapperboard, Download, ExternalLink, EyeOff, Headphones, MoreHorizontal, Pause, Play, Search, ThumbsDown, ThumbsUp, UserPlus, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { DiscoveryCandidate, DiscoveryFeedbackAction, WishlistEntry } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { candidateActions, confidenceWords, WISHLIST_STATUS } from "@/lib/discovery/external";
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
        const done = await discoveryApi.findSource(entry.id);
        refresh();
        if (done.status === "source_available") toast.success("Found a source. It’s on your wishlist, ready to request.");
        else toast.info(done.message || `${WISHLIST_STATUS[done.status]?.label ?? done.status}.`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t look for sources."));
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
    feedback: async (c: DiscoveryCandidate, action: DiscoveryFeedbackAction, subject: "recording" | "artist" = "recording") => {
      const key = subject === "artist" ? c.recording.artists[0] : c.recording.id;
      const label = subject === "artist" ? c.recording.artists[0] : `${c.recording.title} — ${c.recording.artists.join(", ")}`;
      try {
        await discoveryApi.feedback({ subject, key, action, label });
        void queryClient.invalidateQueries({ queryKey: ["discover", "feedback"] });
        if (["not_interested", "hide", "heard", "own"].includes(action)) onGone?.(c);
        toast.success(
          action === "hide"
            ? `${label} won’t be suggested again.`
            : action === "not_interested"
              ? "Got it, not for you."
              : action === "more"
                ? "More like this."
                : action === "less"
                  ? "Less like this."
                  : action === "heard"
                    ? "Marked as heard."
                    : "Marked as owned.",
        );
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
            {has("video") && c.local_track && (
              <DropdownMenuItem onSelect={() => openMetadata({ kind: "videos", trackId: c.local_track!.id, title: c.local_track!.title })}>
                <Clapperboard aria-hidden /> Watch the music video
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
            {has("follow_artist") && artist && (
              <DropdownMenuItem onSelect={() => void actions.follow(artist)}>
                <UserPlus aria-hidden /> Follow {artist}
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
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
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {r.duration_ms ? <span className="sr-only">{formatDuration(r.duration_ms / 1000)}</span> : null}
    </article>
  );
}
