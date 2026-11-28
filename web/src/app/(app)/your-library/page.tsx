"use client";

import { LibrarySidebar } from "@/components/workspace/library-sidebar";

export default function Page() {
  return (
    <div className="-mx-4 md:mx-0 md:pt-4">
      <LibrarySidebar variant="page" className="min-h-[60dvh] md:rounded-2xl md:border" />
    </div>
  );
}
