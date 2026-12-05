"use client";

/**
 * Sonara Watch (Phase 37), WX: on the release detail page, what's owned of this release and what's missing (WR's
 * release data, through Collections' catalog), with the person's release collection when they monitor it. The album
 * page shows Collections' own completeness panel, so this part is for the release page only (`surfaces`).
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { releaseKeys, watchReleaseApi } from "@/lib/watch/release";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

export function completenessText(completion: { owned?: number; released?: number; total?: number; partial?: boolean } | null | undefined): string {
  if (!completion || typeof completion.total !== "number") return "Not known yet: the catalog has no track list for this release.";
  const owned = completion.owned ?? 0;
  const total = completion.total;
  if (total === 0) return "The catalog lists no tracks for this release yet.";
  const parts = [`${owned} of ${total} track${total === 1 ? "" : "s"} in your library`];
  if (typeof completion.released === "number" && completion.released < total) parts.push(`${completion.released} released so far`);
  if (completion.partial) parts.push("partly released");
  return parts.join(" · ");
}

function CompletenessPart({ releaseGroupId }: ReleaseWatchPartProps) {
  const detail = useQuery({ queryKey: releaseKeys.detail(releaseGroupId ?? ""), queryFn: () => watchReleaseApi.detail(releaseGroupId as string), enabled: Boolean(releaseGroupId), retry: false });
  if (!releaseGroupId || !detail.data) return null;
  const { completion, collection_id: collectionId } = detail.data;
  return (
    <div className="grid gap-1 text-sm" data-testid="release-watch-completeness">
      <p>{completenessText(completion)}</p>
      {collectionId ? (
        <Link href={`/collections/${collectionId}`} className="justify-self-start underline underline-offset-4">
          Open your collection for this release
        </Link>
      ) : (
        <p className="text-muted-foreground">Monitor this release to keep a collection that lists what’s missing.</p>
      )}
    </div>
  );
}

export const Completeness: ReleaseWatchPart = { available: true, heading: "Completeness", Component: CompletenessPart, surfaces: ["release"] };
