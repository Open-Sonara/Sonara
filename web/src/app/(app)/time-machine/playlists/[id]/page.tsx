"use client";

import { useParams } from "next/navigation";
import { PlaylistHistory } from "@/components/timemachine/playlists/playlist-history-page";

/** Sonara Time Machine (Phase 41): one playlist’s earlier versions on a time slider. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <PlaylistHistory key={id} playlistId={id} />;
}
