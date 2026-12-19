"use client";

/**
 * Sonara Insights (Phase 43, 58.11 to 58.13): from an artist's, an album's or a track's own page to the page with what
 * one played of it. Not there while Insights is off, for people who may not open it, and while those pages aren't built.
 */
import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canOpenPage } from "@/lib/insights/nav";
import { useStatisticsPlace } from "@/lib/insights/use-place";
import { type One, oneHref } from "@/lib/insights/w2/links";

const PAGE = { artist: "artists", album: "albums", track: "tracks" } as const;

export function YourListeningLink({ kind, id, className }: { kind: One; id: string; className?: string }) {
  const user = useCurrentUser();
  const on = useStatisticsPlace().label === "Insights";
  if (!on || !canOpenPage(user, PAGE[kind])) return null;
  return (
    <Button variant="outline" className={className} asChild>
      <Link href={oneHref(kind, id)} data-testid={`${kind}-your-listening`}>
        <ChartNoAxesColumn aria-hidden /> Your listening
      </Link>
    </Button>
  );
}
