"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { useGenres } from "@/components/metadata/genre-picker";
import { SingleSelect } from "@/components/smart/single-select";
import { FormField } from "@/components/ui/form-field";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { searchApi } from "@/lib/api/endpoints";
import type { RewindScope } from "@/lib/api/types";
import { buildGenreTree, flattenTree } from "@/lib/metadata/genre-tree";
import { rewindHref } from "@/lib/rewind/rewind";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

type About = "all" | RewindScope["kind"];

const ABOUT: { value: About; label: string }[] = [
  { value: "all", label: "All your listening" },
  { value: "artist", label: "One artist" },
  { value: "genre", label: "One genre" },
];

/** What the Rewind of a period is about: all listening, or one artist's or genre's part of it. Choosing opens it. */
export function ScopeChooser({ period, scope, name }: { period: string; scope: Pick<RewindScope, "kind" | "id"> | null; name?: string }) {
  const router = useRouter();
  const [about, setAbout] = useState<About>(scope?.kind ?? "all");
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const found = useQuery({ queryKey: ["search", "rewind-artist", q], queryFn: ({ signal }) => searchApi.search(q, 15, signal), enabled: about === "artist" && q.length > 0 });
  const genres = useGenres();
  const genreOptions = useMemo(() => flattenTree(buildGenreTree(genres.data?.items ?? [])).map((g) => ({ value: g.id, label: g.name, depth: g.depth })), [genres.data]);
  const artistOptions = (found.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  const chosen = scope && scope.kind === about ? scope.id : null;

  const change = (next: About) => {
    setAbout(next);
    setQuery("");
    if (next === "all" && scope) router.push(rewindHref(period));
  };
  const open = (id: string) => {
    if (about !== "all" && id !== scope?.id) router.push(rewindHref(period, { kind: about, id }));
  };

  return (
    <div className="grid min-w-0 gap-3 sm:grid-cols-[minmax(0,14rem)_minmax(0,20rem)] sm:items-end" data-testid="rewind-scope">
      <FormField label="About">
        {(control) => (
          <Select value={about} onValueChange={(v) => change(v as About)}>
            <SelectTrigger {...control} className="w-full" data-testid="rewind-scope-kind">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ABOUT.map((o) => (
                <SelectItem key={o.value} value={o.value}>
                  {o.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </FormField>
      {about === "artist" && (
        <SingleSelect
          value={chosen}
          onChange={open}
          options={artistOptions}
          placeholder="Search for an artist"
          label="Artist"
          selectedLabel={name}
          loading={found.isFetching}
          onQueryChange={setQuery}
          emptyText={q ? "No artist matches." : "Type to search."}
          nameWithValue
        />
      )}
      {about === "genre" && (
        <SingleSelect value={chosen} onChange={open} options={genreOptions} placeholder="Choose a genre" label="Genre" selectedLabel={name} loading={genres.isPending} emptyText="No genre matches." nameWithValue />
      )}
    </div>
  );
}
