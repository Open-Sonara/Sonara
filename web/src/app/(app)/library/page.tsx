"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { AlbumsBrowser, ArtistsBrowser } from "@/components/library/browsers";
import { PageHeader } from "@/components/layout/page-header";
import { PlaylistGrid } from "@/components/playlists/playlist-grid";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const TABS = ["albums", "artists", "playlists"] as const;
type Tab = (typeof TABS)[number];

function LibraryTabs() {
  const params = useSearchParams();
  const router = useRouter();
  const requested = params.get("tab");
  const tab: Tab = TABS.includes(requested as Tab) ? (requested as Tab) : "albums";
  return (
    <Tabs value={tab} onValueChange={(value) => router.replace(`/library?tab=${value}`, { scroll: false })} className="min-w-0 gap-5">
      <TabsList>
        <TabsTrigger value="albums">Albums</TabsTrigger>
        <TabsTrigger value="artists">Artists</TabsTrigger>
        <TabsTrigger value="playlists">Playlists</TabsTrigger>
      </TabsList>
      <TabsContent value="albums" className="min-w-0">
        <AlbumsBrowser storageKey="sonara.library.albums.sort" />
      </TabsContent>
      <TabsContent value="artists" className="min-w-0">
        <ArtistsBrowser />
      </TabsContent>
      <TabsContent value="playlists" className="min-w-0">
        <PlaylistGrid />
      </TabsContent>
    </Tabs>
  );
}

export default function LibraryPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Your Library" />
      <Suspense fallback={null}>
        <LibraryTabs />
      </Suspense>
    </div>
  );
}
