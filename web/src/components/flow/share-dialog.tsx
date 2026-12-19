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
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission, ROLE_LABELS, roleLabel } from "@/lib/auth/permissions";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { ACCESS_OPTIONS } from "@/lib/flow/run-states";
import type { FlowAccess, FlowShare } from "@/lib/flow/types";
import { personName } from "@/lib/playlists/sharing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const ACCESS_SELECT = ACCESS_OPTIONS.map((a) => ({ value: a.value, label: a.label }));

/** The same share appears once: one entry per person and per role. */
function shareKey(share: Pick<FlowShare, "user_id" | "role">): string {
  return share.user_id ? `user:${share.user_id}` : `role:${share.role}`;
}

/** Roles to share with: the server's list for people who may read it, otherwise the built-in roles. */
function useRoles() {
  const user = useCurrentUser();
  const canList = hasPermission(user, "users.manage");
  const roles = useQuery({ queryKey: ["roles"], queryFn: rolesApi.list, enabled: canList, staleTime: 5 * 60_000, retry: false });
  if (roles.data) return roles.data.items.map((r) => ({ value: String(r.code), label: r.name || roleLabel(String(r.code)) }));
  return Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }));
}

function AddPerson({ taken, ownerId, onAdd }: { taken: Set<string>; ownerId: string | null; onAdd: (share: FlowShare) => void }) {
  const searchId = useId();
  const [query, setQuery] = useState("");
  const [access, setAccess] = useState<FlowAccess>("run");
  const q = useDebouncedValue(query.trim(), 250);
  const people = useQuery({ queryKey: queryKeys.people(q), queryFn: ({ signal }) => playlistsApi.people(q, signal), enabled: q.length > 0, staleTime: 30_000 });
  const results = (people.data?.items ?? []).filter((p) => p.id !== ownerId && !taken.has(`user:${p.id}`));
  return (
    <div className="grid gap-2">
      <Label htmlFor={searchId}>Add people</Label>
      <div className="flex gap-2">
        <div className="relative min-w-0 flex-1">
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
                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => {
                    onAdd({ user_id: p.id, access, name: personName(p) });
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

function AddRole({ taken, onAdd }: { taken: Set<string>; onAdd: (share: FlowShare) => void }) {
  const roles = useRoles().filter((r) => !taken.has(`role:${r.value}`));
  const [role, setRole] = useState("");
  const [access, setAccess] = useState<FlowAccess>("run");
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
            onAdd({ role: chosen.value, access, name: chosen.label });
            setRole("");
          }}
        >
          <Users aria-hidden /> Add
        </Button>
      </div>
    </div>
  );
}

/** Share a workflow with people or roles (view, run or edit). Shares never change who the workflow acts as. */
export function FlowShareDialog({ workflow, onClose }: { workflow: { id: UUID; name: string }; onClose: () => void }) {
  const queryClient = useQueryClient();
  const detail = useQuery({ queryKey: flowKeys.workflow(workflow.id), queryFn: () => flowApi.get(workflow.id) });
  const [draft, setDraft] = useState<FlowShare[] | null>(null);
  const shares = draft ?? detail.data?.shares ?? [];
  const taken = new Set(shares.map(shareKey));
  const save = useMutation({
    mutationFn: () => flowApi.setShares(workflow.id, shares.map((s) => (s.user_id ? { user_id: s.user_id, access: s.access } : { role: s.role, access: s.access }))),
    onSuccess: (saved) => {
      queryClient.setQueryData(flowKeys.workflow(workflow.id), saved);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      toast.success(saved.shares.length ? `“${workflow.name}” is shared` : `“${workflow.name}” is no longer shared`);
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save who it’s shared with.")),
  });
  const edit = (next: FlowShare[]) => setDraft(next);
  const ownerName = detail.data?.owner?.name;
  return (
    <Dialog open onOpenChange={(open) => !open && !save.isPending && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="flow-share-dialog">
        <DialogHeader>
          <DialogTitle>Share “{workflow.name}”</DialogTitle>
          <DialogDescription>Let people see it, start it by hand, or change it.</DialogDescription>
        </DialogHeader>
        <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty" data-testid="flow-share-owner-note">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span>
            A shared workflow always acts with {ownerName ? `${ownerName}’s` : "its owner’s"} permissions, whoever starts or edits it. Someone else who runs it by hand must
            also hold the permissions its steps need, and changes they publish are recorded under their name. Who may change it can also have it read what{" "}
            {ownerName ?? "its owner"} listened to, rated and liked.
          </span>
        </p>
        {detail.isPending ? (
          <Skeleton className="h-32" />
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load the workflow" onRetry={() => void detail.refetch()} />
        ) : (
          <div className="grid gap-4">
            <AddPerson taken={taken} ownerId={detail.data.owner?.id ?? null} onAdd={(s) => edit([...shares, s])} />
            <AddRole taken={taken} onAdd={(s) => edit([...shares, s])} />
            <section className="grid gap-2" aria-label="Shared with">
              <p className="text-sm font-medium">Shared with</p>
              {shares.length === 0 ? (
                <p className="text-sm text-muted-foreground">Only {ownerName ?? "the owner"} and people who manage Flow can see it.</p>
              ) : (
                <ul className="grid gap-1.5">
                  {shares.map((s, index) => {
                    const name = s.name || (s.role ? roleLabel(s.role) : "A person");
                    return (
                      <li key={shareKey(s)} className="flex min-w-0 items-center gap-2 rounded-xl border bg-background/40 p-2 pl-3" data-testid="flow-share">
                        {s.role ? <Users className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <UserPlus className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
                        <span className="grid min-w-0 flex-1">
                          <span className="truncate text-sm font-medium">{name}</span>
                          {s.role && <span className="text-xs text-muted-foreground">Everyone with this role</span>}
                        </span>
                        <SelectField
                          aria-label={`What ${name} can do`}
                          className="w-32"
                          value={s.access}
                          options={ACCESS_SELECT}
                          onValueChange={(access) => edit(shares.map((x, i) => (i === index ? { ...x, access } : x)))}
                        />
                        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Stop sharing with ${name}`} onClick={() => edit(shares.filter((_, i) => i !== index))}>
                          <UserMinus aria-hidden />
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              )}
              <ul className="grid gap-0.5 text-xs text-muted-foreground">
                {ACCESS_OPTIONS.map((a) => (
                  <li key={a.value}>
                    <span className="font-medium text-foreground">{a.label}:</span> {a.description}
                  </li>
                ))}
              </ul>
            </section>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={draft === null || save.isPending || detail.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
