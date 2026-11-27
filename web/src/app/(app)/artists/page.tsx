"use client";

import { ArtistsBrowser } from "@/components/library/browsers";
import { PageHeader } from "@/components/layout/page-header";

export default function ArtistsPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Artists" />
      <ArtistsBrowser />
    </div>
  );
}
