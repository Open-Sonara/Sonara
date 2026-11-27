"use client";

import { useParams } from "next/navigation";
import { TagDetail } from "@/components/genres/tags-browse";

export default function TagPage() {
  const { id } = useParams<{ id: string }>();
  return <TagDetail key={id} id={id} />;
}
