"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserCheck, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { type ArtistMonitoring, monitoringKeys } from "@/lib/collections/monitoring";

export const FOLLOWING_KEY = ["me", "following"] as const;

/** Follow a library artist: their new releases appear in Discover. Following and monitoring are independent:
 * unfollowing keeps monitoring (Sonara Watch, Phase 37). */
export function FollowButton({ artistId, name }: { artistId: string; name: string }) {
  const queryClient = useQueryClient();
  const canStream = hasPermission(useCurrentUser(), "library.stream");
  const following = useQuery({ queryKey: FOLLOWING_KEY, queryFn: discoveryApi.following, enabled: canStream });
  const entry = following.data?.items.find((f) => f.artist_id === artistId);
  const toggle = useMutation({
    mutationFn: async (): Promise<unknown> => (entry ? discoveryApi.unfollow(entry.id) : discoveryApi.follow({ artist_id: artistId })),
    onSuccess: () => {
      // The artist page's monitoring, when loaded: unfollowing an artist you monitor keeps monitoring them.
      const monitored = queryClient.getQueryData<ArtistMonitoring>(monitoringKeys.artist(artistId))?.monitored ?? false;
      void queryClient.invalidateQueries({ queryKey: FOLLOWING_KEY });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] }); // followed artists are listed in Your Library
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.artist(artistId) });
      void queryClient.invalidateQueries({ queryKey: ["watch", "artists"] });
      toast.success(entry ? (monitored ? `You no longer follow ${name}. Sonara keeps monitoring their releases.` : `You no longer follow ${name}.`) : `Following ${name}. New releases appear in Discover.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  if (!canStream || following.isPending) return null;
  return (
    <Button variant="outline" className="h-11 rounded-full px-4" aria-pressed={Boolean(entry)} onClick={() => toggle.mutate()} disabled={toggle.isPending} data-testid="follow-artist">
      {entry ? <UserCheck aria-hidden /> : <UserPlus aria-hidden />} {entry ? "Following" : "Follow"}
    </Button>
  );
}
