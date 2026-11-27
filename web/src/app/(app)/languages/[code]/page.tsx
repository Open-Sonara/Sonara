"use client";

import { useParams } from "next/navigation";
import { LanguageDetail } from "@/components/genres/mood-and-language-detail";

export default function LanguagePage() {
  const { code } = useParams<{ code: string }>();
  return <LanguageDetail key={code} code={code} />;
}
