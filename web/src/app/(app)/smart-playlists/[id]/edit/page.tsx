"use client";

import { useParams } from "next/navigation";
import { Suspense } from "react";
import { SmartPlaylistEditor } from "@/components/smart/smart-playlist-editor";

export default function EditSmartPlaylistPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <Suspense fallback={null}>
      <SmartPlaylistEditor key={id} playlistId={id} />
    </Suspense>
  );
}
