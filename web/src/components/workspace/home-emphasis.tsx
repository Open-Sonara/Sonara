"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { Artwork } from "@/components/player/artwork";
import { workspaceApi } from "@/lib/api/endpoints";
import { entryHref } from "@/lib/workspace/workspace";
import { useManagementCounts } from "./destination-pages";

/** Recently played collections (Liked Songs, playlists, albums, artists) for Home. */
export function RecentCollections() {
  const recent = useQuery({ queryKey: ["me", "library", "recent"], queryFn: () => workspaceApi.recent(8) });
  const items = (recent.data?.items ?? []).filter((e) => entryHref(e));
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="home-recent" className="grid min-w-0 gap-3" data-testid="home-recent-collections">
      <h2 id="home-recent" className="text-lg font-semibold tracking-tight">
        Jump back in
      </h2>
      <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {items.map((e) => (
          <li key={e.key}>
            <Link href={entryHref(e)!} className="flex min-w-0 items-center gap-3 rounded-xl bg-accent/40 p-2 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
              <Artwork src={e.artwork_url ?? e.cover_urls[0] ?? null} size={64} className="size-12" rounded={e.kind === "artist" ? "rounded-full" : "rounded-md"} sizes="48px" />
              <span className="min-w-0 truncate text-sm font-medium">{e.title}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

const CARDS: { id: string; title: string; href: string; unit: string }[] = [
  { id: "recognition", title: "Unidentified tracks", href: "/library/recognition", unit: "to review" },
  { id: "duplicates", title: "Duplicates", href: "/library/duplicates", unit: "open" },
  { id: "inbox", title: "Inbox", href: "/library/inbox", unit: "waiting" },
  { id: "quarantine", title: "Quarantine", href: "/library/inbox?tab=quarantine", unit: "files" },
  { id: "video-review", title: "Music videos", href: "/library/videos", unit: "suggestions" },
];

/** Management cards for Home: real counts only, for what the user may see. */
export function ManagementCards() {
  const counts = useManagementCounts();
  const cards = CARDS.filter((c) => counts[c.id] !== undefined);
  if (cards.length === 0) return null;
  return (
    <section aria-labelledby="home-manage" className="grid min-w-0 gap-3" data-testid="home-management">
      <h2 id="home-manage" className="text-lg font-semibold tracking-tight">
        <Link href="/manage" className="hover:underline">
          Music management
        </Link>
      </h2>
      <ul className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {cards.map((c) => (
          <li key={c.id}>
            <Link href={c.href} className="grid gap-1 rounded-2xl border bg-card p-4 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
              <span className="text-xs font-medium text-muted-foreground">{c.title}</span>
              <span className="text-2xl font-semibold">{(counts[c.id] ?? 0).toLocaleString("en-US")}</span>
              <span className="text-xs text-muted-foreground">{c.unit}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
