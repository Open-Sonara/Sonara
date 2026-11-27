"use client";

import { PageHeader } from "@/components/layout/page-header";
import { PlaylistGrid } from "@/components/playlists/playlist-grid";

export default function PlaylistsPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Playlists" />
      <PlaylistGrid />
    </div>
  );
}
