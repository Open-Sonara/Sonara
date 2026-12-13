"use client";

/**
 * Sonara Time Machine (Phase 41), W3: Life chapters (`/time-machine/chapters`): the times of their life the person
 * named, newest start first, each in its own colour (a theme chart token picked from its id, the same on the timeline)
 * with its dates, tags and what it refers to. A tag filter, and "New chapter".
 */
import { useQuery } from "@tanstack/react-query";
import { BookOpen, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { chapterColor, chapterKeys, chaptersApi, type Chapter } from "@/lib/timemachine/chapters";
import { countLabel } from "@/lib/timemachine/format";
import { imageSrc } from "@/lib/timemachine/images";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { TimeMachineOff } from "../time-machine-shell";
import { ChapterFormDialog } from "./chapter-form";

export function ChapterCard({ chapter }: { chapter: Chapter }) {
  return (
    <li className="flex min-w-0 gap-3 overflow-hidden rounded-2xl border bg-card" data-testid="timemachine-chapter-card">
      <span className="w-1.5 shrink-0" style={{ background: chapterColor(chapter.id) }} aria-hidden />
      <div className="flex min-w-0 flex-1 gap-3 py-4 pr-4">
        {chapter.image && (
          // eslint-disable-next-line @next/next/no-img-element -- the person's own image, served by Sonara only to them
          <img src={imageSrc(chapter.image)} alt="" className="size-20 shrink-0 rounded-xl border object-cover" loading="lazy" />
        )}
        <div className="grid min-w-0 flex-1 content-start gap-1">
          <Link href={`/time-machine/chapters/${chapter.id}`} className="min-w-0 rounded font-semibold break-words underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {chapter.title}
          </Link>
          <p className="text-sm text-muted-foreground">{[chapter.label, chapter.refs_count ? countLabel(chapter.refs_count, "reference") : null].filter(Boolean).join(" · ")}</p>
          {chapter.description && <p className="line-clamp-2 text-sm break-words">{chapter.description}</p>}
          {chapter.tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {chapter.tags.map((t) => (
                <span key={t} className="rounded-full border px-2 py-px text-xs text-muted-foreground">
                  {t}
                </span>
              ))}
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

export function ChaptersPage() {
  const router = useRouter();
  const [tag, setTag] = useState("");
  const [creating, setCreating] = useState(false);
  const tagQ = useDebouncedValue(tag.trim().toLowerCase(), 300) || null;
  const list = useQuery({ queryKey: chapterKeys.list(tagQ), queryFn: () => chaptersApi.list({ tag: tagQ }), retry: retryUnlessDisabled });
  if (list.isError && disabledReason(list.error)) return <TimeMachineOff reason={disabledReason(list.error)!} />;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-chapters">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Life chapters</h2>
          <p className="max-w-prose text-sm text-muted-foreground">Times of your life you name yourself, like a school, a city or a job. See what you listened to then, make a soundtrack of it or compare it with now.</p>
        </div>
        <Button onClick={() => setCreating(true)} data-testid="timemachine-chapter-create">
          <Plus aria-hidden /> New chapter
        </Button>
      </div>
      <FormField label="Tag" className="w-full min-[420px]:w-56">
        {(control) => <Input {...control} value={tag} onChange={(e) => setTag(e.target.value)} autoComplete="off" />}
      </FormField>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your life chapters" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <EmptyState
          icon={BookOpen}
          title={tagQ ? "No chapters with this tag" : "No life chapters yet"}
          description={tagQ ? "Try another tag." : "Add a chapter with a name and its years, or even just a year. It doesn’t need to be exact."}
        />
      ) : (
        <ul className="grid gap-2" aria-label="Your life chapters">
          {list.data.items.map((c) => (
            <ChapterCard key={c.id} chapter={c} />
          ))}
        </ul>
      )}
      {creating && <ChapterFormDialog open={creating} onOpenChange={setCreating} onSaved={(c) => router.push(`/time-machine/chapters/${c.id}`)} />}
    </div>
  );
}
