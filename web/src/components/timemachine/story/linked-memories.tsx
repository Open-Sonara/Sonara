"use client";

/**
 * Sonara Time Machine (Phase 41), W3: the memories that refer to something (an era, a chapter), newest first, with
 * "Write a memory" that starts one already referring to it (`/time-machine/memories?write=1&ref_kind=…&ref_id=…`).
 */
import { useQuery } from "@tanstack/react-query";
import { NotebookPen } from "lucide-react";
import Link from "next/link";
import { useId } from "react";
import { Button } from "@/components/ui/button";
import { ListSkeleton } from "@/components/ui/states";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { memoriesApi, memoryKeys, memoryTitle } from "@/lib/timemachine/memories";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import type { ReferenceKind } from "@/lib/timemachine/references";

export function writeMemoryHref(refKind: ReferenceKind, refId: string): string {
  return `/time-machine/memories?write=1&ref_kind=${encodeURIComponent(refKind)}&ref_id=${encodeURIComponent(refId)}`;
}

export function LinkedMemories({ refKind, refId }: { refKind: ReferenceKind; refId: string }) {
  const titleId = useId();
  const filters = { ref_kind: refKind, ref_id: refId };
  const memories = useQuery({ queryKey: memoryKeys.list(filters), queryFn: () => memoriesApi.list(filters, null, 20), retry: retryUnlessDisabled });
  if (!timeMachinePageBuilt("memories")) return null;
  const items = memories.data?.items ?? [];
  return (
    <section aria-labelledby={titleId} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-linked-memories">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={titleId} className="text-base font-semibold tracking-tight">
          Memories
        </h3>
        <Button asChild variant="outline" size="sm">
          <Link href={writeMemoryHref(refKind, refId)}>
            <NotebookPen aria-hidden /> Write a memory
          </Link>
        </Button>
      </div>
      {memories.isPending ? (
        <ListSkeleton rows={2} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No memories refer to it yet.</p>
      ) : (
        <ul className="grid gap-1.5">
          {items.map((m) => (
            <li key={m.id}>
              <Link href={`/time-machine/memories/${m.id}`} className="grid gap-0.5 rounded-lg border px-3 py-2 text-sm outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring">
                <span className="font-medium">{memoryTitle(m)}</span>
                {m.date && <span className="text-xs text-muted-foreground">{m.date.label}</span>}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
