"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronRight, CornerLeftUp, Folder, FolderLock, HardDrive, Lock } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { libraryApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { BrowseEntry } from "@/lib/api/types";
import { cn } from "@/lib/utils";

interface DirectoryBrowserDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSelect: (path: string, info: { writable: boolean }) => void;
  title?: string;
  description?: string;
  /** Only allow choosing folders Sonara can write to (managed / create). */
  requireWritable?: boolean;
  initialPath?: string | null;
}

/** Folder picker restricted (by the server) to the allowed library bases. */
export function DirectoryBrowserDialog(props: DirectoryBrowserDialogProps) {
  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        {/* Remount per opening so navigation state starts fresh. */}
        {props.open && <BrowserBody {...props} />}
      </DialogContent>
    </Dialog>
  );
}

function BrowserBody({
  onOpenChange,
  onSelect,
  title = "Choose a folder",
  description = "Only folders inside the server’s allowed library locations are shown.",
  requireWritable = false,
  initialPath = null,
}: DirectoryBrowserDialogProps) {
  const [path, setPath] = useState<string | null>(initialPath || null);
  const [current, setCurrent] = useState<Pick<BrowseEntry, "readable" | "writable"> | null>(null);
  const browse = useQuery({
    queryKey: queryKeys.libraryBrowse(path),
    queryFn: () => libraryApi.browse(path),
    staleTime: 10_000,
  });

  const go = (next: string | null, info: Pick<BrowseEntry, "readable" | "writable"> | null) => {
    setPath(next);
    setCurrent(info);
  };

  const data = browse.data;
  const atBases = !path;
  const writable = current?.writable ?? false;
  const canChoose = Boolean(path) && (!requireWritable || writable);
  const segments = path ? path.split("/").filter(Boolean) : [];

  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>

      <div className="flex min-w-0 items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label="Up one level"
          disabled={atBases}
          onClick={() => go(data?.parent ?? null, null)}
        >
          <CornerLeftUp aria-hidden />
        </Button>
        <nav aria-label="Current folder" className="min-w-0 flex-1 overflow-x-auto">
          <ol className="flex items-center gap-1 whitespace-nowrap font-mono text-xs text-muted-foreground">
            <li>
              <button type="button" className="rounded px-1 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring outline-none" onClick={() => go(null, null)}>
                Locations
              </button>
            </li>
            {segments.map((segment, i) => (
              <li key={`${segment}-${i}`} className="flex items-center gap-1">
                <ChevronRight className="size-3" aria-hidden />
                <span className={cn(i === segments.length - 1 && "text-foreground")} aria-current={i === segments.length - 1 ? "location" : undefined}>
                  {segment}
                </span>
              </li>
            ))}
          </ol>
        </nav>
      </div>

      <div className="scrollbar-thin -mx-1 max-h-72 min-h-40 overflow-y-auto px-1">
        {browse.isPending ? (
          <div className="grid gap-1.5" aria-hidden>
            {Array.from({ length: 5 }, (_, i) => (
              <Skeleton key={i} className="h-9" />
            ))}
          </div>
        ) : browse.isError ? (
          <ErrorState
            error={browse.error}
            title="Couldn’t open this folder"
            onRetry={() => (path ? go(null, null) : void browse.refetch())}
          />
        ) : data && data.entries.length === 0 ? (
          <EmptyState
            icon={Folder}
            title={atBases ? "No allowed locations" : "No subfolders"}
            description={
              atBases
                ? "The server has no allowed library locations. Set SONARA_LIBRARY_BASES and mount your music there."
                : "This folder has no visible subfolders. Hidden folders are not shown."
            }
          />
        ) : (
          <ul className="grid gap-0.5" aria-label={atBases ? "Allowed locations" : "Subfolders"}>
            {data?.entries.map((entry) => {
              const Icon = atBases ? HardDrive : entry.readable ? Folder : FolderLock;
              return (
                <li key={entry.path}>
                  <button
                    type="button"
                    disabled={!entry.readable}
                    onClick={() => go(entry.path, entry)}
                    className="flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm outline-none transition-colors duration-150 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                    <span className="min-w-0 flex-1 truncate">{atBases ? entry.path : entry.name}</span>
                    {!entry.readable ? (
                      <span className="text-xs text-muted-foreground">No access</span>
                    ) : !entry.writable ? (
                      <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                        <Lock className="size-3" aria-hidden /> Read-only
                      </span>
                    ) : null}
                    <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {path && requireWritable && !writable && (
        <p className="text-xs text-muted-foreground">
          Sonara can’t write to this folder, so it can’t be used for a managed library.
        </p>
      )}

      <DialogFooter>
        <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
          Cancel
        </Button>
        <Button
          type="button"
          disabled={!canChoose}
          onClick={() => {
            if (!path) return;
            onSelect(path, { writable });
            onOpenChange(false);
          }}
        >
          {path ? "Use this folder" : "Choose a location"}
        </Button>
      </DialogFooter>
    </>
  );
}
