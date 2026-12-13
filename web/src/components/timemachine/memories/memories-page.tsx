"use client";

/**
 * Sonara Time Machine (Phase 41), W3: Memories (`/time-machine/memories`): what the person wrote about the music in
 * their life, newest date first (or newest written), with search, a tag, days and "with a reminder" as filters. "Write
 * a memory" opens the form; a link with `?write=1&ref_kind=…&ref_id=…` (or `ref_key=…`) opens it already referring to
 * an era, chapter, recording, album, artist or playlist.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { BellRing, NotebookPen, Search } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay } from "@/lib/timemachine/format";
import { imageSrc } from "@/lib/timemachine/images";
import { memoriesApi, memoryKeys, memoryTitle, type Memory, type MemoryFilters } from "@/lib/timemachine/memories";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { TimeMachineOff } from "../time-machine-shell";
import { MemoryFormDialog, usePrefillReference } from "./memory-form";

export function MemoryCard({ memory }: { memory: Memory }) {
  const title = memoryTitle(memory);
  return (
    <li className="flex min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-memory-card">
      {memory.image && (
        // eslint-disable-next-line @next/next/no-img-element -- the person's own image, served by Sonara only to them
        <img src={imageSrc(memory.image)} alt="" className="size-20 shrink-0 rounded-xl border object-cover" loading="lazy" />
      )}
      <div className="grid min-w-0 flex-1 content-start gap-1">
        <Link href={`/time-machine/memories/${memory.id}`} className="min-w-0 rounded font-semibold break-words underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          {title}
        </Link>
        <p className="text-sm text-muted-foreground">
          {[memory.date?.label, memory.refs_count ? countLabel(memory.refs_count, "reference") : null].filter(Boolean).join(" · ") || "No date"}
        </p>
        {memory.note && <p className="line-clamp-2 text-sm break-words whitespace-pre-line">{memory.note}</p>}
        <div className="flex flex-wrap items-center gap-1.5">
          {memory.tags.map((t) => (
            <span key={t} className="rounded-full border px-2 py-px text-xs text-muted-foreground">
              {t}
            </span>
          ))}
          {memory.remind_on && (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <BellRing className="size-3.5" aria-hidden /> Reminder on {formatDay(memory.remind_on)}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}

const ORDERS = [
  { value: "date", label: "By date" },
  { value: "created", label: "Newest written" },
] as const;

export function MemoriesPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const searchId = useId();
  const reminderId = useId();
  const [query, setQuery] = useState("");
  const [tag, setTag] = useState(params.get("tag") ?? "");
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [reminders, setReminders] = useState(false);
  const [order, setOrder] = useState<"date" | "created">("date");
  const [writing, setWriting] = useState(false);
  const q = useDebouncedValue(query.trim(), 300);
  const tagQ = useDebouncedValue(tag.trim().toLowerCase(), 300);
  const filters: MemoryFilters = { q: q || null, tag: tagQ || null, first: first || null, last: last || null, reminders, order };
  const wantsWrite = params.get("write") === "1";
  const prefill = usePrefillReference(params.get("ref_kind"), params.get("ref_id"), params.get("ref_key"));
  const list = useInfiniteQuery({
    queryKey: memoryKeys.list(filters),
    queryFn: ({ pageParam }) => memoriesApi.list(filters, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    retry: retryUnlessDisabled,
  });
  const saved = useRef(false);
  const closeWrite = (open: boolean) => {
    setWriting(open);
    if (!open && wantsWrite && !saved.current) {
      const next = new URLSearchParams(params.toString());
      for (const k of ["write", "ref_kind", "ref_id", "ref_key"]) next.delete(k);
      router.replace(next.toString() ? `${pathname}?${next}` : pathname, { scroll: false });
    }
  };
  const formOpen = writing || (wantsWrite && prefill !== undefined);
  const filtered = Boolean(q || tagQ || first || last || reminders);

  if (list.isError && disabledReason(list.error)) return <TimeMachineOff reason={disabledReason(list.error)!} />;
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-memories">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">Memories</h2>
          <p className="max-w-prose text-sm text-muted-foreground">What you remember about the music in your life, in your own words. Only you can see them unless you share one.</p>
        </div>
        <Button onClick={() => setWriting(true)} data-testid="timemachine-memory-write">
          <NotebookPen aria-hidden /> Write a memory
        </Button>
      </div>
      <div className="grid gap-3 rounded-2xl border bg-card p-4" role="search" aria-label="Filter memories">
        <div className="flex flex-wrap items-end gap-3">
          <div className="grid min-w-48 flex-1 gap-1.5">
            <Label htmlFor={searchId}>Search</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input id={searchId} value={query} onChange={(e) => setQuery(e.target.value)} className="pl-8" autoComplete="off" placeholder="Words in a title or note" />
            </div>
          </div>
          <FormField label="Tag" className="w-full min-[420px]:w-40">
            {(control) => <Input {...control} value={tag} onChange={(e) => setTag(e.target.value)} autoComplete="off" />}
          </FormField>
          <FormField label="From" className="w-full min-[420px]:w-44">
            {(control) => <Input {...control} type="date" value={first} onChange={(e) => setFirst(e.target.value)} />}
          </FormField>
          <FormField label="To" className="w-full min-[420px]:w-44">
            {(control) => <Input {...control} type="date" value={last} min={first || undefined} onChange={(e) => setLast(e.target.value)} />}
          </FormField>
          <FormField label="Order" className="w-full min-[420px]:w-44">
            {(control) => <SelectField {...control} value={order} onValueChange={setOrder} options={[...ORDERS]} />}
          </FormField>
        </div>
        <div className="flex items-center gap-2">
          <Switch id={reminderId} checked={reminders} onCheckedChange={setReminders} />
          <Label htmlFor={reminderId} className="text-sm font-normal">
            Only memories with a reminder
          </Label>
        </div>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your memories" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={NotebookPen}
          title={filtered ? "No memories match" : "No memories yet"}
          description={filtered ? "Try other filters." : "Write down what a song, an album or a time in your life meant to you. Add a date to see it again on that day in later years."}
        />
      ) : (
        <ul className="grid gap-2" aria-label="Your memories">
          {items.map((m) => (
            <MemoryCard key={m.id} memory={m} />
          ))}
        </ul>
      )}
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
      {formOpen && (
        <MemoryFormDialog
          open={formOpen}
          onOpenChange={closeWrite}
          initialRefs={wantsWrite && prefill ? [prefill] : []}
          onSaved={(m) => {
            saved.current = true;
            router.push(`/time-machine/memories/${m.id}`);
          }}
        />
      )}
    </div>
  );
}
