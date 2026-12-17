"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { TimeMachinePage } from "@/components/blend/history/time-machine-page";

/** Sonara Blend (Phase 42): the playlist on a day, kept playlists and reconstructions. */
export default function Page() {
  return <TimeMachinePage blend={useBlend()} />;
}
