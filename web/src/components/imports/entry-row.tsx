"use client";

import { ArrowRight, Check, Download, ExternalLink, MoreHorizontal, Search, SkipForward, X } from "lucide-react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { ApiTrack, ImportDecisionAction, ImportEntry } from "@/lib/api/types";
import { decisionLabel, type MatchThresholds } from "@/lib/imports/match-explain";
import { formatDuration } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { EntryStatusBadge, ScoreBadge } from "./import-badges";

function LocalTrack({ track, suggested }: { track: ApiTrack; suggested: boolean }) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <Artwork src={track.artwork_url} size={64} className="size-10" sizes="40px" />
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">
          {suggested && <span className="mr-1.5 text-xs font-normal text-warning">Suggested:</span>}
          {track.title}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {track.artists.map((a) => a.name).join(", ")}
          {track.album ? ` · ${track.album.title}` : ""} · {formatDuration(track.duration_ms / 1000)}
        </p>
      </div>
    </div>
  );
}

export interface EntryRowProps {
  entry: ImportEntry;
  thresholds?: MatchThresholds;
  canAcquire: boolean;
  busy: boolean;
  onDecide: (entry: ImportEntry, action: ImportDecisionAction, trackId?: string) => void;
  onSearch: (entry: ImportEntry) => void;
  onAcquire: (entry: ImportEntry) => void;
}

/** One imported row: what the file said vs. the local track it links (or could link) to. */
export function EntryRow({ entry, thresholds, canAcquire, busy, onDecide, onSearch, onAcquire }: EntryRowProps) {
  const label = `${entry.title}${entry.artists.length ? ` by ${entry.artists.join(", ")}` : ""}`;
  const decided = decisionLabel(entry.decision);
  const otherCandidates = entry.candidates.filter((c) => c.track.id !== entry.track?.id);
  const canDownload = canAcquire && Boolean(entry.source_url) && entry.status !== "matched";
  const showTrack = entry.track && (entry.status === "matched" || entry.status === "review");

  return (
    <li
      className="grid min-w-0 gap-3 px-3 py-3 lg:grid-cols-[2.25rem_minmax(0,1fr)_1.25rem_minmax(0,1fr)_17rem] lg:items-center xl:grid-cols-[2.25rem_minmax(0,1fr)_1.25rem_minmax(0,1fr)_23rem]"
      data-testid="import-entry"
      data-status={entry.status}
      aria-label={label}
    >
      <span className="hidden text-right font-mono text-xs tabular-nums text-muted-foreground lg:block">{entry.position + 1}</span>
      <div className="min-w-0">
        <p className="flex min-w-0 items-center gap-1.5 text-sm font-medium">
          <span className="font-mono text-xs font-normal text-muted-foreground lg:hidden">{entry.position + 1}.</span>
          <span className="truncate">{entry.title}</span>
          {entry.source_url && (
            <a href={entry.source_url} target="_blank" rel="noopener noreferrer" className="shrink-0 rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring" aria-label={`Open the source of ${entry.title}`}>
              <ExternalLink className="size-3.5" aria-hidden />
            </a>
          )}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {[entry.artists.join(", ") || "Unknown artist", entry.album, entry.duration_ms ? formatDuration(entry.duration_ms / 1000) : null].filter(Boolean).join(" · ")}
        </p>
      </div>
      <ArrowRight className="hidden size-4 text-muted-foreground lg:block" aria-hidden />
      <div className="min-w-0">
        {showTrack ? (
          <LocalTrack track={entry.track!} suggested={entry.status === "review"} />
        ) : (
          <p className={cn("text-sm text-muted-foreground", entry.status === "rejected" && "line-through")}>
            {entry.status === "skipped" ? "Skipped: left out of the playlist" : entry.status === "pending" ? "Waiting to be matched" : "No match in your library"}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2 lg:justify-end">
        <ScoreBadge score={entry.score} factors={entry.factors} entry={entry} thresholds={thresholds} label={entry.title} />
        <EntryStatusBadge status={entry.status} />
        {decided && entry.status === "matched" && <span className="hidden text-xs text-muted-foreground xl:inline">{decided}</span>}
        {entry.status === "review" && entry.track && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => onDecide(entry, "accept")} aria-label={`Accept suggestion for ${entry.title}`}>
            <Check aria-hidden /> Accept
          </Button>
        )}
        {(entry.status === "unmatched" || entry.status === "rejected") && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => onSearch(entry)} aria-label={`Find a track for ${entry.title}`}>
            <Search aria-hidden /> Find
          </Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" aria-label={`More actions for ${entry.title}`} disabled={busy}>
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-64">
            {entry.status === "review" && entry.track && (
              <DropdownMenuItem onSelect={() => onDecide(entry, "accept")}>
                <Check aria-hidden /> Accept suggestion
              </DropdownMenuItem>
            )}
            {otherCandidates.length > 0 && (
              <DropdownMenuSub>
                <DropdownMenuSubTrigger>Other candidates</DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="w-72">
                  {otherCandidates.map((c) => (
                    <DropdownMenuItem key={c.track.id} onSelect={() => onDecide(entry, "select", c.track.id)}>
                      <span className="min-w-0 flex-1 truncate">
                        {c.track.title} <span className="text-muted-foreground">· {c.track.artists.map((a) => a.name).join(", ")}</span>
                      </span>
                      <span className="font-mono text-xs text-muted-foreground">{c.score}</span>
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            )}
            <DropdownMenuItem onSelect={() => onSearch(entry)}>
              <Search aria-hidden /> {entry.status === "matched" ? "Choose a different track…" : "Search the library…"}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            {entry.status !== "rejected" && (
              <DropdownMenuItem onSelect={() => onDecide(entry, "reject")}>
                <X aria-hidden /> {entry.status === "matched" ? "Unlink (reject match)" : "Reject suggestion"}
              </DropdownMenuItem>
            )}
            {entry.status !== "skipped" && (
              <DropdownMenuItem onSelect={() => onDecide(entry, "skip")}>
                <SkipForward aria-hidden /> Skip this track
              </DropdownMenuItem>
            )}
            {canDownload && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={() => onAcquire(entry)}>
                  <Download aria-hidden /> Download from source
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </li>
  );
}
