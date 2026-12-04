"use client";

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, ChevronDown, Download, EyeOff, RotateCcw, Search, X } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { canManageCollection } from "@/lib/collections/labels";
import {
  actionLabel,
  deferredText,
  FACTOR_LABELS,
  lengthText,
  type MissingAction,
  type MissingRecording,
  type MissingSort,
  missingApi,
  missingKeys,
  MODE_LABELS,
  MODE_SOURCE_LABELS,
  rowActions,
  STATUS_FILTERS,
  STATUS_LABELS,
} from "@/lib/collections/missing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { CompletionPreviewDialog } from "./completion-preview-dialog";

const PAGE = 50;
const ICONS: Partial<Record<MissingAction, typeof Check>> = {
  acquire: Download,
  search: Search,
  approve: Check,
  reject: X,
  ignore: EyeOff,
  restore: RotateCcw,
  wishlist: BookmarkPlus,
};
const SORTS: { value: MissingSort; label: string }[] = [
  { value: "priority", label: "Priority" },
  { value: "discovered", label: "Newest" },
  { value: "title", label: "Title" },
];

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid min-w-0 gap-0.5">
      <dt className="text-[0.7rem] font-medium tracking-wide text-muted-foreground uppercase">{label}</dt>
      <dd className="min-w-0 text-sm break-words">{children}</dd>
    </div>
  );
}

function confidenceText(value: number | null): string {
  return value === null ? "No source yet" : `${Math.round(value * 100)} %`;
}

/** The details of one recording: sources, why it has its priority, which mode applies, the override. */
function Details({ id, onChanged }: { id: UUID; onChanged: () => void }) {
  const detail = useQuery({ queryKey: missingKeys.detail(id), queryFn: () => missingApi.get(id) });
  const [override, setOverride] = useState<string>("");
  const save = useMutation({
    mutationFn: (value: number | null) => missingApi.setPriority(id, value),
    onSuccess: () => {
      toast.success("Priority saved");
      onChanged();
      void detail.refetch();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the priority.")),
  });
  if (detail.isPending) return <ListSkeleton rows={1} />;
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the details" onRetry={() => void detail.refetch()} />;
  const d = detail.data;
  const value = override === "" ? null : Number(override);
  const valid = value === null || (Number.isInteger(value) && value >= -100 && value <= 100);
  return (
    <div className="grid min-w-0 gap-3 border-t pt-3" data-testid="missing-details">
      {d.source_candidates.length > 0 ? (
        <div className="grid gap-1">
          <h4 className="text-sm font-medium">Sources found</h4>
          <ul className="grid gap-1 text-sm" aria-label="Sources found">
            {d.source_candidates.map((c) => (
              <li key={c.url} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <a href={c.url} target="_blank" rel="noopener noreferrer" className="min-w-0 truncate underline underline-offset-4">
                  {c.title ?? c.url}
                  <span className="sr-only"> (opens in a new tab)</span>
                </a>
                <span className="text-xs text-muted-foreground">
                  {[c.provider_name, c.channel, `${c.score} % close`].filter(Boolean).join(" · ")}
                </span>
                {c.rejected ? <ToneBadge tone="neutral">Rejected</ToneBadge> : c.fits === false ? <ToneBadge tone="neutral">Another version</ToneBadge> : c.authorized ? <ToneBadge tone="good">Authorized</ToneBadge> : <ToneBadge tone="neutral">Not authorized</ToneBadge>}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">No sources found yet. Searching looks only at authorized acquisition sources; finding a recording in a catalog isn’t permission to download it.</p>
      )}
      <dl className="grid min-w-0 gap-3 sm:grid-cols-2">
        <Field label="Why this priority">
          {d.priority_factors.length > 0 ? (
            <ul className="grid gap-0.5">
              {d.priority_factors.map((f) => (
                <li key={f.factor}>
                  {FACTOR_LABELS[f.factor] ?? f.factor}: {f.points > 0 ? `+${f.points}` : f.points}
                </li>
              ))}
            </ul>
          ) : (
            "Nothing raises or lowers it yet."
          )}
        </Field>
        <Field label="Acquisition mode">
          {d.policies.length > 0 ? (
            <ul className="grid gap-0.5">
              {d.policies.map((p) => (
                <li key={p.collection_id}>
                  {p.name}: {MODE_LABELS[p.mode] ?? p.mode} <span className="text-muted-foreground">(from {MODE_SOURCE_LABELS[p.source] ?? p.source})</span>
                </li>
              ))}
            </ul>
          ) : (
            "On your wishlist only."
          )}
        </Field>
        {d.missing_originals.length > 0 && (
          <Field label="Missing original of">
            {d.missing_originals.map((o) => (
              <Link key={o.track_id} href={`/tracks/${o.track_id}`} className="block underline underline-offset-4">
                {o.title}
              </Link>
            ))}
            <Link href="/library/missing-originals" className="block underline underline-offset-4">
              Missing originals
            </Link>
          </Field>
        )}
        {d.decision && (
          <Field label="Decision">
            {d.decision}
            {d.decided_by ? ` by ${d.decided_by}` : ""}
          </Field>
        )}
      </dl>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) save.mutate(value);
        }}
      >
        <FormField label="Priority override (−100 to 100, empty for automatic)" className="w-full sm:w-80" error={valid ? undefined : "A whole number from −100 to 100"}>
          {(control) => <Input {...control} inputMode="numeric" value={override} placeholder={d.priority_override === null ? `Automatic (${d.priority_score})` : String(d.priority_override)} onChange={(e) => setOverride(e.target.value.trim())} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!valid || save.isPending}>
          Save priority
        </Button>
      </form>
    </div>
  );
}

function Row({ row, selected, onSelect, onAct, busy, canRequest, canApprove, open, onToggle, onChanged }: {
  row: MissingRecording;
  selected: boolean;
  onSelect: (on: boolean) => void;
  onAct: (action: MissingAction) => void;
  busy: boolean;
  canRequest: boolean;
  canApprove: boolean;
  open: boolean;
  onToggle: () => void;
  onChanged: () => void;
}) {
  const status = STATUS_LABELS[row.status];
  const waiting = deferredText(row.deferred_reason, row.next_retry_at);
  const sub = [row.artist_name, row.release_title, lengthText(row.length_ms), row.required_version ? `${row.required_version.replace(/_/g, " ")} version` : null].filter(Boolean).join(" · ");
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border bg-card p-3" data-testid="missing-recording" data-status={row.status} data-id={row.id}>
      <div className="flex min-w-0 items-start gap-3">
        <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select ${row.title}`} className="mt-1 size-5" />
        <div className="grid min-w-0 flex-1 gap-1">
          <p className="min-w-0 font-medium break-words">{row.title}</p>
          {sub && <p className="text-sm text-muted-foreground break-words">{sub}</p>}
          <div className="flex flex-wrap items-center gap-1.5">
            <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
            <span className="text-xs text-muted-foreground tabular-nums">Priority {row.priority}</span>
          </div>
        </div>
      </div>
      <dl className="grid min-w-0 gap-3 sm:grid-cols-3">
        <Field label="Wanted by">
          {row.collections.length > 0
            ? row.collections.map((c, i) => (
                <span key={c.id}>
                  {i > 0 && ", "}
                  <Link href={`/collections/${c.id}`} className="underline underline-offset-4">
                    {c.name}
                  </Link>
                </span>
              ))
            : "Your wishlist"}
          {row.collections_count > row.collections.length && <span className="text-muted-foreground"> and {row.collections_count - row.collections.length} more</span>}
        </Field>
        <Field label="Best source">{confidenceText(row.candidate_confidence)}{row.candidates > 0 ? ` (${row.authorized_candidates} of ${row.candidates} authorized)` : ""}</Field>
        <Field label="Last searched">{row.last_searched_at ? new Date(row.last_searched_at).toLocaleDateString("en-US", { dateStyle: "medium" }) : "Never"}</Field>
      </dl>
      {(row.failure?.message || waiting || row.download_job?.message) && (
        <p className="text-sm text-muted-foreground" data-testid="missing-note">
          {waiting ?? row.failure?.message ?? row.download_job?.message}
        </p>
      )}
      <div className="flex flex-wrap gap-1.5">
        {rowActions(row, { acquire: canRequest, approveDownloads: canApprove }).map((action) => {
          const Icon = ICONS[action] ?? Check;
          return (
            <Button key={action} size="sm" variant={action === "acquire" || action === "approve" ? "outline" : "ghost"} disabled={busy} onClick={() => onAct(action)}>
              <Icon aria-hidden /> {actionLabel(action, canRequest)}
            </Button>
          );
        })}
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={onToggle}>
          <ChevronDown aria-hidden className={open ? "rotate-180 motion-safe:transition-transform" : "motion-safe:transition-transform"} /> {open ? "Hide details" : "Details"}
        </Button>
      </div>
      {open && <Details id={row.id} onChanged={onChanged} />}
    </li>
  );
}

function resultText(action: MissingAction, items: { ok: boolean; message: string | null }[]): string {
  const ok = items.filter((i) => i.ok).length;
  const failed = items.length - ok;
  const done = `${actionLabel(action, true)}: ${ok} of ${items.length}`;
  return failed > 0 ? `${done}. ${items.find((i) => !i.ok)?.message ?? ""}` : done;
}

/**
 * `/collections/missing` (the missing recordings manager) and `/collections/ignored` (``ignored``): every missing
 * recording of the collections you can see, shared by every collection that wants it, with what was found and what
 * to do about it. `?collection=<id>` shows one collection's (with its completion preview); `?focus=<id>` opens one.
 */
export function MissingRecordings({ ignored = false }: { ignored?: boolean }) {
  const queryClient = useQueryClient();
  const params = useSearchParams();
  const user = useCurrentUser();
  const collectionId = params.get("collection") ?? undefined;
  const focus = params.get("focus");
  const canRequest = hasPermission(user, "acquisition.request");
  const canApprove = hasPermission(user, "acquisition.approve");
  const [status, setStatus] = useState(ignored ? "ignored,excluded" : "open");
  const [sort, setSort] = useState<MissingSort>("priority");
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<UUID[]>([]);
  const [opened, setOpened] = useState<UUID | null>(focus);
  const [previewing, setPreviewing] = useState(false);
  const term = useDebouncedValue(q.trim(), 300);
  const query = { status, sort, q: term || undefined, collection_id: collectionId, limit: PAGE };
  const list = useInfiniteQuery({
    queryKey: missingKeys.list(query),
    queryFn: ({ pageParam }) => missingApi.list({ ...query, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
  });
  const counts = useQuery({ queryKey: missingKeys.counts(collectionId), queryFn: () => missingApi.counts(collectionId) });
  const collection = useQuery({ queryKey: collectionKeys.detail(collectionId ?? ""), queryFn: () => collectionsApi.get(collectionId!), enabled: Boolean(collectionId) });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: missingKeys.all });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
  };
  const act = useMutation({
    mutationFn: async ({ ids, action }: { ids: UUID[]; action: MissingAction }) => {
      if (ids.length === 1) {
        const one = await missingApi.act(ids[0], action);
        return { items: [{ id: one.id, ok: true, status: one.status, message: one.message }] };
      }
      return missingApi.bulk(ids, action);
    },
    onSuccess: (out, v) => {
      const failed = out.items.some((i) => !i.ok);
      const message = out.items.length === 1 ? (out.items[0].message ?? resultText(v.action, out.items)) : resultText(v.action, out.items);
      toast[failed ? "warning" : "success"](message);
      setSelected([]);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const pageIds = items.map((i) => i.id);
  const allPicked = pageIds.length > 0 && pageIds.every((id) => selected.includes(id));
  const bulk: MissingAction[] = ignored ? ["restore"] : canRequest ? ["acquire", "search", "ignore"] : ["wishlist", "search", "ignore"];
  const c = counts.data;
  const filters = ignored ? [{ value: "ignored,excluded", label: "Ignored and excluded" }] : STATUS_FILTERS;
  const canPreview = !ignored && collection.data && canManageCollection(collection.data.access) && collection.data.state !== "archived";
  return (
    <section className="grid min-w-0 gap-4" data-testid={ignored ? "ignored-items" : "missing-recordings"} aria-labelledby="missing-heading">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <h2 id="missing-heading" className="text-lg font-semibold">
            {ignored ? "Ignored items" : collection.data ? `Missing from “${collection.data.name}”` : "Missing recordings"}
          </h2>
          <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
            {ignored
              ? "Recordings someone stopped looking for, and ones every collection that wanted them excluded. Restore them to look again."
              : "Recordings your collections want that the library doesn’t have. One recording is requested once, however many collections want it, and it counts only when the track that arrives is verifiably that recording."}
          </p>
          {collectionId && (
            <p className="text-sm">
              <Link href="/collections/missing" className="underline underline-offset-4">
                Every collection
              </Link>
            </p>
          )}
        </div>
        {canPreview && (
          <Button onClick={() => setPreviewing(true)} data-testid="missing-preview-completion">
            <Download aria-hidden /> Preview completion
          </Button>
        )}
      </div>
      {c && !ignored && (
        <p className="text-sm text-muted-foreground" aria-live="polite" data-testid="missing-counts">
          {c.open.toLocaleString("en-US")} still missing · {(c.review + c.awaiting_approval).toLocaleString("en-US")} waiting for a decision · {(c.queued + c.acquiring + c.processing + c.verifying).toLocaleString("en-US")} on their way
          {c.deferred > 0 ? ` · ${c.deferred.toLocaleString("en-US")} waiting for a limit` : ""}
        </p>
      )}
      <div className="flex min-w-0 flex-wrap items-end gap-3">
        {!ignored && (
          <FormField label="Show" className="w-full sm:w-60">
            {(control) => (
              <SelectField
                {...control}
                value={status}
                onValueChange={(v) => {
                  setStatus(v);
                  setSelected([]);
                }}
                options={filters}
              />
            )}
          </FormField>
        )}
        <FormField label="Sort by" className="w-full sm:w-40">
          {(control) => <SelectField {...control} value={sort} onValueChange={(v) => setSort(v)} options={SORTS} />}
        </FormField>
        <FormField label="Search" className="w-full sm:w-64">
          {(control) => <Input {...control} type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Title, artist or release" maxLength={200} />}
        </FormField>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the missing recordings" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Search}
          title={term ? `Nothing matches “${term}”` : ignored ? "Nothing is ignored" : status === "open" ? "Nothing is missing" : "Nothing here"}
          description={ignored ? undefined : status === "open" ? "When a collection wants a recording the library doesn’t have, it’s listed here." : undefined}
        />
      ) : (
        <>
          <div className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-muted/30 p-2" role="toolbar" aria-label="Selected recordings" data-testid="missing-bulk">
            <div className="flex items-center gap-2 px-1">
              <Checkbox id="missing-all" className="size-5" checked={allPicked} onCheckedChange={(v) => setSelected(v === true ? pageIds.slice(0, 100) : [])} />
              <label htmlFor="missing-all" className="text-sm">
                {selected.length > 0 ? `${selected.length} selected` : "Select all shown"}
              </label>
            </div>
            {bulk.map((action) => {
              const Icon = ICONS[action] ?? Check;
              return (
                <Button key={action} size="sm" variant="outline" disabled={selected.length === 0 || act.isPending || (action === "search" && selected.length > 20)} onClick={() => act.mutate({ ids: selected, action })}>
                  <Icon aria-hidden /> {actionLabel(action, canRequest)}
                </Button>
              );
            })}
          </div>
          <ul className="grid gap-3" data-testid="missing-list" aria-label={ignored ? "Ignored recordings" : "Missing recordings"}>
            {items.map((row) => (
              <Row
                key={row.id}
                row={row}
                busy={act.isPending}
                canRequest={canRequest}
                canApprove={canApprove}
                selected={selected.includes(row.id)}
                onSelect={(on) => setSelected((s) => (on ? [...s, row.id] : s.filter((x) => x !== row.id)))}
                onAct={(action) => act.mutate({ ids: [row.id], action })}
                open={opened === row.id}
                onToggle={() => setOpened((o) => (o === row.id ? null : row.id))}
                onChanged={refresh}
              />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      {canPreview && collection.data && <CompletionPreviewDialog open={previewing} onOpenChange={setPreviewing} collection={collection.data} />}
    </section>
  );
}
