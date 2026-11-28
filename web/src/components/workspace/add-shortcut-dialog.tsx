"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bookmark, Check, Puzzle, Tags } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { genresApi, workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useModuleItems } from "@/components/modules/use-extensions";
import { LIBRARY_KEY, useLibraryEntries } from "@/lib/workspace/use-workspace";
import { routableDestinations } from "@/lib/workspace/workspace";

const GROUP_LABELS: Record<string, string> = { library: "Library pages", management: "Music management", settings: "Settings", administration: "Administration" };

/** Add a page or a genre to Your Library as a shortcut. */
export function AddShortcutDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const destinations = useQuery({ queryKey: ["me", "library", "destinations"], queryFn: workspaceApi.destinations });
  const genres = useQuery({ queryKey: ["genres"], queryFn: () => genresApi.list() });
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const add = async (key: string, title: string) => {
    setBusy(key);
    try {
      await workspaceApi.addItem(key);
      toast.success(`Added “${title}” to Your Library.`);
      void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add the shortcut."));
    } finally {
      setBusy(null);
    }
  };
  const all = routableDestinations(destinations.data?.items ?? []);
  const needle = q.trim().toLowerCase();
  const groups = ["library", "management", "settings", "administration"].map((g) => ({ g, items: all.filter((d) => d.group === g && (!needle || d.title.toLowerCase().includes(needle))) })).filter((x) => x.items.length > 0);
  const genreItems = (genres.data?.items ?? []).filter((g) => !needle || g.name.toLowerCase().includes(needle)).slice(0, 30);
  const library = useLibraryEntries("all", "custom", "");
  const inLibrary = new Set((library.data?.items ?? []).map((e) => e.key));
  const moduleItems = useModuleItems("sidebar").filter(({ item }) => item.key && (!needle || item.title.toLowerCase().includes(needle)));
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="add-shortcut">
        <DialogHeader>
          <DialogTitle>Add a library shortcut</DialogTitle>
          <DialogDescription>Pin any page or genre in Your Library for quick access.</DialogDescription>
        </DialogHeader>
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter" aria-label="Filter pages and genres" />
        {destinations.isPending ? (
          <Skeleton className="h-40" />
        ) : (
          <div className="grid gap-4">
            {groups.map(({ g, items }) => (
              <section key={g} className="grid gap-1" aria-label={GROUP_LABELS[g] ?? g}>
                <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{GROUP_LABELS[g] ?? g}</h3>
                <ul className="grid gap-0.5">
                  {items.map((d) => (
                    <li key={d.id} className="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-accent/50">
                      <Bookmark className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="min-w-0 flex-1 text-sm">
                        {d.title}
                        {d.description && <span className="block truncate text-xs text-muted-foreground">{d.description}</span>}
                      </span>
                      {d.added ? (
                        <span className="flex items-center gap-1 text-xs text-muted-foreground">
                          <Check className="size-3.5" aria-hidden /> Added
                        </span>
                      ) : (
                        <Button size="xs" variant="outline" disabled={busy === d.key} onClick={() => void add(d.key, d.title).then(() => void destinations.refetch())} aria-label={`Add ${d.title}`}>
                          Add
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            ))}
            {moduleItems.length > 0 && (
              <section className="grid gap-1" aria-label="Modules" data-testid="shortcut-modules">
                <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Modules</h3>
                <ul className="grid gap-0.5">
                  {moduleItems.map(({ module, item }) => (
                    <li key={item.key} className="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-accent/50">
                      <Puzzle className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="min-w-0 flex-1 text-sm">
                        {item.title}
                        <span className="block truncate text-xs text-muted-foreground">{item.description || module.name}</span>
                      </span>
                      {inLibrary.has(item.key!) ? (
                        <span className="flex items-center gap-1 text-xs text-muted-foreground">
                          <Check className="size-3.5" aria-hidden /> Added
                        </span>
                      ) : (
                        <Button size="xs" variant="outline" disabled={busy === item.key} onClick={() => void add(item.key!, item.title)} aria-label={`Add ${item.title}`}>
                          Add
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {genreItems.length > 0 && (
              <section className="grid gap-1" aria-label="Genres">
                <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Genres</h3>
                <ul className="grid gap-0.5">
                  {genreItems.map((g) => (
                    <li key={g.id} className="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-accent/50">
                      <Tags className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="min-w-0 flex-1 truncate text-sm">{g.name}</span>
                      <Button size="xs" variant="outline" disabled={busy === `genre:${g.id}`} onClick={() => void add(`genre:${g.id}`, g.name)} aria-label={`Add genre ${g.name}`}>
                        Add
                      </Button>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
