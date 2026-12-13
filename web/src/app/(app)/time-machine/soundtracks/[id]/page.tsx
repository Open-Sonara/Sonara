"use client";

import { useParams } from "next/navigation";
import { MixPage } from "@/components/timemachine/soundtracks/mix-page";

/** Sonara Time Machine (Phase 41): one soundtrack, its latest snapshot and earlier ones. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <MixPage key={id} id={id} />;
}
