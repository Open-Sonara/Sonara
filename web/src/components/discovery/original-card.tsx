"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Download, ExternalLink, ListPlus, Pause, Play, Search, Sparkles, X } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { DemoAware } from "@/components/demo/demo-reason";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { discoveryApi, playlistsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack, OriginalInfo } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { confidenceWords, originalModeText, WISHLIST_STATUS } from "@/lib/discovery/external";
import { formatDuration } from "@/lib/utils/format";
import { CandidateCard, useCandidateActions, usePreview } from "./external-items";

const originalKey = (trackId: string) => ["tracks", trackId, "original"] as const;

/** Playlists you can add to that hold this track (Phase 22: asked of the server directly). */
function useEditablePlaylistsWith(trackId: string, enabled: boolean) {
  const list = useQuery({ queryKey: ["tracks", trackId, "playlists", "editable"], queryFn: () => tracksApi.playlists(trackId, true), enabled, staleTime: 60_000 });
  return list.data?.items ?? [];
}

/**
 * The original of an alternative version: linked when it's in the library; otherwise what services offer, with
 * preview, wishlist, request and search. Originals never replace versions in playlists; adding one is explicit.
 */
export function OriginalRecordingCard({ track, versionType, fallback = null }: { track: ApiTrack; versionType: string | null; fallback?: ReactNode }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const info = useQuery({ queryKey: originalKey(track.id), queryFn: () => discoveryApi.original(track.id), retry: false });
  const preview = usePreview();
  const set = (next: OriginalInfo) => queryClient.setQueryData(originalKey(track.id), next);
  const search = useMutation({
    mutationFn: () => discoveryApi.searchOriginal(track.id),
    onSuccess: (next) => {
      set(next);
      toast[next.candidates.length ? "success" : "info"](next.candidates.length ? "Found candidates on your services." : next.status === "in_library" ? "The original is in your library." : "Nothing found on your services yet.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t search the services.")),
  });
  const act = useMutation({
    mutationFn: ({ action, candidateId }: { action: "wishlist" | "acquire" | "dismiss" | "always"; candidateId?: string }) => discoveryApi.originalAction(track.id, action, candidateId),
    onSuccess: (next, v) => {
      set(next);
      void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] });
      toast.success(
        v.action === "always"
          ? `Originals of ${versionType?.toLowerCase() ?? "this kind"} will be acquired automatically.`
          : v.action === "dismiss"
            ? "Dismissed."
            : v.action === "acquire"
              ? `Requested: ${WISHLIST_STATUS[next.wishlist?.status ?? ""]?.label ?? "on your wishlist"}.`
              : "On your wishlist.",
      );
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  const findSource = useMutation({
    mutationFn: async (candidateId: string) => {
      const next = await discoveryApi.originalAction(track.id, "wishlist", candidateId);
      if (next.wishlist) await discoveryApi.findSource(next.wishlist.id);
      return discoveryApi.original(track.id);
    },
    onSuccess: (next) => {
      set(next);
      void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] });
      toast.info(next.wishlist?.status === "source_available" ? "Found a source; request it from your wishlist." : next.wishlist?.message || "No authorized source has it yet.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t look for sources.")),
  });
  const original = info.data?.original_track ?? info.data?.wishlist?.track ?? null;
  const playlists = useEditablePlaylistsWith(track.id, Boolean(original));
  const addTo = useMutation({
    mutationFn: (playlistId: string) => playlistsApi.addTracks(playlistId, { track_ids: [original!.id] }),
    onSuccess: () => toast.success("Added the original to the playlist; the version stays."),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it.")),
  });
  if (info.isPending) return <Skeleton className="h-24" />;
  if (info.isError || !info.data || info.data.status === "not_a_version") return <>{fallback}</>;
  const d = info.data;
  if (d.status === "in_library" && original) {
    return (
      <div className="grid gap-2 rounded-xl border bg-card p-3" data-testid="original-in-library">
        <p className="text-sm">
          The original,{" "}
          <Link href={`/tracks/${original.id}`} className="font-medium underline-offset-4 hover:underline">
            {original.title}
          </Link>
          {original.artists.length ? ` by ${original.artists.map((a) => a.name).join(", ")}` : ""}, is in your library.
        </p>
        {playlists.length > 0 && <AddOriginal playlists={playlists} onAdd={(id) => addTo.mutate(id)} busy={addTo.isPending} />}
      </div>
    );
  }
  const candidates = d.candidates;
  return (
    <div className="grid gap-3 rounded-xl border border-dashed p-3" data-testid="original-missing">
      <div className="grid gap-0.5">
        <p className="text-sm">
          <span className="font-medium">{d.title ?? "The original"}</span>
          {d.artist ? ` by ${d.artist}` : ""} isn’t in your library.
        </p>
        <p className="text-xs text-muted-foreground" data-testid="original-mode">
          {originalModeText(d.mode, versionType)}
        </p>
      </div>
      {d.wishlist && (
        <p className="flex flex-wrap items-center gap-2 text-xs">
          <ToneBadge tone={WISHLIST_STATUS[d.wishlist.status]?.tone ?? "neutral"}>{WISHLIST_STATUS[d.wishlist.status]?.label ?? d.wishlist.status}</ToneBadge>
          <Link href="/wishlist" className="underline-offset-4 hover:underline">
            On your wishlist
          </Link>
          {d.wishlist.message && <span className="text-muted-foreground">{d.wishlist.message}</span>}
        </p>
      )}
      {candidates.length === 0 ? (
        <p className="text-sm text-muted-foreground">No candidate found on your services yet.</p>
      ) : (
        <ul className="grid gap-2" data-testid="original-candidates">
          {candidates.map((c) => {
            const r = c.recording;
            return (
              <li key={c.id} className="flex min-w-0 flex-wrap items-start gap-3 rounded-lg bg-muted/40 p-2" data-testid="original-candidate">
                <Artwork src={r.artwork_url} alt="" className="size-16" rounded="rounded-lg" sizes="64px" />
                <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
                  <p className="truncate text-sm font-medium">{r.title}</p>
                  <p className="truncate text-xs text-muted-foreground">{[r.artists.join(", "), r.album, r.release_year, r.genres[0], r.duration_ms ? formatDuration(r.duration_ms / 1000) : null].filter(Boolean).join(" · ")}</p>
                  <p className="text-xs text-muted-foreground">
                    {[confidenceWords(c.confidence), r.links.map((l) => l.name).join(", ")].filter(Boolean).join(" · ")}
                  </p>
                </div>
                <div className="flex flex-wrap gap-1">
                  {r.preview_url && (
                    <Button size="sm" variant="outline" aria-pressed={preview.playing === c.id} onClick={() => preview.toggle(c.id, r.preview_url!)} data-testid="original-preview">
                      {preview.playing === c.id ? <Pause aria-hidden /> : <Play aria-hidden />} Preview
                    </Button>
                  )}
                  {!c.wishlisted && (
                    <Button size="sm" variant="outline" onClick={() => act.mutate({ action: "wishlist", candidateId: c.id })} disabled={act.isPending}>
                      <BookmarkPlus aria-hidden /> Wishlist
                    </Button>
                  )}
                  {canAcquire && (
                    <Button size="sm" variant="outline" onClick={() => act.mutate({ action: "acquire", candidateId: c.id })} disabled={act.isPending}>
                      <Download aria-hidden /> Request
                    </Button>
                  )}
                  <DemoAware feature="acquisition">
                    {(demo) => (
                      <Button size="sm" variant="ghost" onClick={() => findSource.mutate(c.id)} disabled={findSource.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]}>
                        <Search aria-hidden /> Find a source
                      </Button>
                    )}
                  </DemoAware>
                  {r.links[0] && (
                    <Button asChild size="sm" variant="ghost">
                      <a href={r.links[0].url} target="_blank" rel="noopener noreferrer">
                        <ExternalLink aria-hidden /> {r.links[0].name}
                      </a>
                    </Button>
                  )}
                  <Button size="icon-sm" variant="ghost" aria-label={`Dismiss ${r.title}`} onClick={() => act.mutate({ action: "dismiss", candidateId: c.id })} disabled={act.isPending}>
                    <X aria-hidden />
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <DemoAware feature="shared_changes">
          {(demo) => (
            <Button size="sm" variant="outline" onClick={() => search.mutate()} disabled={search.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]}>
              <Search aria-hidden /> {search.isPending ? "Searching…" : "Search now"}
            </Button>
          )}
        </DemoAware>
        {versionType && d.mode !== "auto" && canAcquire && (
          <Button size="sm" variant="ghost" onClick={() => act.mutate({ action: "always" })} disabled={act.isPending}>
            <Sparkles aria-hidden /> Always acquire originals of {versionType.toLowerCase()}
          </Button>
        )}
        <Button asChild size="sm" variant="ghost">
          <Link href="/settings/discovery">Settings for originals</Link>
        </Button>
      </div>
    </div>
  );
}

function AddOriginal({ playlists, onAdd, busy }: { playlists: { id: string; name: string }[]; onAdd: (id: string) => void; busy: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="add-original">
      <span className="text-muted-foreground">This version is in playlists you can add to; originals never replace it.</span>
      {playlists.map((p) => (
        <Button key={p.id} size="sm" variant="outline" disabled={busy} onClick={() => onAdd(p.id)}>
          <ListPlus aria-hidden /> Add the original to “{p.name}”
        </Button>
      ))}
    </div>
  );
}

/** Reverse discovery on an original's page: versions of it found on services. */
export function ExternalVersions({ trackId }: { trackId: string }) {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: ["tracks", trackId, "versions", "external"], queryFn: () => discoveryApi.externalVersions(trackId), retry: false });
  const preview = usePreview();
  const actions = useCandidateActions(() => void queryClient.invalidateQueries({ queryKey: ["tracks", trackId, "versions", "external"] }));
  const items = list.data?.items ?? [];
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="external-versions-title" className="grid gap-3" data-testid="external-versions">
      <h2 id="external-versions-title" className="text-base font-semibold">
        Other versions on services
      </h2>
      <div className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-5">
        {items.map((c) => (
          <CandidateCard key={c.id} c={c} preview={preview} actions={actions} />
        ))}
      </div>
    </section>
  );
}
