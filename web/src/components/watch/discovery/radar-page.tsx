"use client";

/**
 * Sonara Watch (Phase 37), WD: `/watch/radar`, Release Radar (§53.24): the person's smart playlist of new music in
 * their library from the artists they follow and monitor (and, with personalization, the ones they play), why each
 * recording is there, and beside it what's new but not in the library (never in the playlist: Sonara plays only the
 * library). Weekly snapshots, when kept, are listed below.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, ListMusic, Radar, RotateCw, Settings2 } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useShown } from "@/lib/insights/use-shown";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { discoveryKeys, formatReleaseDate, generatedApi, radarApi, refreshLabel, type RadarEntry, type RadarSnapshot, type RadarSuggestion, type RadarView } from "@/lib/watch/discovery";
import { Reasons } from "./reasons";

function when(value: string): string {
  return new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

function Entry({ entry, index }: { entry: RadarEntry; index: number }) {
  const date = formatReleaseDate(entry.release_date);
  return (
    <li className="grid min-w-0 grid-cols-[2rem_minmax(0,1fr)] gap-2 rounded-xl border bg-card p-3" data-testid="radar-entry">
      <span className="pt-0.5 text-right text-sm tabular-nums text-muted-foreground" aria-hidden>
        {index + 1}
      </span>
      <div className="grid min-w-0 gap-1">
        <p className="min-w-0 font-medium break-words">{entry.title}</p>
        <p className="min-w-0 text-sm break-words text-muted-foreground">
          {entry.artist_id && entry.artist ? (
            <Link href={`/artists/${entry.artist_id}`} className="underline-offset-4 hover:underline">
              {entry.artist}
            </Link>
          ) : (
            (entry.artist ?? "Unknown artist")
          )}
          {entry.album && (
            <>
              {" · "}
              {entry.album_id ? (
                <Link href={`/albums/${entry.album_id}`} className="underline-offset-4 hover:underline">
                  {entry.album}
                </Link>
              ) : (
                entry.album
              )}
            </>
          )}
          {date && <> · {date}</>}
        </p>
        <Reasons reasons={entry.reasons} />
      </div>
    </li>
  );
}

function Suggestion({ item }: { item: RadarSuggestion }) {
  const date = formatReleaseDate(item.date);
  const artist = item.artist_name;
  return (
    <li className="grid min-w-0 gap-1 rounded-xl border border-dashed p-3" data-testid="radar-suggestion" data-kind={item.kind}>
      <p className="min-w-0 font-medium break-words">
        {item.kind === "release" ? (
          <Link href={`/watch/releases/${item.release_group_id}`} className="underline-offset-4 hover:underline">
            {item.title}
          </Link>
        ) : (
          item.title
        )}
      </p>
      <p className="min-w-0 text-sm break-words text-muted-foreground">{[artist, item.kind === "recording" ? item.album : null, date].filter(Boolean).join(" · ")}</p>
      <p className="text-xs text-muted-foreground">{item.why_unavailable}</p>
      <Reasons reasons={item.reasons} />
    </li>
  );
}

function Snapshots({ items }: { items: RadarSnapshot[] }) {
  return (
    <section className="grid gap-2" aria-labelledby="radar-snapshots-heading" data-testid="radar-snapshots">
      <h3 id="radar-snapshots-heading" className="text-base font-semibold">
        Past weeks
      </h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">A copy of your Radar is kept here each week; none yet.</p>
      ) : (
        <ul className="grid gap-1.5 sm:grid-cols-2">
          {items.map((s) => (
            <li key={s.playlist_id}>
              <Link href={`/playlists/${s.playlist_id}`} className="flex min-w-0 items-center gap-2 rounded-lg border p-2.5 text-sm outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
                <History className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span className="min-w-0 flex-1 truncate">Week of {formatReleaseDate(s.week)}</span>
                <span className="text-xs tabular-nums text-muted-foreground">{s.entries === 1 ? "1 track" : `${s.entries} tracks`}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RadarOff({ onEnable, busy }: { onEnable: () => void; busy: boolean }) {
  return (
    <EmptyState
      icon={Radar}
      title="Release Radar is off"
      description="Turn it on to get a playlist of new music in your library from the artists you follow and monitor, refreshed on its own. Music that isn’t in your library yet is listed beside it."
      action={
        <Button onClick={onEnable} disabled={busy}>
          {busy ? "Turning on…" : "Turn on Release Radar"}
        </Button>
      }
    />
  );
}

function RadarBody({ radar }: { radar: RadarView }) {
  const queryClient = useQueryClient();
  const snapshots = useQuery({ queryKey: discoveryKeys.snapshots, queryFn: radarApi.snapshots, enabled: radar.settings.snapshots });
  const refresh = useMutation({
    mutationFn: radarApi.refresh,
    onSuccess: (view) => {
      queryClient.setQueryData(discoveryKeys.radar, view);
      void queryClient.invalidateQueries({ queryKey: watchKeys.playlists });
      toast.success("Release Radar is up to date");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh Release Radar.")),
  });
  const s = radar.settings;
  const entries = useShown("watch", "radar", radar.entries);
  const suggestions = useShown("watch", "radar-suggestions", radar.suggestions);
  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center gap-2">
        {radar.playlist_id && (
          <Button asChild>
            <Link href={`/playlists/${radar.playlist_id}`}>
              <ListMusic aria-hidden /> Open the playlist
            </Link>
          </Button>
        )}
        <Button variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
          <RotateCw aria-hidden /> {refresh.isPending ? "Refreshing…" : "Refresh now"}
        </Button>
        <Button variant="ghost" asChild>
          <Link href="/watch/settings">
            <Settings2 aria-hidden /> Radar settings
          </Link>
        </Button>
      </div>
      <p className="text-sm text-muted-foreground" data-testid="radar-meta">
        New in the last {s.age_days === 1 ? "day" : `${s.age_days} days`}, up to {s.size} tracks and {s.max_per_artist === 1 ? "1 per artist" : `${s.max_per_artist} per artist`}. {refreshLabel(s.refresh_hours)}
        {radar.refreshed_at ? `; refreshed ${when(radar.refreshed_at)}` : ""}
        {radar.next_refresh_at ? `, next around ${when(radar.next_refresh_at)}` : ""}.{!s.personalization && " Personalization is off, so what you play doesn’t count."}
      </p>
      {radar.reasons.length > 0 && (
        <div className="grid gap-1">
          <h3 className="text-sm font-medium">Built from</h3>
          <Reasons reasons={radar.reasons} label="What Release Radar is built from" />
        </div>
      )}
      <div className={s.include_suggestions ? "grid min-w-0 gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]" : "grid min-w-0 gap-6"}>
        <section className="grid min-w-0 content-start gap-2" aria-labelledby="radar-entries-heading">
          <h3 id="radar-entries-heading" className="flex items-center gap-2 text-base font-semibold">
            In your Radar <ToneBadge tone="neutral">{radar.entries.length}</ToneBadge>
          </h3>
          {radar.entries.length === 0 ? (
            <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground" data-testid="radar-empty">
              Nothing in your library was released in the last {s.age_days} days by the artists Release Radar follows. Follow or monitor artists from their pages to fill it.
            </p>
          ) : (
            <ol ref={entries} className="grid gap-2" aria-label="In your Release Radar">
              {radar.entries.map((entry, i) => (
                <Entry key={entry.track_id} entry={entry} index={i} />
              ))}
            </ol>
          )}
        </section>
        {s.include_suggestions && (
          <aside className="grid min-w-0 content-start gap-2" aria-labelledby="radar-suggestions-heading" data-testid="radar-suggestions">
            <h3 id="radar-suggestions-heading" className="text-base font-semibold">
              Not in your library yet
            </h3>
            <p className="text-sm text-muted-foreground">{s.external_playback.reason}</p>
            {radar.suggestions.length === 0 ? (
              <p className="text-sm text-muted-foreground">Nothing new outside your library right now.</p>
            ) : (
              <ul ref={suggestions} className="grid gap-2">
                {radar.suggestions.map((item) => (
                  <Suggestion key={item.item_key} item={item} />
                ))}
              </ul>
            )}
            <p className="text-sm">
              <Link href="/watch/inbox" className="underline underline-offset-4">
                Act on new finds in the Discovery Inbox
              </Link>
            </p>
          </aside>
        )}
      </div>
      {s.snapshots &&
        (snapshots.isPending ? (
          <ListSkeleton rows={1} />
        ) : snapshots.isError ? (
          <ErrorState error={snapshots.error} title="Couldn’t load past weeks" onRetry={() => void snapshots.refetch()} />
        ) : (
          <Snapshots items={snapshots.data.items} />
        ))}
    </div>
  );
}

export function ReleaseRadarPage() {
  const queryClient = useQueryClient();
  const radar = useQuery({ queryKey: discoveryKeys.radar, queryFn: radarApi.get });
  const enable = useMutation({
    // Turning it on keeps the refresh period the person chose before (none: the server's).
    mutationFn: async () => generatedApi.set("release_radar", { enabled: true, refresh_hours: (await watchPreferencesApi.get()).radar.refresh_hours }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.radar });
      void queryClient.invalidateQueries({ queryKey: watchKeys.playlists });
      void queryClient.invalidateQueries({ queryKey: watchKeys.preferences });
      toast.success("Release Radar is on");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t turn on Release Radar.")),
  });
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="radar-heading" data-testid="release-radar">
      <div className="grid gap-1">
        <h2 id="radar-heading" className="text-lg font-semibold">
          Release Radar
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">New music in your library from the artists you follow and monitor, as a playlist that refreshes on its own. Why each track is here is shown only to you.</p>
      </div>
      {radar.isPending ? (
        <LoadingRegion label="Loading Release Radar">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : radar.isError ? (
        <ErrorState error={radar.error} title="Couldn’t load Release Radar" onRetry={() => void radar.refetch()} />
      ) : radar.data.enabled ? (
        <RadarBody radar={radar.data} />
      ) : (
        <RadarOff onEnable={() => enable.mutate()} busy={enable.isPending} />
      )}
    </section>
  );
}
