"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Download, ExternalLink, EyeOff, ListPlus, Pause, Play, RotateCcw, Search, SearchCheck, Sparkles, X } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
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
import { identityText, recordingRefText } from "@/lib/discovery/missing-originals";
import { formatDuration } from "@/lib/utils/format";
import { ChooseOriginalDialog } from "./choose-original";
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
  const [choosing, setChoosing] = useState(false);
  const set = (next: OriginalInfo) => queryClient.setQueryData(originalKey(track.id), next);
  const search = useMutation({
    mutationFn: () => discoveryApi.searchOriginal(track.id),
    onSuccess: (next) => {
      set(next);
      toast[next.candidates.length ? "success" : "info"](next.candidates.length ? "Found candidates on your services." : next.status === "in_library" ? "The original is in your library." : "Nothing found on your services yet.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t search the services.")),
  });
  const canReview = hasPermission(user, "metadata.edit");
  const act = useMutation({
    mutationFn: ({ action, candidateId }: { action: OriginalCardAction; candidateId?: string }) => discoveryApi.originalAction(track.id, action, candidateId),
    onSuccess: (next, v) => {
      set(next);
      void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] });
      void queryClient.invalidateQueries({ queryKey: ["missing-originals"] });
      toast.success(
        v.action === "always"
          ? `Originals of ${versionType?.toLowerCase() ?? "this kind"} will be acquired automatically.`
          : v.action === "acquire"
            ? `Requested: ${WISHLIST_STATUS[next.wishlist?.status ?? ""]?.label ?? "on your wishlist"}.`
            : ORIGINAL_ACTION_DONE[v.action],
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
  const ignored = d.record_status === "ignored";
  const history = [recordingRefText("Earliest known", d.earliest), recordingRefText("Best known", d.best_known), recordingRefText("Made from", d.direct_source)].filter((x): x is string => Boolean(x));
  return (
    <div className="grid gap-3 rounded-xl border border-dashed p-3" data-testid="original-missing">
      <div className="grid gap-0.5">
        <p className="text-sm">
          <span className="font-medium">{d.title ?? "The original"}</span>
          {d.artist ? ` by ${d.artist}` : ""} isn’t in your library.
        </p>
        {d.identity && <p className="text-xs text-muted-foreground" data-testid="original-identity">{identityText(d.identity)}.</p>}
        <p className="text-xs text-muted-foreground" data-testid="original-mode">
          {ignored ? "Sonara stopped looking for this original." : originalModeText(d.mode, versionType)}
        </p>
        {history.length > 0 && (
          <ul className="mt-1 grid gap-0.5 text-xs text-muted-foreground" aria-label="Recordings of the song">
            {history.map((h) => (
              <li key={h}>{h}</li>
            ))}
          </ul>
        )}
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
                    {[confidenceWords(c.confidence), d.confirmed && c === candidates[0] ? "Confirmed by a person" : null, r.links.map((l) => l.name).join(", ")].filter(Boolean).join(" · ")}
                  </p>
                  {c.reasons.length > 1 && (
                    <ul className="text-xs text-muted-foreground" aria-label={`Why ${r.title} matches`}>
                      {c.reasons.slice(1, 4).map((reason) => (
                        <li key={reason.code + reason.text}>{reason.text}</li>
                      ))}
                    </ul>
                  )}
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
                  {canReview && !(d.confirmed && c === candidates[0]) && (
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ action: "confirm", candidateId: c.id })} disabled={act.isPending} aria-label={`This is the original: ${r.title}`}>
                      <Check aria-hidden /> This is the original
                    </Button>
                  )}
                  {canReview && (
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ action: "reject", candidateId: c.id })} disabled={act.isPending}>
                      <X aria-hidden /> Not the original
                    </Button>
                  )}
                  <Button size="icon-sm" variant="ghost" aria-label={`Hide ${r.title} for you`} title="Not this one (for you)" onClick={() => act.mutate({ action: "dismiss", candidateId: c.id })} disabled={act.isPending}>
                    <EyeOff aria-hidden />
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
        {canReview && (
          <Button size="sm" variant="outline" onClick={() => setChoosing(true)} data-testid="choose-original">
            <SearchCheck aria-hidden /> Choose the original
          </Button>
        )}
        {versionType && d.mode !== "auto" && canAcquire && (
          <Button size="sm" variant="ghost" onClick={() => act.mutate({ action: "always" })} disabled={act.isPending}>
            <Sparkles aria-hidden /> Always acquire originals of {versionType.toLowerCase()}
          </Button>
        )}
        {canReview && (
          <Button size="sm" variant="ghost" onClick={() => act.mutate({ action: ignored ? "unignore" : "ignore" })} disabled={act.isPending}>
            {ignored ? <RotateCcw aria-hidden /> : <EyeOff aria-hidden />} {ignored ? "Look for it again" : "Stop looking for it"}
          </Button>
        )}
        <Button asChild size="sm" variant="ghost">
          <Link href="/settings/discovery">Settings for originals</Link>
        </Button>
        <Button asChild size="sm" variant="ghost">
          <Link href="/library/missing-originals">All missing originals</Link>
        </Button>
      </div>
      {choosing && (
        <ChooseOriginalDialog
          trackId={track.id}
          versionTitle={track.title}
          title={d.title}
          artist={d.artist}
          onClose={() => setChoosing(false)}
          onChosen={(next) => {
            set(next);
            void queryClient.invalidateQueries({ queryKey: ["missing-originals"] });
            void queryClient.invalidateQueries({ queryKey: ["tracks", track.id] });
            toast.success(next.status === "in_library" ? "Linked to the original." : "Chosen as the original.");
          }}
        />
      )}
    </div>
  );
}

type OriginalCardAction = "wishlist" | "acquire" | "dismiss" | "always" | "confirm" | "reject" | "ignore" | "unignore";

const ORIGINAL_ACTION_DONE: Record<OriginalCardAction, string> = {
  wishlist: "On your wishlist.",
  acquire: "Requested.",
  dismiss: "Hidden for you.",
  always: "Saved.",
  confirm: "Chosen as the original.",
  reject: "Rejected for everyone.",
  ignore: "Sonara stopped looking for this original.",
  unignore: "Sonara will look for this original again.",
};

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

/**
 * Versions of this song found on services (not in the library): reverse discovery's suggestions, or a search made
 * here with "Find versions on services". Only versions that name the original artist are offered.
 */
export function ExternalVersions({ trackId }: { trackId: string }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const key = ["tracks", trackId, "versions", "external"] as const;
  const list = useQuery({ queryKey: key, queryFn: () => discoveryApi.externalVersions(trackId), retry: false });
  const preview = usePreview();
  const actions = useCandidateActions(() => void queryClient.invalidateQueries({ queryKey: key }));
  const search = useMutation({
    mutationFn: () => discoveryApi.searchVersions(trackId),
    onSuccess: (out) => {
      queryClient.setQueryData(key, out);
      toast[out.items.length ? "success" : "info"](out.items.length ? `Found ${out.items.length} version${out.items.length === 1 ? "" : "s"} on your services.` : "No other versions found on your services.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t search the services.")),
  });
  const items = list.data?.items ?? [];
  if (!hasPermission(user, "library.stream")) return null;
  return (
    <section aria-labelledby="external-versions-title" className="grid gap-3" data-testid="external-versions">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="external-versions-title" className="text-base font-semibold">
          Other versions on services{items.length > 0 ? ` (${items.length})` : ""}
        </h2>
        <DemoAware feature="shared_changes">
          {(demo) => (
            <Button size="sm" variant="outline" className="ml-auto" onClick={() => search.mutate()} disabled={search.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="find-versions">
              <Search aria-hidden /> {search.isPending ? "Searching…" : "Find versions on services"}
            </Button>
          )}
        </DemoAware>
      </div>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">None found yet. A search uses your reverse discovery types (or covers, nightcore, remixes and other common ones) and skips types you excluded.</p>
      ) : (
        <div className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-5">
          {items.map((c) => (
            <CandidateCard key={c.id} c={c} preview={preview} actions={actions} />
          ))}
        </div>
      )}
    </section>
  );
}
