"use client";

import { useParams } from "next/navigation";
import type { ReactNode } from "react";
import { BlendShell } from "@/components/blend/blend-shell";

/** Sonara Blend (Phase 42): the frame and tabs around one Blend's pages. */
export default function BlendLayout({ children }: { children: ReactNode }) {
  const { id } = useParams<{ id: string }>();
  return <BlendShell id={id}>{children}</BlendShell>;
}
