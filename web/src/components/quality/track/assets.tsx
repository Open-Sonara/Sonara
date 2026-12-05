/**
 * Sonara Quality (Phase 36), QL: the current preferred asset, previous assets and backup availability, and an upgrade in progress; actions Change preferred asset and Restore previous asset. Owned by QL.
 */
import { TrackAssetsPanel } from "@/components/quality/lifecycle/track-assets";
import type { QualityPart, QualityPartProps } from "./types";

function AssetsPart({ trackId, title }: QualityPartProps) {
  return <TrackAssetsPanel trackId={trackId} title={title} />;
}

export const Assets: QualityPart = { available: true, heading: "Assets and backups", Component: AssetsPart };
