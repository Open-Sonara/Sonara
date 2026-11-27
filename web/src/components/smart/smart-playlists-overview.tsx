"use client";

import { Sparkles } from "lucide-react";
import Link from "next/link";
import { CARD_GRID, CardGridSkeleton } from "@/components/library/cards";
import { PageHeader } from "@/components/layout/page-header";
import { PlaylistCard } from "@/components/playlists/playlist-grid";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { useCanCreatePlaylists, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { useSmartTemplates } from "./smart-playlist-editor";

/** The user's smart playlists, plus templates to start from. */
export function SmartPlaylistsOverview() {
  const index = usePlaylistsIndex();
  const canCreate = useCanCreatePlaylists();
  const templates = useSmartTemplates(canCreate);
  const smart = (index.data?.playlists ?? []).filter((p) => p.kind === "smart");
  return (
    <div className="grid min-w-0 gap-8 pt-4">
      <PageHeader
        title="Smart Playlists"
        description="Playlists that update themselves from rules: genre, mood, year, tempo, your ratings and listening, and more."
        className="pb-0"
        actions={
          canCreate ? (
            <Button asChild>
              <Link href="/smart-playlists/new">
                <Sparkles aria-hidden /> New smart playlist
              </Link>
            </Button>
          ) : undefined
        }
      />
      {index.isPending ? (
        <CardGridSkeleton count={4} />
      ) : index.isError ? (
        <ErrorState error={index.error} title="Couldn’t load playlists" onRetry={() => void index.refetch()} />
      ) : smart.length === 0 ? (
        <EmptyState icon={Sparkles} title="No smart playlists yet" description={canCreate ? "Create one from scratch or start from a template below." : "Your role can’t create playlists."} />
      ) : (
        <div className={CARD_GRID} role="list" aria-label="Smart playlists">
          {smart.map((p) => (
            <div role="listitem" key={p.id} className="min-w-0">
              <PlaylistCard playlist={p} />
            </div>
          ))}
        </div>
      )}
      {canCreate && templates.data && templates.data.items.length > 0 && (
        <section aria-labelledby="templates-title" className="grid min-w-0 gap-3">
          <h2 id="templates-title" className="text-lg font-semibold tracking-tight">
            Start from a template
          </h2>
          <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-label="Templates">
            {templates.data.items.map((t) => (
              <li key={t.name} className="relative grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4 hover:border-foreground/25">
                <Link
                  href={`/smart-playlists/new?template=${encodeURIComponent(t.name)}`}
                  className="rounded-sm text-sm font-semibold outline-none after:absolute after:inset-0 hover:underline focus-visible:ring-2 focus-visible:ring-ring"
                >
                  {t.name}
                </Link>
                <p className="text-xs text-muted-foreground">{t.description}</p>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
