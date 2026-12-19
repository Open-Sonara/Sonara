"use client";

/** Sonara Insights (Phase 43, 58.38): who else gets a report, with the rule about what they read. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, UserPlus, X } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { retryInsights } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import { reportsApi } from "@/lib/insights/w4/api";
import type { ReportPerson, ReportRecipient } from "@/lib/insights/w4/types";
import { useOpener } from "@/lib/insights/w4/use-opener";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

export const personName = (p: Pick<ReportPerson, "display_name" | "username">) => p.display_name || p.username;

export function useRecipients(id: string) {
  return useQuery({ queryKey: [...insightsKeys.report(id), "recipients"], queryFn: () => reportsApi.recipients(id), staleTime: 30_000, retry: retryInsights });
}

export function RecipientsDialog({ report, onClose }: { report: { id: string; name: string; scope: "personal" | "administrative" }; onClose: () => void }) {
  const client = useQueryClient();
  const me = useCurrentUser();
  const searchId = useId();
  const search = useRef<HTMLInputElement>(null);
  const back = useOpener();
  const [query, setQuery] = useState("");
  const [said, setSaid] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const found = useRecipients(report.id);
  const people = useQuery({ queryKey: queryKeys.people(q), queryFn: ({ signal }) => playlistsApi.people(q, signal), enabled: q.length > 0, staleTime: 30_000 });
  const items = found.data?.items ?? [];
  const taken = new Set(items.map((r) => r.user.id));
  const results = (people.data?.items ?? []).filter((p) => p.id !== me.id && !taken.has(p.id));
  const full = found.data !== undefined && items.length >= found.data.limit;
  const keep = (change: (items: ReportRecipient[]) => ReportRecipient[]) => {
    client.setQueryData<{ items: ReportRecipient[]; limit: number }>([...insightsKeys.report(report.id), "recipients"], (d) => d && { ...d, items: change(d.items) });
    void client.invalidateQueries({ queryKey: insightsKeys.report(report.id) });
    void client.invalidateQueries({ queryKey: insightsKeys.reports, exact: true });
  };
  const add = useMutation({
    mutationFn: (person: Pick<ReportPerson, "id" | "display_name" | "username">) => reportsApi.addRecipient(report.id, person.id),
    onSuccess: (made) => {
      keep((list) => [...list.filter((r) => r.user.id !== made.user.id), made]);
      setQuery("");
      setSaid(`${personName(made.user)} gets it from now on`);
      search.current?.focus();
    },
  });
  const remove = useMutation({
    mutationFn: (r: ReportRecipient) => reportsApi.removeRecipient(report.id, r.user.id),
    onSuccess: (_, r) => {
      keep((list) => list.filter((x) => x.user.id !== r.user.id));
      setSaid(`${personName(r.user)} doesn’t get it any more`);
      search.current?.focus();
    },
  });
  // "can't see the numbers in this report": the server says it about whoever was chosen
  const about = isApiError(add.error) ? add.error.fieldErrors.user_id : undefined;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg" onCloseAutoFocus={back} data-testid="report-recipients-dialog">
        <DialogHeader className="min-w-0">
          <DialogTitle>Who else gets it</DialogTitle>
          <DialogDescription className="break-words">
            People on this server get a notification for each “<bdi>{report.name}</bdi>” made from now on, and can decline it.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-1 rounded-lg border bg-muted/40 p-3 text-sm" data-testid="report-recipients-rule">
          <p className="font-medium">They never read your own numbers</p>
          <p className="text-pretty text-muted-foreground">
            {report.scope === "administrative"
              ? "Everything is counted again for them, as their account may see it. They need the same permissions as you."
              : "Everything is counted again as others may see it: without private sessions and without the artists and playlists you hide. Parts that rest on more than what you played, such as taste, ratings and your devices, are left out. Each report says what others read of it."}
          </p>
        </div>
        <p role="status" className="sr-only">
          {said}
        </p>
        {found.isPending ? (
          <ListSkeleton rows={2} />
        ) : found.isError ? (
          <ErrorState error={found.error} title="Couldn’t load who gets it" onRetry={() => void found.refetch()} />
        ) : (
          <>
            {items.length > 0 ? (
              <ul className="grid gap-1" aria-label="Who gets it" data-testid="report-recipients">
                {items.map((r) => (
                  <li key={r.user.id} className="flex min-w-0 items-center gap-2 rounded-lg border px-3 py-2">
                    <div className="grid min-w-0 flex-1">
                      <span className="truncate text-sm font-medium" dir="auto">
                        {personName(r.user)}
                      </span>
                      <span className="text-xs text-pretty text-muted-foreground">
                        {r.status === "declined" ? "Declined it, so nothing is sent" : r.can_open ? `@${r.user.username}` : "Can’t open it: the account lacks a permission it needs"}
                      </span>
                    </div>
                    {/* Who declined stays in the list, so it isn't sent to them again */}
                    {r.status !== "declined" && (
                      <Button variant="ghost" size="icon-sm" aria-label={`Don’t send it to ${personName(r.user)} any more`} disabled={remove.isPending} onClick={() => remove.mutate(r)}>
                        <X aria-hidden />
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-sm text-muted-foreground">Nobody else gets it.</p>
            )}
            {full ? (
              <p className="text-sm">A report can go to {found.data.limit} people.</p>
            ) : (
              <div className="grid gap-2">
                <Label htmlFor={searchId}>Add somebody</Label>
                <div className="relative">
                  <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
                  <Input ref={search} id={searchId} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or username" className="pl-8" autoComplete="off" />
                </div>
                {q.length > 0 && (
                  <ul className="grid gap-0.5" aria-label="People found">
                    {people.isPending ? (
                      <li className="px-1 text-sm text-muted-foreground">Searching…</li>
                    ) : people.isError ? (
                      <li className="px-1 text-sm text-destructive">{errorMessage(people.error, "Couldn’t search for people.")}</li>
                    ) : results.length === 0 ? (
                      <li className="px-1 text-sm text-muted-foreground">Nobody else matches.</li>
                    ) : (
                      results.map((p) => (
                        <li key={p.id}>
                          <button type="button" disabled={add.isPending} className="flex min-h-8 w-full min-w-0 items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring" onClick={() => add.mutate(p)}>
                            <UserPlus className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                            <span className="truncate font-medium" dir="auto">
                              {p.display_name || p.username}
                            </span>
                            <span className="truncate text-xs text-muted-foreground">@{p.username}</span>
                          </button>
                        </li>
                      ))
                    )}
                  </ul>
                )}
              </div>
            )}
          </>
        )}
        {(add.isError || remove.isError) && (
          <p role="alert" className="text-sm text-destructive">
            {about && add.variables ? `${personName(add.variables)} ${about}` : errorMessage(add.error ?? remove.error, "Couldn’t change who gets it.")}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Done
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
