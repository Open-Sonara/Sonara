"use client";

/**
 * Sonara Insights (Phase 43): what can be done about a list. The server names the repairs somebody may start and the route
 * each one uses (Sonara's own jobs and pages, never one of Insights); here they are told apart by what they do: start a job
 * for the whole library, take the tracks of this list, or open a page.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { insightsKeys } from "@/lib/insights/keys";
import { w3Api } from "@/lib/insights/w3/api";
import { gatherRows, type TrackSource } from "@/lib/insights/w3/hooks";
import type { LibraryRepair } from "@/lib/insights/w3/types";
import { plural } from "@/lib/insights/w3/words";

/** The two that come back to Insights: the possible doubles have a page here. */
const HERE: Record<string, string> = { merge_artists: "/insights/library/duplicates?kind=artists", merge_albums: "/insights/library/duplicates?kind=albums" };

/** The page a repair opens; null: it isn't one page for the whole list. */
export function repairHref(repair: Pick<LibraryRepair, "key" | "kind" | "path">): string | null {
  if (repair.kind !== "page" || repair.path.includes("{track_id}")) return null;
  return HERE[repair.key] ?? repair.path;
}

/** Done one track at a time, on the track's own page. */
export const perTrack = (repair: Pick<LibraryRepair, "kind" | "path">) => repair.kind === "track" || (repair.kind === "page" && repair.path.includes("{track_id}"));

function Row({ repair, sentence, children }: { repair: LibraryRepair; sentence?: string; children?: ReactNode }) {
  return (
    <li className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b py-2.5 last:border-b-0" data-testid={`repair-${repair.key}`}>
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <p className="text-sm font-medium">{repair.label}</p>
        <p className="text-xs text-pretty text-muted-foreground">{sentence ?? repair.sentence}</p>
      </div>
      {children}
    </li>
  );
}

function StartButton({ repair, ids, total }: { repair: LibraryRepair; ids?: (most: number) => Promise<string[]>; total?: number | null }) {
  const queryClient = useQueryClient();
  const most = Math.min(repair.max_tracks ?? 500, 1000);
  const count = total === undefined || total === null ? most : Math.min(total, most);
  const run = useMutation({
    mutationFn: async () => {
      const tracks = ids ? await ids(most) : [];
      if (ids && tracks.length === 0) throw new Error("There are no tracks left to do this for.");
      return w3Api.repair(repair, tracks);
    },
    onSuccess: () => {
      toast.success(`${repair.label}: started`, { description: "It works in the background. Check the library again when it’s done to see what is left." });
      void queryClient.invalidateQueries({ queryKey: insightsKeys.library });
    },
    onError: (error) => toast.error(errorMessage(error, `Couldn’t start “${repair.label}”.`)),
  });
  return (
    <Button variant="outline" size="sm" onClick={() => run.mutate()} disabled={run.isPending} aria-label={`Start: ${repair.label}`}>
      {run.isPending ? "Starting…" : ids ? `Start for ${plural(count, "track")}` : "Start"}
    </Button>
  );
}

/** `source`: the list, for the repairs that take its tracks. */
export function Repairs({ repairs, source, total }: { repairs: readonly LibraryRepair[]; source: TrackSource<unknown>; total: number | null }) {
  if (repairs.length === 0) return null;
  const ids = async (most: number) => [...new Set((await gatherRows(source.load, true, most)).flatMap((r) => r.trackId ?? []))];
  return (
    <section aria-label="What you can do" className="min-w-0 rounded-2xl border bg-card px-4 pt-3.5 pb-1 md:px-5" data-testid="insights-repairs">
      <h3 className="text-sm font-semibold">What you can do</h3>
      <ul className="grid">
        {repairs.map((repair) => {
          const href = repairHref(repair);
          if (!repair.available) return <Row key={repair.key} repair={repair} sentence="Turned off on this server, or it can’t do this. An administrator can change that." />;
          if (perTrack(repair)) return <Row key={repair.key} repair={repair} sentence={`${repair.kind === "page" ? "Correct one track at a time" : repair.sentence.replace(/\.$/, "")}: choose “Versions and credits” in a track’s menu below.`} />;
          return (
            <Row key={repair.key} repair={repair}>
              {href ? (
                <Button asChild variant="outline" size="sm">
                  <Link href={href} aria-label={`Open: ${repair.label}`}>
                    Open
                  </Link>
                </Button>
              ) : (
                <StartButton repair={repair} ids={repair.kind === "tracks" ? ids : undefined} total={total} />
              )}
            </Row>
          );
        })}
      </ul>
    </section>
  );
}
