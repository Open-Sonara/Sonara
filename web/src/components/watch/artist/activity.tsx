"use client";

/**
 * Sonara Watch (Phase 37), WS: where this artist appears as a featured artist, remixer, producer, composer or in other credits (`GET /watch/artist-activity?artist_id=`), and targets that watch those roles. Owned by WS.
 *
 * Everything shown is stored data (no provider request on opening the page). Compilations are listed apart and never
 * count as the artist's work; uploader and source-channel credits never appear. Roles are watched only when the person
 * chooses them (a credit-role target); collaborators are listed, never followed or monitored for them.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { formatRelativeTime } from "@/lib/utils/format";
import { type ArtistActivity, CREDIT_ROLE_LABELS, CREDIT_ROLES, type CreditRole, sourcesApi, sourcesKeys } from "@/lib/watch/sources";
import { ChoiceGroup, useCanMonitor } from "../sources/shared";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

function roleText(role: string | null): string {
  return role ? (CREDIT_ROLE_LABELS[role as CreditRole] ?? role.replace(/_/g, " ")) : "Credited";
}

/** The appearances in a line each: "Summer Lights · Featured · 2026-11-30". */
export function appearanceText(a: ArtistActivity["appearances"][number]): string {
  return [roleText(a.role), a.date, a.source === "library" ? "in your library" : null].filter(Boolean).join(" · ");
}

function WatchRoles({ artistId, name, activity }: { artistId: string; name: string; activity: ArtistActivity }) {
  const queryClient = useQueryClient();
  const [roles, setRoles] = useState<CreditRole[] | null>(null);
  const chosen = roles ?? activity.roles_watched;
  const save = useMutation({
    mutationFn: async (): Promise<void> => {
      if (!activity.target_id) await sourcesApi.create({ kind: "credit_role", subject: { artist_id: artistId }, filters: { roles: chosen } });
      else if (chosen.length) await sourcesApi.update(activity.target_id, { filters: { roles: chosen } });
      else await sourcesApi.archive(activity.target_id);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sourcesKeys.all });
      setRoles(null);
      toast.success(chosen.length ? `Watching ${name}’s credits as ${chosen.map((r) => CREDIT_ROLE_LABELS[r].toLowerCase()).join(", ")}.` : `Stopped watching ${name}’s credits.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save.")),
  });
  const unchanged = roles === null || (roles.length === activity.roles_watched.length && roles.every((r) => activity.roles_watched.includes(r)));
  return (
    <form
      className="grid gap-3 rounded-xl border p-3"
      data-testid="artist-watch-roles"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <ChoiceGroup
        legend="Watch their credits as"
        hint="New releases where they’re credited in these roles show up in your Discovery Inbox. Their collaborators are suggested there, never followed for you."
        choices={CREDIT_ROLES.map((r) => ({ value: r, label: CREDIT_ROLE_LABELS[r] }))}
        value={chosen}
        onChange={setRoles}
      />
      <Button type="submit" size="sm" className="justify-self-start" disabled={unchanged || save.isPending || (!activity.target_id && chosen.length === 0)}>
        {save.isPending ? "Saving…" : activity.target_id && chosen.length === 0 ? "Stop watching credits" : "Save"}
      </Button>
    </form>
  );
}

function ActivityPart({ artistId, name }: ArtistWatchPartProps) {
  const canMonitor = useCanMonitor();
  const activity = useQuery({ queryKey: sourcesKeys.activity(artistId), queryFn: () => sourcesApi.activity(artistId) });
  if (activity.isPending) return <ListSkeleton rows={2} />;
  if (activity.isError) return <ErrorState error={activity.error} title="Couldn’t load their collaborations" onRetry={() => void activity.refetch()} />;
  const data = activity.data;
  const nothing = data.appearances.length === 0 && data.compilations.length === 0 && data.collaborators.length === 0;
  return (
    <div className="grid gap-3" data-testid="artist-watch-activity">
      {nothing ? (
        <p className="text-sm text-muted-foreground">
          {data.target_id ? "Nothing found about their credits on other releases yet." : "Nothing stored about their credits on other releases. Watch their credits to find them."}
        </p>
      ) : (
        <>
          {data.appearances.length > 0 && (
            <ul className="divide-y rounded-xl border" aria-label={`${name} on other releases`}>
              {data.appearances.map((a) => (
                <li key={`${a.source}:${a.release_group_id ?? a.track_id ?? a.title}:${a.role}`} className="grid gap-0.5 px-3 py-2">
                  <span className="truncate text-sm">{a.title}</span>
                  <span className="text-xs text-muted-foreground">{appearanceText(a)}</span>
                </li>
              ))}
            </ul>
          )}
          {data.collaborators.length > 0 && (
            <p className="text-sm">
              <span className="text-muted-foreground">Worked with </span>
              {data.collaborators.map((c) => `${c.name ?? "an artist"}${c.count > 1 ? ` (${c.count})` : ""}`).join(", ")}
            </p>
          )}
          {data.compilations.length > 0 && (
            <p className="text-xs text-muted-foreground" data-testid="artist-watch-compilations">
              Also on compilations (not counted as their work): {data.compilations.map((c) => c.title).join(", ")}
            </p>
          )}
        </>
      )}
      {data.checked_at && <p className="text-xs text-muted-foreground">Credits checked {formatRelativeTime(data.checked_at)}</p>}
      {canMonitor && <WatchRoles artistId={artistId} name={name} activity={data} />}
    </div>
  );
}

export const Activity: ArtistWatchPart = { available: true, heading: "Collaborations and credits", Component: ActivityPart };
