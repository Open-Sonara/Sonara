"use client";

/**
 * Sonara Migration (Phase 38), MX: the Review queue (`/migration/reviews`, §54.40): what migrations couldn't decide by
 * themselves (a recording not found, a possible duplicate, an account not mapped…), filtered by state, kind and job.
 * Each decision is kept against the item's identity in the source, so later runs and synchronizations don't ask again.
 * Several items can be decided at once with an action they all offer.
 */
import { type InfiniteData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ListChecks, Search } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "@/lib/migration/api";
import { type BulkResult, candidates, centerApi, centerKeys, commonActions, describeReview, PER_ITEM_ACTIONS, REVIEW_ACTION_LABELS, REVIEW_KIND_LABELS, type ReviewFilters, USER_ACTION_LABELS } from "@/lib/migration/center";
import { CATEGORY_LABELS, type Page, REVIEW_KINDS, type ReviewAction, type ReviewItemView, type ReviewKind, type ReviewState, USER_MAPPING_ACTIONS, type UserMappingAction } from "@/lib/migration/types";
import { formatDuration, formatRelativeTime } from "@/lib/utils/format";
import { useCanManage } from "./shared";
import { AccountPicker } from "./user-mappings";

type StateFilter = "pending" | ReviewState | "all";
const STATE_OPTIONS: { value: StateFilter; label: string }[] = [
  { value: "pending", label: "Waiting (open and for later)" },
  { value: "deferred", label: "For later" },
  { value: "resolved", label: "Decided" },
  { value: "dismissed", label: "Dismissed" },
  { value: "all", label: "All" },
];

function useInvalidate() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: migrationKeys.reviews });
    void queryClient.invalidateQueries({ queryKey: migrationKeys.overview });
  };
}

function FindRecording({ item, onDone }: { item: ReviewItemView; onDone: () => void }) {
  const described = describeReview(item);
  const [query, setQuery] = useState(String(item.payload?.searched_for ?? described.title));
  const [chosen, setChosen] = useState<string>("");
  const options = candidates(item);
  const search = useMutation({
    mutationFn: () => centerApi.resolve(item.id, "search", { query }),
    onSuccess: (next) => {
      onDone();
      if (candidates(next).length === 0) toast.message("Nothing in your library matches. Try other words, or add it to your wishlist.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const action: ReviewAction = item.actions.includes("choose") ? "choose" : "correct_mapping";
  const choose = useMutation({
    mutationFn: () => {
      const picked = options.find((c) => c.dest_id === chosen);
      return centerApi.resolve(item.id, action, picked?.dest_type === "track" ? { track_id: chosen } : { dest_type: picked?.dest_type, dest_id: chosen });
    },
    onSuccess: () => {
      toast.success("Decided. Later runs keep this choice.");
      onDone();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <div className="grid gap-3 rounded-xl bg-muted/40 p-3">
      {item.actions.includes("search") && (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (query.trim()) search.mutate();
          }}
        >
          <FormField label="Search your library" className="min-w-0 flex-1">
            {(control) => <Input {...control} type="search" value={query} onChange={(e) => setQuery(e.target.value)} />}
          </FormField>
          <Button type="submit" variant="outline" disabled={search.isPending || !query.trim()}>
            <Search aria-hidden /> Search
          </Button>
        </form>
      )}
      {options.length > 0 && (
        <div className="grid gap-2">
          <RadioGroup value={chosen} onValueChange={setChosen} aria-label={`Recordings for ${described.title}`}>
            {options.map((c) => (
              <label key={c.dest_id} className="flex min-w-0 items-start gap-2 text-sm">
                <RadioGroupItem value={c.dest_id} className="mt-0.5" />
                <span className="min-w-0">
                  <span className="font-medium">{c.title ?? "Untitled"}</span>
                  <span className="block text-muted-foreground">{[c.artists.join(", "), c.album, c.duration_ms ? formatDuration(c.duration_ms / 1000) : null].filter(Boolean).join(" · ")}</span>
                </span>
              </label>
            ))}
          </RadioGroup>
          <div>
            <Button size="sm" onClick={() => choose.mutate()} disabled={!chosen || choose.isPending}>
              Use this recording
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function CorrectAccount({ item, onDone }: { item: ReviewItemView; onDone: () => void }) {
  const [action, setAction] = useState<UserMappingAction>("existing");
  const [userId, setUserId] = useState<UUID | null>(null);
  const correct = useMutation({
    mutationFn: () => centerApi.resolve(item.id, "correct_mapping", { action, user_id: action === "existing" ? userId : null }),
    onSuccess: () => {
      toast.success("Mapped. It applies to this migration’s next run and every later one.");
      onDone();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <div className="grid gap-3 rounded-xl bg-muted/40 p-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
      <FormField label="Their data goes to">{(control) => <SelectField {...control} value={action} onValueChange={setAction} options={USER_MAPPING_ACTIONS.map((a) => ({ value: a, label: USER_ACTION_LABELS[a] }))} />}</FormField>
      {action === "existing" ? <FormField label="Sonara account">{(control) => <AccountPicker id={control.id} value={userId} onChange={setUserId} />}</FormField> : <span />}
      <Button onClick={() => correct.mutate()} disabled={correct.isPending || (action === "existing" && !userId)}>
        Save
      </Button>
    </div>
  );
}

function ReviewRow({ item, selected, onSelect, canManage }: { item: ReviewItemView; selected: boolean; onSelect: (on: boolean) => void; canManage: boolean }) {
  const invalidate = useInvalidate();
  const [open, setOpen] = useState(false);
  const { title, detail } = describeReview(item);
  const pending = item.state === "open" || item.state === "deferred";
  const resolve = useMutation({
    mutationFn: (action: ReviewAction) => centerApi.resolve(item.id, action),
    onSuccess: (_, action) => {
      toast.success(action === "defer" ? "Kept for later." : "Decided. Later runs keep this choice.");
      invalidate();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const simple = item.actions.filter((a) => !PER_ITEM_ACTIONS.includes(a) && !(a === "defer" && item.state === "deferred"));
  if (pending && item.state !== "deferred" && !simple.includes("defer")) simple.push("defer");
  const finds = item.actions.includes("search") || item.actions.includes("choose") || (item.actions.includes("correct_mapping") && item.kind !== "user_mapping_conflict" && candidates(item).length > 0);
  const corrects = item.kind === "user_mapping_conflict" && item.actions.includes("correct_mapping") && canManage;
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border bg-card p-3" data-testid="review-row" data-kind={item.kind}>
      <div className="flex min-w-0 items-start gap-3">
        {pending && <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select ${title}`} className="mt-1" />}
        <div className="grid min-w-0 flex-1 gap-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 font-medium break-words">{title}</span>
            <ToneBadge tone="neutral">{REVIEW_KIND_LABELS[item.kind]}</ToneBadge>
            {item.state === "deferred" && <ToneBadge tone="warning">For later</ToneBadge>}
            {item.state === "resolved" && <ToneBadge tone="good">Decided{item.resolution ? `: ${REVIEW_ACTION_LABELS[item.resolution as ReviewAction] ?? item.resolution}` : ""}</ToneBadge>}
            {item.state === "dismissed" && <ToneBadge tone="neutral">Dismissed</ToneBadge>}
          </div>
          {detail && <p className="text-sm text-muted-foreground">{detail}</p>}
          <p className="text-xs text-muted-foreground">
            {item.category ? `${CATEGORY_LABELS[item.category]} · ` : ""}
            {formatRelativeTime(item.created_at)}
            {item.job_id && (
              <>
                {" · "}
                <Link href={`/migration/jobs/${item.job_id}`} className="underline-offset-4 hover:underline">
                  its migration
                </Link>
              </>
            )}
          </p>
        </div>
      </div>
      {pending && (
        <div className="flex flex-wrap gap-2">
          {(finds || corrects) && (
            <Button size="sm" variant="outline" onClick={() => setOpen(!open)} aria-expanded={open}>
              {corrects ? "Map the account" : "Find the recording"}
            </Button>
          )}
          {simple.map((action) => (
            <Button key={action} size="sm" variant={action === "confirm" ? "default" : "outline"} onClick={() => resolve.mutate(action)} disabled={resolve.isPending}>
              {REVIEW_ACTION_LABELS[action]}
            </Button>
          ))}
        </div>
      )}
      {pending && open && finds && <FindRecording item={item} onDone={invalidate} />}
      {pending && open && corrects && <CorrectAccount item={item} onDone={invalidate} />}
    </li>
  );
}

export function ReviewQueue() {
  const params = useSearchParams();
  const canManage = useCanManage();
  const invalidate = useInvalidate();
  const queryClient = useQueryClient();
  const [state, setState] = useState<StateFilter>("pending");
  const [kind, setKind] = useState<ReviewKind | "any">(() => {
    const k = params.get("kind");
    return k && (REVIEW_KINDS as readonly string[]).includes(k) ? (k as ReviewKind) : "any";
  });
  const jobId = params.get("job_id") ?? undefined;
  const [everyone, setEveryone] = useState(false);
  const [selected, setSelected] = useState<Set<UUID>>(new Set());
  const [skipped, setSkipped] = useState<BulkResult["skipped"]>([]);
  const filters: ReviewFilters = { state: state === "pending" ? undefined : state, kind: kind === "any" ? undefined : kind, job_id: jobId, everyone: everyone || undefined, limit: 50 };
  const counts = useQuery({ queryKey: centerKeys.reviewCounts(everyone), queryFn: () => centerApi.reviewCounts(everyone) });
  const list = useInfiniteQuery<Page<ReviewItemView>, Error, InfiniteData<Page<ReviewItemView>>, readonly unknown[], string | undefined>({
    queryKey: centerKeys.reviews(filters),
    queryFn: ({ pageParam }) => centerApi.reviews({ ...filters, cursor: pageParam }),
    initialPageParam: undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const chosen = items.filter((i) => selected.has(i.id));
  const shared = commonActions(chosen);
  const bulk = useMutation({
    mutationFn: (action: ReviewAction) => centerApi.bulkResolve([...selected], action),
    onSuccess: (result) => {
      toast.success(`Decided ${result.resolved} item${result.resolved === 1 ? "" : "s"}${result.skipped.length ? `; ${result.skipped.length} couldn’t be` : ""}.`);
      setSkipped(result.skipped);
      setSelected(new Set());
      invalidate();
      void queryClient.invalidateQueries({ queryKey: migrationKeys.jobs });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const pendingItems = items.filter((i) => i.state === "open" || i.state === "deferred");
  const allChosen = pendingItems.length > 0 && pendingItems.every((i) => selected.has(i.id));
  const select = (id: UUID, on: boolean) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const kindOptions = [{ value: "any" as const, label: "Any kind" }, ...REVIEW_KINDS.map((k) => ({ value: k, label: `${REVIEW_KIND_LABELS[k]}${counts.data?.kinds[k] ? ` (${counts.data.kinds[k]})` : ""}` }))];

  return (
    <div className="grid gap-4" data-testid="migration-reviews">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Review queue</h2>
        <p className="text-sm text-muted-foreground">
          {counts.data ? `${counts.data.open} waiting${counts.data.deferred ? `, ${counts.data.deferred} kept for later` : ""}. ` : ""}
          Your decisions are remembered for this source: later runs and synchronizations don’t ask again.
        </p>
        {jobId && (
          <p className="text-sm">
            Showing one migration’s items.{" "}
            <Link href="/migration/reviews" className="underline-offset-4 hover:underline">
              Show all
            </Link>
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Show" className="w-full sm:w-64">
          {(control) => <SelectField {...control} value={state} onValueChange={(v) => { setState(v); setSelected(new Set()); }} options={STATE_OPTIONS} />}
        </FormField>
        <FormField label="Kind" className="w-full sm:w-72">
          {(control) => <SelectField {...control} value={kind} onValueChange={(v) => { setKind(v); setSelected(new Set()); }} options={kindOptions} />}
        </FormField>
        {canManage && (
          <label className="ml-auto flex items-center gap-2 text-sm">
            <Switch checked={everyone} onCheckedChange={(v) => { setEveryone(v); setSelected(new Set()); }} aria-label="Show everyone’s library items" />
            Everyone’s library items
          </label>
        )}
      </div>

      {pendingItems.length > 0 && (
        <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-xl border bg-background/95 p-2 backdrop-blur" role="region" aria-label="Decide the selected items">
          <label className="flex items-center gap-2 px-1 text-sm">
            <Checkbox checked={allChosen} onCheckedChange={(v) => setSelected(v === true ? new Set(pendingItems.map((i) => i.id)) : new Set())} aria-label="Select all shown items" />
            {selected.size ? `${selected.size} selected` : "Select all"}
          </label>
          {selected.size > 0 &&
            shared.map((action) => (
              <Button key={action} size="sm" variant="outline" onClick={() => bulk.mutate(action)} disabled={bulk.isPending}>
                {REVIEW_ACTION_LABELS[action]}
              </Button>
            ))}
          {selected.size > 0 && shared.length === 0 && <span className="text-sm text-muted-foreground">These items have no action in common: decide them one at a time.</span>}
        </div>
      )}

      {skipped.length > 0 && (
        <div role="status" className="grid gap-1 rounded-xl border p-3 text-sm">
          <p className="font-medium">Not decided:</p>
          <ul className="list-disc pl-5 text-muted-foreground">
            {skipped.map((s) => (
              <li key={s.id}>
                {describeReview(items.find((i) => i.id === s.id) ?? { kind: "over_limit", payload: {}, source_key: s.id }).title}: {s.reason}
              </li>
            ))}
          </ul>
        </div>
      )}

      {list.isPending ? (
        <LoadingRegion label="Loading the review queue">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={ListChecks} title={state === "pending" ? "Nothing to review" : "No items"} description={state === "pending" ? "Migrations add items here when they can’t decide something by themselves." : undefined} />
      ) : (
        <>
          <ul className="grid gap-2">
            {items.map((item) => (
              <ReviewRow key={item.id} item={item} selected={selected.has(item.id)} onSelect={(on) => select(item.id, on)} canManage={canManage} />
            ))}
          </ul>
          {list.hasNextPage && (
            <div>
              <Button variant="outline" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                Show more
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
