"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Missing recordings (`/time-machine/missing`): recordings you played that can't be
 * played now, most played first, with why (deleted, file missing, storage unavailable, another version is here, never
 * matched, not in your library) and only the actions the server lists for you, each through its existing route or
 * page: search the library, see where its files are, match it in Migration, restore it from the recycle bin, play an
 * approved version instead, add it to your wishlist (then find a source or request it there), add it to a collection.
 * Nothing is acquired here. Ignoring one leaves it out of this list only (undo removes the exclusion).
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, CircleSlash } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { FormField } from "@/components/ui/form-field";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { retryUnlessDisabled, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { nextOffset, renumber, timesText } from "@/lib/timemachine/lists";
import {
  actionHref,
  MISSING_ACTION_LABELS,
  missingApi,
  missingKeys,
  offeredActions,
  reasonOptions,
  RELATION_LABELS,
  requirementItem,
  type MissingAction,
  type MissingActionName,
  type MissingItem,
  type MissingPage as Page,
  type MissingReason,
} from "@/lib/timemachine/missing";
import { itemTitle } from "@/lib/timemachine/forgotten";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ItemList } from "../shared/item-list";
import { PeriodPicker } from "../shared/period-picker";
import { LoadError, MoreButton, SectionHeading, StoredNote } from "../w2/common";

const PAGE = 50;

function missingLine(item: MissingItem): string {
  const m = item.missing;
  const parts = [`Played ${timesText(m.plays)}`];
  if (m.listened_ms > 0) parts.push(formatListening(m.listened_ms));
  if (m.first_played_on && m.last_played_on && m.first_played_on !== m.last_played_on) parts.push(`from ${formatDay(m.first_played_on)} to ${formatDay(m.last_played_on)}`);
  else if (m.last_played_on) parts.push(`on ${formatDay(m.last_played_on)}`);
  return parts.join(" · ");
}

function AlternativeDialog({ item, onClose }: { item: MissingItem; onClose: () => void }) {
  const queryClient = useQueryClient();
  const candidates = useQuery({ queryKey: missingKeys.candidates(item.key), queryFn: () => missingApi.candidates(item.key) });
  const offered = useMemo(() => {
    const allowed = new Set(offeredActions(item).find((a) => a.action === "approve_alternative")?.alternatives ?? item.missing.alternatives);
    return (candidates.data?.items ?? []).filter((c) => allowed.size === 0 || allowed.has(c.track.id));
  }, [candidates.data, item]);
  const [chosen, setChosen] = useState<string>("");
  const approve = useMutation({
    mutationFn: (trackId: string) => missingApi.approve(item.key, trackId),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      toast.success(result.in_effect ? "That version plays instead from now on" : "Version approved", {
        description: result.in_effect ? undefined : "It plays instead once your Time Machine settings let approved versions stand in for recordings that can’t play.",
      });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t approve it.")),
  });
  const value = chosen || offered[0]?.track.id || "";
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Play another version instead</DialogTitle>
          <DialogDescription>Choose a version in your library to play wherever Time Machine lists “{itemTitle(item)}”. The recording itself stays in your history as it was.</DialogDescription>
        </DialogHeader>
        {candidates.isPending ? (
          <ListSkeleton rows={2} />
        ) : candidates.isError ? (
          <LoadError error={candidates.error} title="Couldn’t load its versions" />
        ) : offered.length === 0 ? (
          <p className="text-sm text-muted-foreground">No version of it can be played now.</p>
        ) : (
          <RadioGroup value={value} onValueChange={setChosen} aria-label="Versions" className="grid gap-2">
            {offered.map((c) => (
              <div key={c.track.id} className="flex items-start gap-2">
                <RadioGroupItem id={`alt-${c.track.id}`} value={c.track.id} className="mt-0.5" />
                <Label htmlFor={`alt-${c.track.id}`} className="grid gap-0.5 font-normal">
                  <span className="font-medium">{c.track.title}</span>
                  <span className="text-xs text-muted-foreground">
                    {c.track.artists.map((a) => a.name).join(", ")} · {RELATION_LABELS[c.relation] ?? c.relation}
                  </span>
                </Label>
              </div>
            ))}
          </RadioGroup>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => approve.mutate(value)} disabled={!value || approve.isPending}>
            {approve.isPending ? "Approving…" : "Play this version instead"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CollectionDialog({ item, onClose }: { item: MissingItem; onClose: () => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const params = { scope: "all" as const, state: "current" as const, sort: "name" as const, limit: 100 };
  const collections = useQuery({ queryKey: collectionKeys.list(params), queryFn: () => collectionsApi.list(params) });
  const editable = (collections.data?.items ?? []).filter((c) => c.access !== "view" && c.kind !== "dynamic" && c.state !== "archived");
  const [chosen, setChosen] = useState("");
  const value = chosen || editable[0]?.id || "";
  const requirement = requirementItem(item);
  const add = useMutation({
    mutationFn: () => missingApi.addRequirement(value, requirement!),
    onSuccess: (result) => {
      const name = editable.find((c) => c.id === value)?.name ?? "the collection";
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      toast.success(result.added > 0 ? `Added to ${name}` : `Already in ${name}`, { action: { label: "Open", onClick: () => router.push(`/collections/${value}`) } });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it to the collection.")),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Add to a collection</DialogTitle>
          <DialogDescription>“{itemTitle(item)}” becomes a requirement of the collection; the collection’s own settings decide what happens next.</DialogDescription>
        </DialogHeader>
        {collections.isPending ? (
          <ListSkeleton rows={1} />
        ) : collections.isError ? (
          <LoadError error={collections.error} title="Couldn’t load your collections" />
        ) : editable.length === 0 ? (
          <p className="text-sm text-muted-foreground">You have no collection you can add to.</p>
        ) : (
          <FormField label="Collection">{(control) => <SelectField {...control} value={value} onValueChange={setChosen} options={editable.map((c) => ({ value: c.id, label: c.name }))} />}</FormField>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => add.mutate()} disabled={!value || !requirement || add.isPending}>
            {add.isPending ? "Adding…" : "Add to collection"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Actions({ item, onIgnore, onDialog }: { item: MissingItem; onIgnore: (item: MissingItem) => void; onDialog: (item: MissingItem, action: "approve_alternative" | "collection_requirement") => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const wishlist = useMutation({
    mutationFn: () => missingApi.wishlist(item.key),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: missingKeys.all });
      toast.success(`Added “${itemTitle(item)}” to your wishlist`, { action: { label: "Open", onClick: () => router.push("/wishlist") } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it to your wishlist.")),
  });
  const findSource = useMutation({
    mutationFn: (id: string) => discoveryApi.findSource(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: missingKeys.all });
      toast.success("Looking for an authorized source", { description: "Your wishlist shows what was found.", action: { label: "Open", onClick: () => router.push("/wishlist") } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t look for a source.")),
  });
  const actions = offeredActions(item).filter((a) => a.action !== "ignore");
  const canIgnore = item.actions.some((a) => a.action === "ignore");
  if (actions.length === 0 && !canIgnore) return null;
  const run = (a: MissingAction) => {
    const name = a.action as MissingActionName;
    if (name === "wishlist") wishlist.mutate();
    else if (name === "find_source" && a.wishlist_id) findSource.mutate(a.wishlist_id);
    else if (name === "approve_alternative" || name === "collection_requirement") onDialog(item, name);
  };
  const title = itemTitle(item);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" className="h-8 gap-1" aria-label={`Options for ${title}`} onDoubleClick={(e) => e.stopPropagation()} data-testid="timemachine-missing-menu">
          Options <ChevronDown className="size-3.5" aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {actions.map((a) => {
          const label = MISSING_ACTION_LABELS[a.action as MissingActionName];
          const href = actionHref(a, item);
          if (href) {
            return (
              <DropdownMenuItem key={a.action} asChild>
                <Link href={href} data-testid={`timemachine-missing-${a.action}`}>
                  {label}
                </Link>
              </DropdownMenuItem>
            );
          }
          return (
            <DropdownMenuItem key={a.action} onSelect={() => run(a)} disabled={(a.action === "wishlist" && wishlist.isPending) || (a.action === "find_source" && findSource.isPending)} data-testid={`timemachine-missing-${a.action}`}>
              {label}
            </DropdownMenuItem>
          );
        })}
        {canIgnore && (
          <>
            {actions.length > 0 && <DropdownMenuSeparator />}
            <DropdownMenuItem onSelect={() => onIgnore(item)} data-testid="timemachine-missing-ignore">
              Ignore (leave out of this list)
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function MissingRecordings() {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState<MissingReason | "all">("all");
  const [byPeriod, setByPeriod] = useState(false);
  const [period, setPeriod] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ item: MissingItem; action: "approve_alternative" | "collection_requirement" } | null>(null);
  const spec = useDebouncedValue(byPeriod ? period : null, 400);
  const waiting = byPeriod && !spec;
  const query = { period: spec, reason: reason === "all" ? null : reason, limit: PAGE };
  const list = useInfiniteQuery({
    queryKey: missingKeys.list(query),
    queryFn: ({ pageParam }) => missingApi.list({ ...query, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: Page) => nextOffset(last),
    retry: retryUnlessDisabled,
    enabled: !waiting,
  });
  const pages = list.data?.pages;
  const items = useMemo(() => (pages ? renumber(pages.map((p) => p.items)) : []), [pages]) as MissingItem[];
  const first = pages?.[0];
  const refresh = () => void queryClient.invalidateQueries({ queryKey: missingKeys.all });
  const unignore = useMutation({
    mutationFn: (id: string) => missingApi.removeExclusion(id),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t undo it.")),
  });
  const ignore = useMutation({
    mutationFn: (item: MissingItem) => missingApi.ignore(item.key),
    onSuccess: (result, item) => {
      refresh();
      toast.success(`“${itemTitle(item)}” won’t be listed here`, { description: "Its plays still count everywhere else.", action: { label: "Undo", onClick: () => unignore.mutate(result.exclusion_id) } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t ignore it.")),
  });
  const options = reasonOptions(first?.reasons);
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-missing">
      <SectionHeading title="Missing recordings" description="Recordings you played that can’t be played now, most played first, with why. Nothing is downloaded or bought from here: each action opens the part of Sonara that does it." />
      <div className="grid min-w-0 gap-3">
        <FormField label="Why it can’t play" className="w-full sm:w-72">
          {(control) => (
            <SelectField
              {...control}
              value={reason}
              onValueChange={(v) => setReason(v as MissingReason | "all")}
              options={[{ value: "all", label: "Any reason" }, ...options.map((o) => ({ value: o.value, label: first && !byPeriod && reason === "all" ? `${o.label} (${o.count.toLocaleString("en-US")})` : o.label }))]}
            />
          )}
        </FormField>
        <div className="flex items-center gap-2">
          <Checkbox id="tm-missing-period" checked={byPeriod} onCheckedChange={(v) => setByPeriod(v === true)} data-testid="timemachine-missing-by-period" />
          <Label htmlFor="tm-missing-period">Only what I played in a period</Label>
        </div>
        {byPeriod && <PeriodPicker value={period} onChange={setPeriod} label="Period" />}
      </div>
      {waiting ? null : list.isPending ? (
        <LoadingRegion label="Loading missing recordings">
          <ListSkeleton rows={5} />
        </LoadingRegion>
      ) : list.isError ? (
        <LoadError error={list.error} title="Couldn’t load missing recordings" onRetry={() => void list.refetch()} />
      ) : first ? (
        <div className="grid min-w-0 gap-3">
          {!byPeriod && <StoredNote computedAt={first.computed_at} pending={first.pending} jobId={first.job_id} onSettled={refresh} />}
          {first.total > 0 && <p className="text-sm">{countLabel(first.total, "recording")} you played can’t be played now.</p>}
          <ItemList
            items={items}
            label="Missing recordings"
            contextId={null}
            numbering="index"
            selectable={false}
            evidence={(item) => missingLine(item as MissingItem)}
            referenceActions={(item) => <Actions item={item as MissingItem} onIgnore={(i) => ignore.mutate(i)} onDialog={(i, action) => setDialog({ item: i, action })} />}
            hidden={first.hidden}
            empty={<EmptyState icon={CircleSlash} title="Nothing missing" description={reason === "all" ? "Everything you played that Sonara knows of can be played now." : "No missing recordings for this reason."} />}
          />
          <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </div>
      ) : null}
      {dialog?.action === "approve_alternative" && <AlternativeDialog item={dialog.item} onClose={() => setDialog(null)} />}
      {dialog?.action === "collection_requirement" && <CollectionDialog item={dialog.item} onClose={() => setDialog(null)} />}
    </div>
  );
}
