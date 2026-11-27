"use client";

import { DiscoverGrid } from "@/components/discovery/recommendations";
import { PageHeader } from "@/components/layout/page-header";

export default function DiscoverPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Discover" className="pb-0" />
      <DiscoverGrid />
    </div>
  );
}
