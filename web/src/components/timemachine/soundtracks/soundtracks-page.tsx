"use client";

/**
 * Sonara Time Machine (Phase 41), W1: soundtracks (`/time-machine/soundtracks`): yours, newest first, with their latest
 * snapshot, and the ten official historical playlists (`GET /timemachine/presets`): each says whether it can be made
 * now and why not, and becomes your soundtrack (with a linked playlist Time Machine keeps up to date, if you like) when
 * you make it.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Disc3, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { formatInstantDay } from "@/lib/timemachine/format";
import { countsLine, jobMixId, type Mix, mixesApi, mixKeys, mixPath, ORIGIN_LABELS, type Preset, REFRESH_LABELS, strategyLabel } from "@/lib/timemachine/mixes";

function MixRow({ mix, making }: { mix: Mix; making: boolean }) {
  const latest = mix.latest;
  return (
    <li className="grid gap-1 px-4 py-3" data-testid="mix-row">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={mixPath(mix.id)} className="font-medium underline-offset-4 hover:underline focus-visible:underline">
          {mix.name}
        </Link>
        {mix.dynamic && <ToneBadge tone="good">Updated {(REFRESH_LABELS[mix.refresh ?? "weekly"] ?? "").toLowerCase()}</ToneBadge>}
        {mix.outdated && <ToneBadge tone="neutral">Earlier version</ToneBadge>}
        {making && <ToneBadge tone="warning">Being made</ToneBadge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {strategyLabel(mix.strategy)} · {ORIGIN_LABELS[mix.origin] ?? mix.origin}
      </p>
      {latest ? (
        <p className="text-xs text-muted-foreground">
          Made {formatInstantDay(latest.generated_at)} · {countsLine(latest.counts)}
        </p>
      ) : (
        !making && <p className="text-xs text-muted-foreground">Not made yet</p>
      )}
    </li>
  );
}

function PresetCard({ preset, canCreate }: { preset: Preset; canCreate: boolean }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const checkId = useId();
  const titleId = useId();
  const [playlist, setPlaylist] = useState(canCreate);
  const make = useMutation({
    mutationFn: () => mixesApi.makePreset(preset.key, playlist && canCreate),
    onSuccess: (out) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      toast.success(`Made “${out.mix.name}”`);
      router.push(mixPath(out.mix.id));
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make it.")),
  });
  return (
    <li className="grid content-start gap-2 rounded-xl border border-border/70 bg-muted/20 p-3" data-testid="preset" data-key={preset.key}>
      <div className="grid gap-0.5">
        <p id={titleId} className="font-medium">
          {preset.name}
        </p>
        <p className="text-sm text-muted-foreground">{preset.description}</p>
        {preset.refresh && <p className="text-xs text-muted-foreground">Made again {REFRESH_LABELS[preset.refresh]?.toLowerCase()} when kept up to date</p>}
      </div>
      {preset.mix_id ? (
        <div>
          <Button asChild variant="outline" size="sm">
            <Link href={mixPath(preset.mix_id)} aria-describedby={titleId}>
              Open
            </Link>
          </Button>
        </div>
      ) : preset.available ? (
        <div className="grid gap-2">
          {canCreate && (
            <div className="flex items-center gap-2">
              <Checkbox id={checkId} checked={playlist} onCheckedChange={(v) => setPlaylist(v === true)} />
              <Label htmlFor={checkId} className="text-sm font-normal">
                Keep a playlist of it up to date
              </Label>
            </div>
          )}
          <div>
            <Button variant="outline" size="sm" onClick={() => make.mutate()} disabled={make.isPending} aria-describedby={titleId} data-testid="preset-make">
              {make.isPending ? "Making…" : "Make it"}
            </Button>
          </div>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">{preset.reason ?? "Can’t be made yet."}</p>
      )}
    </li>
  );
}

export function SoundtracksPage() {
  const canCreate = useCanCreatePlaylists();
  const list = useInfiniteQuery({
    queryKey: mixKeys.list(),
    queryFn: ({ pageParam }) => mixesApi.list({ cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryUnlessDisabled,
  });
  const presets = useQuery({ queryKey: mixKeys.presets, queryFn: mixesApi.presets, retry: retryUnlessDisabled });
  const jobs = useQuery({ queryKey: [...timeMachineKeys.jobs, "mix", "active"], queryFn: () => timeMachineApi.jobs({ kind: "mix", active: true, limit: 50 }), retry: retryUnlessDisabled });
  const reason = disabledReason(list.error);
  if (reason) return <TimeMachineOff reason={reason} />;
  const making = new Set((jobs.data?.items ?? []).map(jobMixId).filter(Boolean));
  const mixes = list.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div className="grid min-w-0 gap-6" data-testid="soundtracks-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Soundtracks</h2>
          <p className="text-sm text-muted-foreground">Playlists made from your listening history. Each one keeps its snapshots; making it again never changes an earlier one.</p>
        </div>
        <Button asChild>
          <Link href="/time-machine/soundtracks/new" data-testid="soundtracks-new">
            <Plus aria-hidden /> Make a soundtrack
          </Link>
        </Button>
      </div>

      <section aria-labelledby="soundtracks-yours" className="grid gap-2">
        <h3 id="soundtracks-yours" className="text-base font-semibold tracking-tight">
          Your soundtracks
        </h3>
        {list.isPending && <ListSkeleton rows={4} />}
        {list.isError && <ErrorState error={list.error} title="Couldn’t load your soundtracks" onRetry={() => void list.refetch()} />}
        {list.isSuccess && mixes.length === 0 && <EmptyState icon={Disc3} title="No soundtracks yet" description="Make one from a year, a season or any dates, or start with one of the official playlists below." />}
        {mixes.length > 0 && (
          <ul className="divide-y rounded-2xl border border-border/70 bg-muted/20" data-testid="mix-list">
            {mixes.map((m) => (
              <MixRow key={m.id} mix={m} making={making.has(m.id)} />
            ))}
          </ul>
        )}
        {list.hasNextPage && (
          <div>
            <Button variant="outline" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          </div>
        )}
      </section>

      <section aria-labelledby="soundtracks-presets" className="grid gap-2">
        <h3 id="soundtracks-presets" className="text-base font-semibold tracking-tight">
          Official historical playlists
        </h3>
        <p className="text-sm text-muted-foreground">Ready-made soundtracks. Some need enough listening history first; each says what it needs.</p>
        {presets.isPending && <ListSkeleton rows={3} />}
        {presets.isError && !disabledReason(presets.error) && <ErrorState error={presets.error} title="Couldn’t load the official playlists" onRetry={() => void presets.refetch()} />}
        {presets.data && (
          <ul className="grid gap-3 sm:grid-cols-2" data-testid="preset-list">
            {presets.data.items.map((p) => (
              <PresetCard key={p.key} preset={p} canCreate={canCreate} />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
