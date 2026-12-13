"use client";

import { useParams } from "next/navigation";
import { JourneyPage } from "@/components/timemachine/artists/journey-page";

/** Sonara Time Machine (Phase 41): your history with one artist (its journey). */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <JourneyPage key={id} artistId={id} />;
}
