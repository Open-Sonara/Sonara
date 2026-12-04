"use client";

import Link from "next/link";
import { TriangleAlert } from "lucide-react";
import type { CompilationImport } from "@/lib/api/types";
import { placementsOf, reviewOf } from "@/lib/compilations/split";

/** Phase 35: an import started by a download marked "it's a whole album or mix" that wasn't split on its own. */
export function ReviewNotice({ imp }: { imp: CompilationImport }) {
  const { reason } = reviewOf(imp);
  if (!reason) return null;
  return (
    <div role="note" className="flex items-start gap-2.5 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="split-review">
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
      <div className="grid gap-1">
        <p className="font-medium">Review the tracks to split</p>
        <p className="text-muted-foreground">
          It was downloaded to be split, but nothing was cut yet. {reason} Check the chapters below, then make the tracks.
        </p>
      </div>
    </div>
  );
}

/** Phase 35: where the tracks took the recording's place, and where they couldn't. */
export function PlacementReport({ imp }: { imp: CompilationImport }) {
  const placements = placementsOf(imp);
  if (placements.length === 0) return null;
  return (
    <ul className="grid gap-1 text-sm" data-testid="report-placements" aria-label="Playlists">
      {placements.map((p) => (
        <li key={p.playlist_id} className={p.replaced ? "text-muted-foreground" : "rounded-xl border border-warning/40 bg-warning/10 p-3"}>
          {p.replaced ? (
            <>
              The tracks took its place in{" "}
              <Link href={`/playlists/${p.playlist_id}`} className="font-medium text-foreground underline underline-offset-4 hover:text-brand-text">
                {p.name ?? "the playlist"}
              </Link>
              .
            </>
          ) : (
            <>
              {p.name ? `“${p.name}”` : "A playlist"} keeps the recording. {p.reason ?? "It couldn’t be changed."}
            </>
          )}
        </li>
      ))}
    </ul>
  );
}
