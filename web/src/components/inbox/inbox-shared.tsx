"use client";

import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { libraryApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxItem, LibraryRoot } from "@/lib/api/types";
import { changeRows, inboxReasonLabel, INBOX_REASONS, relatedVersionText, sourceLabel } from "@/lib/inbox/inbox";
import { tierInfo } from "@/lib/library/duplicates";
import { scorePercent } from "@/lib/library/recognition";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";

export function useLibraryRoots() {
  return useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, staleTime: 60_000 });
}

export function rootName(roots: LibraryRoot[] | undefined, id: string | null | undefined, kind?: string): string {
  if (kind === "video") return "Music videos";
  if (!id) return "No library";
  return roots?.find((r) => r.id === id)?.name ?? "A library that no longer exists";
}

/** A path shown whole: wraps anywhere so long paths never push the page sideways. */
export function PathLine({ label, path, className }: { label?: string; path: string; className?: string }) {
  return (
    <p className={cn("min-w-0 font-mono text-xs break-all", className)}>
      {label && <span className="font-sans text-muted-foreground">{label} </span>}
      {path}
    </p>
  );
}

/** Opens the album (or artist) of a library track. */
export function LibraryTrackLink({ trackId, children }: { trackId: string; children: ReactNode }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  return (
    <Button
      size="xs"
      variant="ghost"
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        try {
          const t = await tracksApi.get(trackId);
          if (t.album) router.push(`/albums/${t.album.id}`);
          else if (t.artists[0]) router.push(`/artists/${t.artists[0].id}`);
          else toast.info("That track has no album or artist page.");
        } catch (error) {
          toast.error(errorMessage(error, "Couldn’t find that track in your library."));
        } finally {
          setBusy(false);
        }
      }}
    >
      <ExternalLink aria-hidden /> {children}
    </Button>
  );
}

/** Everything an item's journal says: destination, changes, source, duplicates, template and rule. */
export function ItemFacts({ item, roots }: { item: InboxItem; roots: LibraryRoot[] | undefined }) {
  const d = item.details ?? {};
  const changes = changeRows(d.changes);
  const source = sourceLabel(d.source);
  const tier = typeof d.duplicate_tier === "number" ? tierInfo(d.duplicate_tier) : undefined;
  const facts: string[] = [];
  if (source) facts.push(item.score !== null && item.score !== undefined ? `${source} (${scorePercent(item.score)})` : source);
  if (tier) facts.push(`Duplicate: ${tier.label.toLowerCase()}`);
  if (item.kind === "video") facts.push("Music video");
  if (d.template) facts.push(`Template: ${d.template.replace(/_/g, " ")}`);
  if (d.rule) facts.push(`Rule: ${d.rule}`);
  if (d.musicbrainz?.method) facts.push(`MusicBrainz: by ${d.musicbrainz.method === "isrc" ? "ISRC" : "recording id"}`);
  if (d.musicbrainz?.error) facts.push("MusicBrainz unreachable");
  if (item.operation) facts.push(`Operation: ${item.operation}`);
  if (d.codec) facts.push([d.codec.toUpperCase(), d.bitrate ? `${d.bitrate} kbps` : null, d.lossless ? "lossless" : null].filter(Boolean).join(" "));
  facts.push(formatBytes(item.size_bytes));
  return (
    <div className="grid min-w-0 gap-2">
      <PathLine label="From" path={item.source_path} />
      {item.destination_path && <PathLine label={`To ${rootName(roots, item.destination_root_id, item.kind)}:`} path={item.destination_path} />}
      {item.quarantine_path && <PathLine label="In quarantine:" path={item.quarantine_path} />}
      {item.reason && (
        <p className="text-xs">
          <span className="font-medium">{inboxReasonLabel(item.reason)}.</span>{" "}
          <span className="text-muted-foreground">{INBOX_REASONS[item.reason]?.description}</span>
        </p>
      )}
      {item.error && <p className="break-words rounded-md border border-destructive/40 bg-destructive/10 px-2 py-1 text-xs">{item.error}</p>}
      {d.related_to && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" data-testid="inbox-related-version">
          <span className="min-w-0 text-pretty">{relatedVersionText(d.related_to)}</span>
          <LibraryTrackLink trackId={d.related_to.track_id}>Show it</LibraryTrackLink>
        </div>
      )}
      {d.album_group && (
        <p className="text-xs text-muted-foreground" data-testid="inbox-album-group">
          Filed with {d.album_group.files - 1} other file{d.album_group.files === 2 ? "" : "s"} of the album
          {d.album_group.album_artist ? ` by ${d.album_group.album_artist}` : ""}
          {d.album_group.various ? " (various artists)" : d.album_group.compilation ? " (compilation)" : ""}
          {d.album_group.discs && d.album_group.discs > 1 ? `, ${d.album_group.discs} discs` : ""}
          {d.album_group.genre ? `, genre ${d.album_group.genre}` : ""}.
        </p>
      )}
      {(d.skipped_destinations?.length ?? 0) > 0 && (
        <p className="text-xs text-muted-foreground">
          Skipped because they can’t receive files:{" "}
          {d.skipped_destinations!.map((s) => `${rootName(roots, s.root_id)}${s.rule ? ` (rule “${s.rule}”)` : " (default)"}`).join(", ")}.
        </p>
      )}
      {changes.length > 0 && (
        <div className="min-w-0 overflow-hidden rounded-lg border">
          <table className="w-full table-fixed text-xs">
            <caption className="sr-only">Metadata changes</caption>
            <thead className="bg-muted/50 text-left text-muted-foreground">
              <tr>
                <th scope="col" className="w-1/4 px-2 py-1 font-medium">
                  Field
                </th>
                <th scope="col" className="px-2 py-1 font-medium">
                  Before
                </th>
                <th scope="col" className="px-2 py-1 font-medium">
                  After
                </th>
              </tr>
            </thead>
            <tbody>
              {changes.map((c) => (
                <tr key={c.field} className="border-t align-top">
                  <th scope="row" className="px-2 py-1 text-left font-medium">
                    {c.field}
                  </th>
                  <td className="px-2 py-1 break-words text-muted-foreground">{c.before}</td>
                  <td className="px-2 py-1 break-words">{c.after}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ul className="flex flex-wrap gap-1" aria-label="Details">
        {facts.map((f) => (
          <li key={f} className="rounded-md border px-1.5 py-px text-[0.7rem] text-muted-foreground">
            {f}
          </li>
        ))}
      </ul>
    </div>
  );
}
