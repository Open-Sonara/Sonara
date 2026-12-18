"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { AudioLines, ChartColumn, Clapperboard, ClipboardCheck, Copy, FolderInput, ListMusic } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useStatisticsPlace } from "@/lib/insights/use-place";
import { AlbumsBrowser, ArtistsBrowser } from "@/components/library/browsers";
import { PagedTrackList } from "@/components/library/paged-track-list";
import { EmptyState } from "@/components/ui/states";
import { PageHeader } from "@/components/layout/page-header";
import { PlaylistGrid } from "@/components/playlists/playlist-grid";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ModuleSlot } from "@/components/modules/slots";

const TABS = ["albums", "artists", "tracks", "playlists"] as const;
type Tab = (typeof TABS)[number];

function LibraryTabs() {
  const params = useSearchParams();
  const router = useRouter();
  const requested = params.get("tab");
  const tab: Tab = TABS.includes(requested as Tab) ? (requested as Tab) : "albums";
  return (
    <Tabs value={tab} onValueChange={(value) => router.replace(`/library?tab=${value}`, { scroll: false })} className="min-w-0 gap-5">
      <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
        <TabsTrigger value="albums" className="flex-none">Albums</TabsTrigger>
        <TabsTrigger value="artists" className="flex-none">Artists</TabsTrigger>
        <TabsTrigger value="tracks" className="flex-none">Tracks</TabsTrigger>
        <TabsTrigger value="playlists" className="flex-none">Playlists</TabsTrigger>
      </TabsList>
      <TabsContent value="albums" className="min-w-0">
        <AlbumsBrowser storageKey="sonara.library.albums.sort" />
      </TabsContent>
      <TabsContent value="artists" className="min-w-0">
        <ArtistsBrowser />
      </TabsContent>
      <TabsContent value="tracks" className="min-w-0">
        <PagedTrackList
          filter={{ sort: "title" }}
          label="All tracks"
          context={{ type: "library", id: null }}
          empty={<EmptyState icon={ListMusic} title="No tracks yet" description="Tracks appear once a library folder has been scanned." />}
        />
      </TabsContent>
      <TabsContent value="playlists" className="min-w-0">
        <PlaylistGrid />
      </TabsContent>
    </Tabs>
  );
}

function LibraryLinks() {
  const { user } = useAuth();
  const canManage = hasPermission(user, "library.manage");
  const canEdit = hasPermission(user, "metadata.edit");
  const canStream = hasPermission(user, "library.stream");
  const statistics = useStatisticsPlace(); // Phase 43: Insights, or Statistics while it's off
  if (!canManage && !canEdit && !canStream) return null;
  return (
    <>
      {canStream && (
        <Button asChild variant="outline" size="sm">
          <Link href={statistics.href}>
            <ChartColumn aria-hidden /> {statistics.label}
          </Link>
        </Button>
      )}
      {canEdit && (
        <Button asChild variant="outline" size="sm">
          <Link href="/review">
            <ClipboardCheck aria-hidden /> Review
          </Link>
        </Button>
      )}
      {canEdit && (
        <Button asChild variant="outline" size="sm">
          <Link href="/library/recognition">
            <AudioLines aria-hidden /> Recognition
          </Link>
        </Button>
      )}
      {canEdit && (
        <Button asChild variant="outline" size="sm">
          <Link href="/library/videos">
            <Clapperboard aria-hidden /> Videos
          </Link>
        </Button>
      )}
      {canManage && (
        <Button asChild variant="outline" size="sm">
          <Link href="/library/duplicates">
            <Copy aria-hidden /> Duplicates
          </Link>
        </Button>
      )}
      {canManage && (
        <Button asChild variant="outline" size="sm">
          <Link href="/library/inbox">
            <FolderInput aria-hidden /> Inbox
          </Link>
        </Button>
      )}
    </>
  );
}

export default function LibraryPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Your Library" actions={<LibraryLinks />} />
      <ModuleSlot slot="library.top" className="pb-4" />
      <Suspense fallback={null}>
        <LibraryTabs />
      </Suspense>
    </div>
  );
}
