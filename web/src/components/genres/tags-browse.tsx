"use client";

import { ChevronRight, Hash } from "lucide-react";
import Link from "next/link";
import { CatalogBrowse } from "@/components/library/catalog-browse";
import { useTags } from "@/components/metadata/use-tags";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { cn } from "@/lib/utils";

const count = (n: number) => `${n.toLocaleString()} track${n === 1 ? "" : "s"}`;

/** Tags section for the browse overview. */
export function TagSection() {
  const tags = useTags();
  const canEdit = useCanEditMetadata();
  return (
    <section aria-labelledby="tags-title" className="grid min-w-0 gap-4">
      <div className="grid gap-1">
        <h2 id="tags-title" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <Hash className="size-4 text-muted-foreground" aria-hidden /> Tags
        </h2>
        <p className="text-sm text-muted-foreground">Your own labels, shared across the library.{canEdit && " Add them in a track’s editor or to many tracks at once."}</p>
      </div>
      {tags.isPending ? (
        <Skeleton className="h-10" />
      ) : tags.isError ? (
        <ErrorState error={tags.error} title="Couldn’t load tags" onRetry={() => void tags.refetch()} />
      ) : tags.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No tags yet.</p>
      ) : (
        <ul className="flex min-w-0 flex-wrap gap-2" aria-label="Tags">
          {tags.data.items.map((tag) => (
            <li key={tag.id} className="min-w-0" data-testid="tag-tile">
              <Link
                href={`/tags/${tag.id}`}
                className={cn(
                  "inline-flex h-9 max-w-full items-center gap-2 rounded-full border bg-card px-3.5 text-sm outline-none transition-colors duration-150 hover:border-foreground/30 focus-visible:ring-2 focus-visible:ring-ring",
                  tag.track_count === 0 && "text-muted-foreground",
                )}
              >
                <span className="truncate font-medium">{tag.name}</span>
                <span className="font-mono text-xs text-muted-foreground">{tag.track_count}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function TagDetail({ id }: { id: string }) {
  const tags = useTags();
  if (tags.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-12 w-1/2" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (tags.isError) return <ErrorState className="mt-8" error={tags.error} title="Couldn’t load this tag" onRetry={() => void tags.refetch()} />;
  const tag = tags.data.items.find((t) => t.id === id);
  if (!tag) return <ErrorState className="mt-8" error={new Error("It may have been deleted or renamed.")} title="This tag doesn’t exist" />;
  return (
    <CatalogBrowse
      eyebrow="Tag"
      title={tag.name}
      breadcrumb={
        <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
          <Link href="/genres" className="rounded-sm outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            Browse
          </Link>
          <ChevronRight className="size-3.5" aria-hidden />
          <span>Tags</span>
        </nav>
      }
      description={<p>{count(tag.track_count)} with this tag.</p>}
      trackFilter={{ tag_id: tag.id, sort: "title" }}
      context={{ type: "tag", id: tag.id }}
      emptyTitle="No tracks with this tag"
      emptyDescription="Tag tracks in their editor, or select several and add tags in bulk."
    />
  );
}
