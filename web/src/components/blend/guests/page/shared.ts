"use client";

/** Sonara Blend (Phase 42), guests (BQ): the playlist query and what a failed call means, for every part of the page. */
import { infiniteQueryOptions, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { accessClosed, accessEnded, guestApi, guestKeys, retryGuest, type GuestMe } from "@/lib/blend/guest-client";
import type { GuestSession } from "@/lib/blend/guest-session";

/** The playlist, page by page. A new playlist is a new query, so its pages never mix with the old one's. */
export function guestTracksQuery(session: GuestSession, me: GuestMe) {
  return infiniteQueryOptions({
    queryKey: guestKeys.tracks(session.ref, me.playlist_at),
    queryFn: ({ pageParam, signal }) => guestApi.tracks(session.token, pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next,
    retry: retryGuest,
  });
}

/** Access that ended or closed shows on the page itself; everything else is said once. */
export function useGuestFailure(session: GuestSession): (error: unknown, fallback: string) => void {
  const queryClient = useQueryClient();
  return (error, fallback) => {
    if (accessEnded(error) || accessClosed(error)) void queryClient.invalidateQueries({ queryKey: guestKeys.me(session.ref) });
    else toast.error(errorMessage(error, fallback));
  };
}
