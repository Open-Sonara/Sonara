"use client";

import { Suspense } from "react";
import { CollectionList } from "@/components/collections/collection-list";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <CollectionList />
    </Suspense>
  );
}
