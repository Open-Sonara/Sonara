"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { CatalogBrowse } from "@/components/library/catalog-browse";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { moodsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { languageHasFilter, languageLabel, normalizeLanguageCode } from "@/lib/metadata/languages";
import { useLanguages } from "./moods-and-languages";

function Crumb({ label }: { label: string }) {
  return (
    <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
      <Link href="/genres" className="rounded-sm outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
        Browse
      </Link>
      <ChevronRight className="size-3.5" aria-hidden />
      <span>{label}</span>
    </nav>
  );
}

export function MoodDetail({ id }: { id: string }) {
  const canEdit = useCanEditMetadata();
  const mood = useQuery({ queryKey: queryKeys.mood(id), queryFn: () => moodsApi.get(id), retry: false });
  if (mood.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-12 w-1/2" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (mood.isError) {
    const missing = isApiError(mood.error) && (mood.error.status === 404 || mood.error.status === 422);
    return <ErrorState className="mt-8" error={mood.error} title={missing ? "This mood doesn’t exist" : "Couldn’t load this mood"} onRetry={missing ? undefined : () => void mood.refetch()} />;
  }
  const m = mood.data;
  const noun = m.kind === "mood" ? "mood" : "activity";
  return (
    <CatalogBrowse
      eyebrow={m.kind === "mood" ? "Mood" : "Activity"}
      title={m.name}
      breadcrumb={<Crumb label={m.name} />}
      description={
        <>
          {m.description && <p className="pb-1">{m.description}</p>}
          <p>
            {m.track_count.toLocaleString()} track{m.track_count === 1 ? "" : "s"}. Assignments come from tags, MusicBrainz and (if enabled) audio analysis; only those Sonara
            is fairly sure of count here.
            {canEdit && ` Fix a track with Edit details, or review uncertain ones on the review page.`}
          </p>
        </>
      }
      trackFilter={{ mood_id: m.id, sort: "title" }}
      context={{ type: noun, id: m.id }}
      emptyTitle={`No tracks with this ${noun} yet`}
      emptyDescription={`Tracks appear here when their tags, MusicBrainz or analysis point to “${m.name}”, or when someone sets it in the editor.`}
    />
  );
}

export function LanguageDetail({ code: raw }: { code: string }) {
  const code = normalizeLanguageCode(decodeURIComponent(raw));
  const languages = useLanguages();
  if (!code) return <ErrorState className="mt-8" error={new Error("Language codes look like “en”, “ja”, “pt-BR” or “zxx”.")} title="That isn’t a language code" />;
  if (!languageHasFilter(code)) {
    const unknown = languages.data?.items.find((l) => l.code === "und")?.track_count;
    return (
      <ErrorState
        className="mt-8"
        error={new Error(`${unknown === undefined ? "Some" : unknown.toLocaleString()} track${unknown === 1 ? " has" : "s have"} no known language. They can’t be listed by language; set one in the editor.`)}
        title="Unknown language"
      />
    );
  }
  const label = languageLabel(code);
  const count = languages.data?.items.find((l) => l.code.toLowerCase() === code.toLowerCase())?.track_count;
  return (
    <CatalogBrowse
      eyebrow="Language"
      title={label}
      breadcrumb={<Crumb label={label} />}
      description={
        <p>
          {count === undefined ? "" : `${count.toLocaleString()} track${count === 1 ? "" : "s"} · `}
          <span className="font-mono">{code}</span>
          {code === "zxx" ? " · tracks without lyrics" : ""}
        </p>
      }
      trackFilter={{ language: code, sort: "title" }}
      context={{ type: "language", id: code }}
      emptyTitle={`No tracks in ${label}`}
      emptyDescription="Tracks appear here when their tags, MusicBrainz or your edits give them this language."
    />
  );
}
