"use client";

import { use } from "react";
import { CollectionDetail } from "@/components/collections/collection-detail";

/** A collection's own page (the experience builder extends it with requirements, statistics and activity). */
export default function CollectionPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <CollectionDetail key={id} id={id} />;
}
