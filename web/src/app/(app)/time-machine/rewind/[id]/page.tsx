"use client";

import { useParams } from "next/navigation";
import { SavedRewind } from "@/components/timemachine/rewind/saved-rewind-page";

/** Sonara Time Machine (Phase 41): a saved Historical Rewind. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <SavedRewind key={id} id={id} />;
}
