"use client";

import { Library } from "lucide-react";
import { BlendDiscoverRow } from "@/components/blend/discover-row";
import { ExternalDiscover } from "@/components/discovery/external-discover";
import { DiscoverGrid } from "@/components/discovery/recommendations";
import { PageHeader } from "@/components/layout/page-header";
import { ModuleDiscoverySections } from "@/components/modules/extension-surfaces";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export default function DiscoverPage() {
  const canStream = hasPermission(useCurrentUser(), "library.stream");
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Discover" className="pb-0" />
      {/* Phase 21: library shelves first, then new music from services, told apart by their headings. */}
      <section aria-labelledby="library-shelves-title" className="grid min-w-0 gap-3" data-testid="library-shelves">
        <h2 id="library-shelves-title" className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <Library className="size-5 text-muted-foreground" aria-hidden /> In your library
        </h2>
        <DiscoverGrid />
      </section>
      <div className="mt-6 grid min-w-0 gap-8">
        {/* Phase 42: your Blends and invitations, only while there are any */}
        {canStream && <BlendDiscoverRow />}
        <ModuleDiscoverySections />
        {canStream && <ExternalDiscover />}
      </div>
    </div>
  );
}
