"use client";

import { useParams } from "next/navigation";
import { EraDetail } from "@/components/genres/era-and-uncategorized";

export default function EraPage() {
  const { id } = useParams<{ id: string }>();
  return <EraDetail key={id} id={id} />;
}
