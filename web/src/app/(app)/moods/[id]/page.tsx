"use client";

import { useParams } from "next/navigation";
import { MoodDetail } from "@/components/genres/mood-and-language-detail";

export default function MoodPage() {
  const { id } = useParams<{ id: string }>();
  return <MoodDetail key={id} id={id} />;
}
