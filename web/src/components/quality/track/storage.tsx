"use client";

/**
 * Sonara Quality (Phase 36), QS: the storage locations of each asset and the remote playback variants (the track
 * Quality section's "Storage and playback" part), and what a stream plays from inside and outside the local network.
 * Location names only for people who manage storage; retired assets only for people who manage Quality.
 */
import { useQuery } from "@tanstack/react-query";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { PLAYBACK_MODE_LABELS, assetLabel, assetStatusLabel, copyLabel, playsText, qualityStreamingApi, streamingKeys, variantLabel, type StorageAsset } from "@/lib/quality/streaming";
import { formatBytes } from "@/lib/utils/format";
import type { QualityPart, QualityPartProps } from "./types";

function AssetRow({ asset, variantsEnabled }: { asset: StorageAsset; variantsEnabled: boolean }) {
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border p-3" data-testid="storage-asset" data-status={asset.status}>
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="font-medium tabular-nums">{assetLabel(asset)}</span>
        {asset.size_bytes !== null && <span className="text-sm text-muted-foreground tabular-nums">{formatBytes(asset.size_bytes)}</span>}
        {asset.preferred && <ToneBadge tone="good">Preferred</ToneBadge>}
        {asset.status !== "present" && <ToneBadge tone={asset.status === "retired" ? "neutral" : "warning"}>{assetStatusLabel(asset.status)}</ToneBadge>}
      </div>
      {asset.copies.length > 0 ? (
        <ul className="grid gap-0.5 text-sm text-muted-foreground" aria-label="Where it’s stored">
          {asset.copies.map((c, i) => (
            <li key={i} className="break-words">
              {copyLabel(c)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">No stored copy is recorded for this file.</p>
      )}
      {asset.variants.length > 0 && (
        <div className="grid gap-0.5">
          <p className="text-xs font-medium text-muted-foreground">Stored streaming variants</p>
          <ul className="grid gap-0.5 text-sm text-muted-foreground" data-testid="storage-variants">
            {asset.variants.map((v) => (
              <li key={v.profile_key} className="break-words">
                {variantLabel(v)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {asset.variants.length === 0 && variantsEnabled && asset.status === "present" && (
        <p className="text-xs text-muted-foreground">No stored streaming variants: remote streams are transcoded as they play.</p>
      )}
    </li>
  );
}

function StoragePart({ trackId }: QualityPartProps) {
  const storage = useQuery({ queryKey: streamingKeys.trackStorage(trackId), queryFn: () => qualityStreamingApi.trackStorage(trackId) });
  if (storage.isPending) {
    return (
      <LoadingRegion label="Loading storage and playback">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (storage.isError) return <ErrorState error={storage.error} title="Couldn’t load where this recording is stored" onRetry={() => void storage.refetch()} />;
  const data = storage.data;
  return (
    <div className="grid min-w-0 gap-3" data-testid="track-quality-storage">
      <dl className="grid gap-1 text-sm sm:grid-cols-[auto_1fr] sm:gap-x-4">
        <dt className="text-muted-foreground">On your local network</dt>
        <dd data-testid="plays-local">{playsText(data, "local")}</dd>
        <dt className="text-muted-foreground">On remote connections</dt>
        <dd data-testid="plays-remote">{playsText(data, "remote")}</dd>
        <dt className="text-muted-foreground">Your playback mode</dt>
        <dd>
          {PLAYBACK_MODE_LABELS[data.mode]}
          {data.alternate_assets ? " · another version may play when the preferred one can’t be reached" : " · no other version plays in its place"}
        </dd>
      </dl>
      {data.assets.length > 0 ? (
        <ul className="grid gap-2">
          {data.assets.map((a) => (
            <AssetRow key={a.audio_file_id} asset={a} variantsEnabled={data.variants_enabled} />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">This recording has no audio files you can see.</p>
      )}
    </div>
  );
}

export const Storage: QualityPart = { available: true, heading: "Storage and playback", Component: StoragePart };
