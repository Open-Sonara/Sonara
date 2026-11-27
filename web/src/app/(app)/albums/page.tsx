"use client";

import { AlbumsBrowser } from "@/components/library/browsers";
import { PageHeader } from "@/components/layout/page-header";

export default function AlbumsPage() {
  return (
    <div className="grid min-w-0 gap-2 pt-4">
      <PageHeader title="Albums" />
      <AlbumsBrowser />
    </div>
  );
}
