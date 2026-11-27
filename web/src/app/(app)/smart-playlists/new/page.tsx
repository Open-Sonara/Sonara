"use client";

import { Suspense } from "react";
import { SmartPlaylistEditor } from "@/components/smart/smart-playlist-editor";

export default function NewSmartPlaylistPage() {
  return (
    <Suspense fallback={null}>
      <SmartPlaylistEditor />
    </Suspense>
  );
}
