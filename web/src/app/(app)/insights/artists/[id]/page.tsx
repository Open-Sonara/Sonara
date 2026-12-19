"use client";

import { useParams } from "next/navigation";
import { ArtistPage } from "@/components/insights/one/artist-page";

/** Sonara Insights (Phase 43): you and one artist. */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <ArtistPage key={params.id} id={params.id} />;
}
