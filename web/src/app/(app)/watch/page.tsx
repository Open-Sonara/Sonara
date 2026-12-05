"use client";

import { Suspense } from "react";
import { WatchHome } from "@/components/watch/watch-home";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <WatchHome />
    </Suspense>
  );
}
