"use client";

/**
 * Sonara Quality (Phase 36), QX: the comparison (`/quality/compare?track=…` or `?asset=…&asset=…`, §52.32). Not in
 * the nav: reached from a recording's Quality section ("Compare assets") or another page's list. What each asset
 * measures and claims, side by side; listening (level-matched, switching at the same moment, a blind test) when
 * this server can stream one asset; the spectrograms; choosing the asset that plays first, for people who manage
 * Quality. Measurements never decide which version sounds better.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitCompareArrows, Star } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { qualityKeys } from "@/lib/quality/api";
import { assetLetter, assetSummary, type CompareAsset, compareTargetFrom, type Comparison, experienceApi, experienceKeys } from "@/lib/quality/experience";
import { ComparePlayer } from "./compare-player";
import { CompareTable } from "./compare-table";
import { Spectrograms } from "./spectrograms";

function AssetCard({ asset, index, comparison }: { asset: CompareAsset; index: number; comparison: Comparison }) {
  const queryClient = useQueryClient();
  const prefer = useMutation({
    mutationFn: (audioFileId: string | null) => experienceApi.setPreferred(asset.track_id, audioFileId),
    onSuccess: (_data, audioFileId) => {
      toast.success(audioFileId ? `${assetLetter(index)} plays first from now on.` : "The automatic ranking chooses again.");
      void queryClient.invalidateQueries({ queryKey: ["quality", "compare"] });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.track(asset.track_id) });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const canChoose = comparison.preference.available && comparison.preference.allowed;
  return (
    <li className="grid min-w-0 content-start gap-2 rounded-2xl border bg-card p-3" data-testid="compare-asset">
      <div className="flex min-w-0 items-baseline gap-2">
        <span className="text-lg font-semibold">{assetLetter(index)}</span>
        <span className="min-w-0 truncate text-sm">{assetSummary(asset)}</span>
      </div>
      <div className="flex flex-wrap gap-1">
        {asset.preferred && <ToneBadge tone="good">Chosen to play first</ToneBadge>}
        {asset.primary && !asset.preferred && <ToneBadge tone="neutral">Plays now</ToneBadge>}
        {asset.status === "retired" && <ToneBadge tone="neutral">Retired</ToneBadge>}
        {(asset.status === "missing" || asset.status === "unreadable") && <ToneBadge tone="bad">{asset.status === "missing" ? "Missing" : "Unreadable"}</ToneBadge>}
      </div>
      {canChoose && asset.status === "present" && (
        <div className="flex flex-wrap gap-2">
          {asset.preferred ? (
            <Button variant="outline" size="sm" className="min-h-6" disabled={prefer.isPending} onClick={() => prefer.mutate(null)}>
              Let the ranking choose
            </Button>
          ) : (
            <Button variant="outline" size="sm" className="min-h-6" disabled={prefer.isPending} onClick={() => prefer.mutate(asset.audio_file_id)}>
              <Star aria-hidden /> Play this one first
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

function PreferenceNote({ comparison }: { comparison: Comparison }) {
  if (!comparison.same_recording) return <p className="text-xs text-muted-foreground">These are different recordings, so neither can be chosen to play instead of the other here.</p>;
  if (!comparison.preference.available) return <p className="text-xs text-muted-foreground">Choosing the asset that plays first isn’t available on this server yet.</p>;
  if (!comparison.preference.allowed) return <p className="text-xs text-muted-foreground">Choosing the asset that plays first needs the “Manage quality” permission.</p>;
  return <p className="text-xs text-muted-foreground">Your choice wins over the automatic ranking until you change it.</p>;
}

function ListeningUnavailable({ reason }: { reason: Comparison["playback"]["reason"] }) {
  return (
    <section className="rounded-2xl border bg-card p-4 text-sm text-muted-foreground" data-testid="compare-listen-unavailable">
      {reason === "no_permission" ? "Listening here needs the “Stream music” permission." : "Listening to a specific asset isn’t available on this server yet, so level-matched listening and the blind test aren’t either."}
    </section>
  );
}

export function CompareBody({ comparison }: { comparison: Comparison }) {
  const assets = comparison.assets;
  const playable = assets.filter((a) => a.playable).length >= 2;
  const key = assets.map((a) => a.audio_file_id).join(",");
  return (
    <div className="grid min-w-0 gap-4">
      <ul className="grid grid-cols-1 gap-2 min-[360px]:grid-cols-2 lg:grid-cols-3" aria-label="Assets">
        {assets.map((a, i) => (
          <AssetCard key={a.audio_file_id} asset={a} index={i} comparison={comparison} />
        ))}
      </ul>
      <PreferenceNote comparison={comparison} />
      {assets.length < 2 ? (
        <p className="rounded-2xl border bg-card p-4 text-sm text-muted-foreground" data-testid="compare-single">
          This recording has one asset, so there’s nothing to compare it with yet. Its details are below.
        </p>
      ) : !comparison.playback.available ? (
        <ListeningUnavailable reason={comparison.playback.reason} />
      ) : playable ? (
        <ComparePlayer key={key} comparison={comparison} />
      ) : (
        <p className="rounded-2xl border bg-card p-4 text-sm text-muted-foreground">Fewer than two of these assets can be played now (missing or unreadable files).</p>
      )}
      <section aria-labelledby="compare-details-title" className="grid min-w-0 gap-2">
        <h2 id="compare-details-title" className="text-base font-semibold">
          Side by side
        </h2>
        <CompareTable assets={assets} />
      </section>
      <Spectrograms assets={assets} />
    </div>
  );
}

/** `/quality/compare`. */
export function CompareView() {
  const params = useSearchParams();
  const target = useMemo(() => compareTargetFrom(params), [params]);
  const comparison = useQuery({ queryKey: experienceKeys.compare(target ?? { assets: [] }), queryFn: () => experienceApi.compare(target!), enabled: target !== null });
  if (!target) {
    return (
      <EmptyState
        icon={GitCompareArrows}
        title="Choose what to compare"
        description="Open a recording and choose Compare assets in its Quality section, or compare versions from another Quality page."
        className="mt-2"
      />
    );
  }
  const first = comparison.data?.assets[0];
  return (
    <div className="grid min-w-0 gap-4" data-testid="quality-compare">
      <div className="grid gap-1">
        <h2 className="text-xl font-semibold tracking-tight">Compare assets</h2>
        <p className="max-w-prose text-sm text-muted-foreground">
          What each version measures or claims, side by side. Measurements don’t decide which version sounds better: listen, and choose for yourself.
          {first && (
            <>
              {" "}
              <Link href={`/tracks/${first.track_id}`} className="underline underline-offset-4">
                Back to {first.identity.title}
              </Link>
            </>
          )}
        </p>
      </div>
      {comparison.isPending ? <ListSkeleton rows={6} /> : comparison.isError ? <ErrorState error={comparison.error} title="Couldn’t compare these assets" onRetry={() => void comparison.refetch()} /> : <CompareBody comparison={comparison.data} />}
    </div>
  );
}
