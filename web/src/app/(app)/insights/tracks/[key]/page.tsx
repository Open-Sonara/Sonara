"use client";

import { useParams } from "next/navigation";
import { TrackPage } from "@/components/insights/one/track-page";

/** Sonara Insights (Phase 43): you and one track; the key also names what isn’t in the library. */
export default function Page() {
  const params = useParams<{ key: string }>();
  return <TrackPage key={params.key} trackKey={decodeURIComponent(params.key)} />;
}
