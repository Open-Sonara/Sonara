"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, LogOut, Users } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Playlist } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { activitySentence } from "@/lib/playlists/activity";
import { personName, playlistAffordances } from "@/lib/playlists/sharing";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PersonAvatar } from "./share-dialog";

/** The playlist's history as plain sentences, newest first. */
export function PlaylistActivityPanel({ playlistId }: { playlistId: string }) {
  const { user } = useAuth();
  const activity = useInfiniteQuery({
    queryKey: queryKeys.playlistActivity(playlistId),
    queryFn: ({ pageParam }) => playlistsApi.activity(playlistId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  if (activity.isPending) {
    return (
      <div className="grid gap-2" aria-hidden>
        {Array.from({ length: 4 }, (_, i) => (
          <Skeleton key={i} className="h-10" />
        ))}
      </div>
    );
  }
  if (activity.isError) return <ErrorState error={activity.error} title="Couldn’t load the activity" onRetry={() => void activity.refetch()} />;
  const items = activity.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <EmptyState icon={History} title="No activity yet" description="Changes to this playlist show up here." />;
  return (
    <div className="grid gap-3">
      <ol className="grid gap-1" aria-label="Playlist activity" data-testid="playlist-activity">
        {items.map((item) => (
          <li key={item.id} className="flex min-w-0 items-start gap-3 rounded-lg px-2 py-2">
            {item.actor ? <PersonAvatar person={item.actor} /> : <span className="grid size-8 shrink-0 place-items-center rounded-full bg-muted" aria-hidden />}
            <div className="grid min-w-0 gap-0.5">
              <p className="text-sm text-pretty break-words">{activitySentence(item, user?.id)}</p>
              <time className="text-xs text-muted-foreground" dateTime={item.updated_at} title={formatDateTime(item.updated_at)}>
                {formatRelativeTime(item.updated_at)}
              </time>
            </div>
          </li>
        ))}
      </ol>
      {activity.hasNextPage && (
        <Button variant="outline" className="justify-self-center" disabled={activity.isFetchingNextPage} onClick={() => void activity.fetchNextPage()}>
          {activity.isFetchingNextPage ? "Loading…" : "Show older activity"}
        </Button>
      )}
    </div>
  );
}

/** Who has access (for the owner and members), with "Leave playlist" for members. */
export function PlaylistMembersPanel({ playlist, onManage }: { playlist: Playlist; onManage?: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const a = playlistAffordances(playlist.access);
  const [leaving, setLeaving] = useState(false);
  const members = useQuery({ queryKey: queryKeys.playlistMembers(playlist.id), queryFn: () => playlistsApi.members(playlist.id), enabled: a.canSeeMembers });
  const leave = useMutation({
    mutationFn: () => playlistsApi.removeMember(playlist.id, user!.id),
    onSuccess: () => {
      invalidatePlaylist(queryClient);
      queryClient.removeQueries({ queryKey: queryKeys.playlist(playlist.id) });
      toast.success(`You left “${playlist.name}”`);
      router.push("/library?tab=playlists");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t leave the playlist.")),
  });
  if (!a.canSeeMembers) return null;
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center gap-2">
        {a.canShare && onManage && (
          <Button variant="outline" onClick={onManage}>
            <Users aria-hidden /> Manage sharing
          </Button>
        )}
        {a.canLeave && (
          <Button variant="outline" onClick={() => setLeaving(true)}>
            <LogOut aria-hidden /> Leave playlist
          </Button>
        )}
      </div>
      {members.isPending ? (
        <Skeleton className="h-32" />
      ) : members.isError ? (
        <ErrorState error={members.error} title="Couldn’t load who has access" onRetry={() => void members.refetch()} />
      ) : (
        <ul className="grid gap-1" aria-label="People with access" data-testid="playlist-members">
          <li className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-2">
            <PersonAvatar person={members.data.owner} />
            <span className="min-w-0 flex-1 truncate text-sm font-medium">{personName(members.data.owner)}</span>
            <Badge variant="secondary">Owner</Badge>
          </li>
          {members.data.members.map((m) => (
            <li key={m.user.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-lg px-2 py-2">
              <PersonAvatar person={m.user} />
              <span className="grid min-w-0 flex-1 basis-32">
                <span className="truncate text-sm font-medium">
                  {personName(m.user)}
                  {m.user.id === user?.id ? " (you)" : ""}
                </span>
                {m.role === "collaborator" && (
                  <span className="truncate text-xs text-muted-foreground">
                    {[m.can_remove ? "removes anyone’s tracks" : "removes their own tracks", m.can_reorder ? "reorders" : null].filter(Boolean).join(" · ")}
                  </span>
                )}
              </span>
              <Badge variant="outline">{m.role === "collaborator" ? "Can edit" : "Can view"}</Badge>
            </li>
          ))}
        </ul>
      )}
      {playlist.visibility === "private" && a.canShare && (members.data?.members.length ?? 0) > 0 && (
        <p className="text-xs text-muted-foreground">The playlist is private, so these people can’t open it until you share it again.</p>
      )}
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title={`Leave “${playlist.name}”?`}
        description={`It disappears from your library. ${personName(playlist.owner)} can share it with you again.`}
        confirmLabel="Leave playlist"
        destructive
        onConfirm={() => leave.mutateAsync().then(() => undefined)}
      />
    </div>
  );
}
