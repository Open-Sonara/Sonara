"use client";

import { DiscoverGrid } from "@/components/discovery/recommendations";
import { PageHeader } from "@/components/layout/page-header";
import { ModuleDiscoverySections } from "@/components/modules/extension-surfaces";

export default function DiscoverPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Discover" className="pb-0" />
      <DiscoverGrid />
      <div className="mt-6 grid min-w-0 gap-8">
        <ModuleDiscoverySections />
      </div>
    </div>
  );
}
