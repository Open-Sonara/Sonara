"use client";

/**
 * Sonara Insights (Phase 43, 58.12): the tracks of an album the library doesn't have, with what the rest of Sonara offers for
 * a song that is missing: the wishlist, and for people who may request downloads, asking for it.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Download } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { WISHLIST_STATUS } from "@/lib/discovery/external";
import type { AlbumMissingTrack, AlbumPage } from "@/lib/insights/w2/types";
import { plural } from "@/lib/insights/w2/words";
import { formatDuration } from "@/lib/utils/format";
import { Part, Quiet, TextLink } from "../w2/parts";

const keyOf = (t: AlbumMissingTrack) => `${t.disc ?? 1}-${t.number ?? t.title}`;

export function MissingTracks({ data }: { data: AlbumPage }) {
  const { expected, owned, provisional, tracks } = data.missing;
  const queryClient = useQueryClient();
  const mayRequest = hasPermission(useCurrentUser(), "acquisition.request");
  const [asked, setAsked] = useState<Record<string, string>>({});
  const ask = useMutation({
    mutationFn: async ({ track, request }: { track: AlbumMissingTrack; request: boolean }) => {
      const entry = await discoveryApi.addWishlist({ title: track.title!, artists: data.album.detail ? [data.album.detail] : [], album: data.album.label });
      return request ? await discoveryApi.acquire(entry.id) : entry;
    },
    onSuccess: (entry, { track, request }) => {
      const label = WISHLIST_STATUS[entry.status]?.label ?? "On your wishlist";
      setAsked((now) => ({ ...now, [keyOf(track)]: request ? label : "On your wishlist" }));
      if (request && entry.status === "unavailable") toast.info(entry.message || "No authorized source has it. It stays on your wishlist.");
      else toast.success(request ? `“${track.title}” was requested.` : `“${track.title}” is on your wishlist.`);
    },
    onError: (error, { request }) => toast.error(errorMessage(error, request ? "Couldn’t request it." : "Couldn’t add it to your wishlist.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] }),
  });
  if (expected === null) return null;
  const missing = tracks.filter((t) => !t.unverified);
  const unsure = tracks.length - missing.length;
  const several = new Set(tracks.map((t) => t.disc ?? 1)).size > 1;
  const source = provisional ? "This rests on the track count in your files’ tags." : "Compared with the tracklist of this edition.";
  if (tracks.length === 0) return owned >= expected ? null : <Quiet>The library has {owned} of {expected} tracks of this album, and it isn’t known which are missing. {source}</Quiet>;
  return (
    <Part title="Missing from the library" description={unsure > 0 ? `Of the ${plural(expected, "track")} on this edition’s tracklist, ${missing.length === 1 ? "one is" : `${missing.length} are`} missing. ${unsure === 1 ? "One more may" : `${unsure} more may`} be here already, but nobody confirmed the match.` : <>The library has {owned} of {plural(expected, "track")}. {source}</>} testId="album-missing">
      {missing.length > 0 && (
        <ul className="min-w-0 rounded-2xl border bg-card px-4" aria-label="Missing tracks">
          {missing.map((t) => {
            const key = keyOf(t);
            const name = t.title ?? `Track ${t.number ?? "?"}`;
            const busy = ask.isPending && keyOf(ask.variables.track) === key;
            return (
              <li key={key} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 border-b py-2 text-sm last:border-b-0">
                <span className="w-9 shrink-0 text-muted-foreground tabular-nums">{several ? `${t.disc ?? 1}.${t.number ?? ""}` : (t.number ?? "")}</span>
                <span className="min-w-0 flex-1 basis-40 break-words">
                  <bdi>{name}</bdi>
                  {t.bonus && <span className="text-muted-foreground"> (bonus track)</span>}
                </span>
                {t.duration_ms !== null && <span className="shrink-0 text-muted-foreground tabular-nums">{formatDuration(t.duration_ms / 1000)}</span>}
                {t.title && (
                  <span className="flex min-h-8 shrink-0 items-center gap-1" role={asked[key] ? "status" : undefined}>
                    {asked[key] ? (
                      <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                        <Check className="size-4" aria-hidden /> {asked[key]}
                      </span>
                    ) : (
                      <>
                        <Button variant="ghost" size="sm" disabled={busy} aria-label={`Add ${name} to your wishlist`} onClick={() => ask.mutate({ track: t, request: false })}>
                          <BookmarkPlus aria-hidden /> Wishlist
                        </Button>
                        {mayRequest && (
                          <Button variant="outline" size="sm" disabled={busy} aria-label={`Request ${name}`} onClick={() => ask.mutate({ track: t, request: true })}>
                            <Download aria-hidden /> Request
                          </Button>
                        )}
                      </>
                    )}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {unsure > 0 && data.album.id && (
        <p className="text-sm text-muted-foreground">
          <TextLink href={`/albums/${data.album.id}`}>Confirm what is here on the album’s page</TextLink>
        </p>
      )}
    </Part>
  );
}
