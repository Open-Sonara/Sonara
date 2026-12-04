"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, ShieldCheck, UserMinus, UserPlus, Users } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { playlistsApi, rolesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission, ROLE_LABELS, roleLabel } from "@/lib/auth/permissions";
import { collectionKeys } from "@/lib/collections/api";
import { experienceApi, experienceKeys, SHARE_ACCESS, shareKey, type CollectionShare, type ShareAccess } from "@/lib/collections/experience";
import type { Collection } from "@/lib/collections/types";
import { personName } from "@/lib/playlists/sharing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const ACCESS_SELECT = SHARE_ACCESS.map((a) => ({ value: a.value, label: a.label }));

function useRoles() {
  const user = useCurrentUser();
  const canList = hasPermission(user, "users.manage");
  const roles = useQuery({ queryKey: ["roles"], queryFn: rolesApi.list, enabled: canList, staleTime: 5 * 60_000, retry: false });
  if (roles.data) return roles.data.items.map((r) => ({ value: String(r.code), label: r.name || roleLabel(String(r.code)) }));
  return Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }));
}

function AddPerson({ taken, ownerId, onAdd }: { taken: Set<string>; ownerId: string | null; onAdd: (share: CollectionShare) => void }) {
  const searchId = useId();
  const [query, setQuery] = useState("");
  const [access, setAccess] = useState<ShareAccess>("view");
  const q = useDebouncedValue(query.trim(), 250);
  const people = useQuery({ queryKey: queryKeys.people(q), queryFn: ({ signal }) => playlistsApi.people(q, signal), enabled: q.length > 0, staleTime: 30_000 });
  const results = (people.data?.items ?? []).filter((p) => p.id !== ownerId && !taken.has(`user:${p.id}`));
  return (
    <div className="grid gap-2">
      <Label htmlFor={searchId}>Add people</Label>
      <div className="flex flex-wrap gap-2">
        <div className="relative min-w-40 flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input id={searchId} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or username" className="pl-8" autoComplete="off" />
        </div>
        <SelectField aria-label="Access for the person you add" className="w-32" value={access} onValueChange={setAccess} options={ACCESS_SELECT} />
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
                <button
                  type="button"
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => {
                    onAdd({ user_id: p.id, role: null, access, name: personName(p) });
                    setQuery("");
                  }}
                >
                  <UserPlus className="size-4 text-muted-foreground" aria-hidden />
                  <span className="truncate font-medium">{personName(p)}</span>
                  <span className="truncate text-xs text-muted-foreground">@{p.username}</span>
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

function AddRole({ taken, onAdd }: { taken: Set<string>; onAdd: (share: CollectionShare) => void }) {
  const roles = useRoles().filter((r) => !taken.has(`role:${r.value}`));
  const [role, setRole] = useState("");
  const [access, setAccess] = useState<ShareAccess>("view");
  const chosen = roles.find((r) => r.value === role) ?? null;
  if (roles.length === 0) return null;
  return (
    <div className="grid gap-2">
      <p className="text-sm font-medium">Add everyone with a role</p>
      <div className="flex flex-wrap gap-2">
        <SelectField aria-label="Role" className="min-w-40 flex-1" value={chosen ? role : ""} onValueChange={setRole} options={roles} placeholder="Choose a role" />
        <SelectField aria-label="Access for the role you add" className="w-32" value={access} onValueChange={setAccess} options={ACCESS_SELECT} />
        <Button
          type="button"
          variant="outline"
          disabled={!chosen}
          onClick={() => {
            if (!chosen) return;
            onAdd({ user_id: null, role: chosen.value, access, name: chosen.label });
            setRole("");
          }}
        >
          <Users aria-hidden /> Add
        </Button>
      </div>
    </div>
  );
}

/** Share a collection's definition with people or roles: view (read-only) or edit (collaborative). Never its music. */
export function CollectionShareDialog({ collection, open, onOpenChange }: { collection: Collection; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const current = useQuery({ queryKey: experienceKeys.shares(collection.id), queryFn: () => experienceApi.shares(collection.id), enabled: open });
  const [draft, setDraft] = useState<CollectionShare[] | null>(null);
  const shares = draft ?? current.data?.items ?? [];
  const taken = new Set(shares.map(shareKey));
  const save = useMutation({
    mutationFn: () => experienceApi.setShares(collection.id, shares),
    onSuccess: (saved) => {
      queryClient.setQueryData(experienceKeys.shares(collection.id), saved);
      void queryClient.invalidateQueries({ queryKey: collectionKeys.detail(collection.id) });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.lists });
      toast.success(saved.items.length ? `“${collection.name}” is shared` : `“${collection.name}” is private again`);
      setDraft(null);
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save who it’s shared with.")),
  });
  const close = (next: boolean) => {
    if (save.isPending) return;
    if (!next) setDraft(null);
    onOpenChange(next);
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="collection-share-dialog">
        <DialogHeader>
          <DialogTitle>Share “{collection.name}”</DialogTitle>
          <DialogDescription>Let people see the collection, or change it with you.</DialogDescription>
        </DialogHeader>
        <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span>
            Sharing passes the collection’s definition and what the library has of it. No music is copied, and your listening history, priorities and decisions stay
            yours. Monitoring, acquisition and sharing stay with you and people who manage collections.
          </span>
        </p>
        {current.isPending ? (
          <Skeleton className="h-32" />
        ) : current.isError ? (
          <ErrorState error={current.error} title="Couldn’t load who it’s shared with" onRetry={() => void current.refetch()} />
        ) : (
          <div className="grid gap-4">
            <AddPerson taken={taken} ownerId={collection.owner_id} onAdd={(s) => setDraft([...shares, s])} />
            <AddRole taken={taken} onAdd={(s) => setDraft([...shares, s])} />
            <section className="grid gap-2" aria-label="Shared with">
              <p className="text-sm font-medium">Shared with</p>
              {shares.length === 0 ? (
                <p className="text-sm text-muted-foreground">Nobody yet: only you can see it.</p>
              ) : (
                <ul className="grid gap-1.5">
                  {shares.map((s, index) => {
                    const name = s.name || (s.role ? roleLabel(s.role) : "A person");
                    return (
                      <li key={shareKey(s)} className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-background/40 p-2 pl-3" data-testid="collection-share">
                        {s.role ? <Users className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <UserPlus className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
                        <span className="grid min-w-0 flex-1">
                          <span className="truncate text-sm font-medium">{name}</span>
                          {s.role && <span className="text-xs text-muted-foreground">Everyone with this role</span>}
                          {s.can_use === false && <span className="text-xs text-muted-foreground">Can’t open it yet: their role doesn’t include Collections.</span>}
                        </span>
                        <SelectField
                          aria-label={`What ${name} can do`}
                          className="w-32"
                          value={s.access}
                          options={ACCESS_SELECT}
                          onValueChange={(access) => setDraft(shares.map((x, i) => (i === index ? { ...x, access } : x)))}
                        />
                        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Stop sharing with ${name}`} onClick={() => setDraft(shares.filter((_, i) => i !== index))}>
                          <UserMinus aria-hidden />
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              )}
              <ul className="grid gap-0.5 text-xs text-muted-foreground">
                {SHARE_ACCESS.map((a) => (
                  <li key={a.value}>
                    <span className="font-medium text-foreground">{a.label}:</span> {a.description}
                  </li>
                ))}
              </ul>
            </section>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => close(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={draft === null || save.isPending || current.isPending} data-testid="collection-share-save">
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
