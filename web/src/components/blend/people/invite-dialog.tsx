"use client";

/**
 * Sonara Blend (Phase 42), W1: inviting people to a Blend: somebody of this server by name (`GET /blends/people` finds
 * them; whoever can't be invited isn't offered, and one answer covers everybody who can't be, so nothing tells who
 * declined or takes part without a name), or a link for people with an account (role, how long, how many times). A link's
 * address is shown once, when it's made. Also `PeopleSearch`, which the New Blend form uses before the Blend exists.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, UserPlus } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { type BlendInvitations, hoursText, type InvitablePerson, invitationDurations, linkAddress, type MadeInvitation, peopleApi, peopleKeys } from "@/lib/blend/people";
import type { BlendDetail, BlendRole } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { useOffline } from "./parts";

const USES = ["1", "2", "5", "10", "25", "50", "100", "any"] as const;
export const CANT_INVITE = "This person can’t be invited.";

function useDebounced<T>(value: T, ms = 300): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setSettled(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return settled;
}

/** Search people of this server; `onPick` for each result (with the Blend's id, only people who can be invited to it). */
export function PeopleSearch({ blendId, exclude = [], actionLabel, actionText = "Invite", onPick, busy, disabled }: { blendId?: string; exclude?: string[]; actionLabel: (p: InvitablePerson) => string; actionText?: string; onPick: (p: InvitablePerson) => void; busy?: string | null; disabled?: boolean }) {
  const [q, setQ] = useState("");
  const query = useDebounced(q.trim());
  const id = useId();
  const found = useQuery({
    queryKey: peopleKeys.search(query, blendId),
    queryFn: () => peopleApi.search(query, blendId),
    enabled: query.length > 0,
    retry: retryBlends,
    staleTime: 15_000,
  });
  const items = (found.data?.items ?? []).filter((p) => !exclude.includes(p.id));
  return (
    <div className="grid gap-2" data-testid="blend-people-search">
      <FormField label="Find people on this server" hint="By username or display name.">
        {(control) => (
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input {...control} type="search" className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} autoComplete="off" maxLength={64} aria-controls={`${id}-results`} />
          </div>
        )}
      </FormField>
      <div id={`${id}-results`} aria-live="polite" className="grid gap-1">
        {query.length > 0 && found.isPending && <ListSkeleton rows={2} />}
        {found.isError && <p className="text-sm text-destructive">{errorMessage(found.error, "Couldn’t search.")}</p>}
        {query.length > 0 && found.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">Nobody you can invite matches “{query}”.</p>}
        {items.length > 0 && (
          <ul className="grid max-h-64 gap-1 overflow-y-auto" aria-label="People found">
            {items.map((p) => (
              <li key={p.id} className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2">
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium">{p.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">@{p.username}</span>
                </span>
                <Button type="button" size="sm" variant="outline" onClick={() => onPick(p)} disabled={disabled || busy === p.id} aria-label={actionLabel(p)}>
                  <UserPlus aria-hidden /> {busy === p.id ? "Inviting…" : actionText}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/** A link's address, shown once with a copy button. */
export function MadeLink({ made }: { made: MadeInvitation }) {
  if (!made.path) return null;
  const address = linkAddress(made.path);
  return (
    <div className="grid gap-2 rounded-lg border bg-muted/30 p-3" data-testid="blend-made-link">
      <p className="text-sm font-medium">Your link</p>
      <div className="flex min-w-0 items-center gap-2">
        <Input readOnly value={address} aria-label="Link address" className="min-w-0 flex-1 font-mono text-xs" onFocus={(e) => e.currentTarget.select()} />
        <CopyButton value={address} label="Copy link" />
      </div>
      <p className="text-xs text-muted-foreground">This is the only time the link is shown. Only people with an account here can use it, and only after they sign in.</p>
    </div>
  );
}

function LinkForm({ blend, data }: { blend: BlendDetail; data: BlendInvitations }) {
  const options = useBlendOptions().data;
  const queryClient = useQueryClient();
  const offline = useOffline();
  const [role, setRole] = useState<BlendRole>(data.roles.includes("participant") ? "participant" : (data.roles[0] ?? "participant"));
  const [hours, setHours] = useState(String(data.default_hours));
  const [uses, setUses] = useState<(typeof USES)[number]>("1");
  const [message, setMessage] = useState("");
  const make = useMutation({
    mutationFn: () => peopleApi.invite(blend.id, { role, expires_in_hours: Number(hours), max_uses: uses === "any" ? null : Number(uses), message: message.trim() || undefined }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: peopleKeys.invited(blend.id) }),
  });
  if (!data.links) return <p className="text-sm text-muted-foreground">Links are turned off on this server. Invite people by name instead.</p>;
  return (
    <form
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        make.mutate();
      }}
    >
      <div className="grid gap-3 sm:grid-cols-3">
        <FormField label="Joins as">{(c) => <SelectField {...c} value={role} onValueChange={(v) => setRole(v as BlendRole)} options={data.roles.map((r) => ({ value: r, label: labelOf(options?.roles, r) ?? r }))} />}</FormField>
        <FormField label="Works for">{(c) => <SelectField {...c} value={hours} onValueChange={setHours} options={invitationDurations(data.max_hours, data.default_hours).map((h) => ({ value: String(h), label: hoursText(h) }))} />}</FormField>
        <FormField label="People who can use it">{(c) => <SelectField {...c} value={uses} onValueChange={(v) => setUses(v as (typeof USES)[number])} options={USES.map((u) => ({ value: u, label: u === "any" ? "As many as fit" : u }))} />}</FormField>
      </div>
      <FormField label="Message" optional hint="Shown to whoever opens the link.">
        {(c) => <Textarea {...c} value={message} onChange={(e) => setMessage(e.target.value)} maxLength={500} rows={2} />}
      </FormField>
      <p className="text-xs text-muted-foreground">Whoever has the link can use it. One use and a short time are safest.</p>
      {make.isError && (
        <p role="alert" className="text-sm text-destructive">
          {errorMessage(make.error, "Couldn’t make the link.")}
        </p>
      )}
      {make.data && <MadeLink made={make.data} />}
      <div>
        <Button type="submit" disabled={make.isPending || offline} data-testid="blend-make-link">
          {make.isPending ? "Making…" : make.data ? "Make another link" : "Make a link"}
        </Button>
      </div>
    </form>
  );
}

function PersonForm({ blend, data }: { blend: BlendDetail; data: BlendInvitations }) {
  const options = useBlendOptions().data;
  const queryClient = useQueryClient();
  const offline = useOffline();
  const [role, setRole] = useState<BlendRole>(data.roles.includes("participant") ? "participant" : (data.roles[0] ?? "participant"));
  const [hours, setHours] = useState(String(data.default_hours));
  const [message, setMessage] = useState("");
  const [result, setResult] = useState<{ name: string; ok: boolean } | null>(null);
  const [invited, setInvited] = useState<string[]>([]);
  const invite = useMutation({
    mutationFn: (person: InvitablePerson) => peopleApi.invite(blend.id, { user_id: person.id, role, expires_in_hours: Number(hours), message: message.trim() || undefined }),
    onSuccess: (_, person) => {
      setResult({ name: person.name, ok: true });
      setInvited((list) => [...list, person.id]);
      void queryClient.invalidateQueries({ queryKey: peopleKeys.invited(blend.id) });
    },
    onError: (error, person) => {
      if (isApiError(error) && error.status === 422) setResult({ name: person.name, ok: false });
      else toast.error(errorMessage(error, "Couldn’t invite them."));
    },
  });
  return (
    <div className="grid gap-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Joins as">{(c) => <SelectField {...c} value={role} onValueChange={(v) => setRole(v as BlendRole)} options={data.roles.map((r) => ({ value: r, label: labelOf(options?.roles, r) ?? r }))} />}</FormField>
        <FormField label="Answer within">{(c) => <SelectField {...c} value={hours} onValueChange={setHours} options={invitationDurations(data.max_hours, data.default_hours).map((h) => ({ value: String(h), label: hoursText(h) }))} />}</FormField>
      </div>
      <FormField label="Message" optional>
        {(c) => <Textarea {...c} value={message} onChange={(e) => setMessage(e.target.value)} maxLength={500} rows={2} />}
      </FormField>
      <PeopleSearch blendId={blend.id} exclude={invited} actionLabel={(p) => `Invite ${p.name}`} onPick={(p) => invite.mutate(p)} busy={invite.isPending ? (invite.variables?.id ?? null) : null} disabled={offline} />
      <p role="status" className="text-sm" data-testid="blend-invite-result">
        {result ? (result.ok ? `${result.name} is invited and will be told.` : `${CANT_INVITE} (${result.name})`) : ""}
      </p>
    </div>
  );
}

export function InviteDialog({ blend, open, onOpenChange, onCloseAutoFocus }: { blend: BlendDetail; open: boolean; onOpenChange: (open: boolean) => void; onCloseAutoFocus?: (event: Event) => void }) {
  const data = useQuery({ queryKey: peopleKeys.invited(blend.id), queryFn: () => peopleApi.invitations(blend.id), enabled: open && blend.access.invite, retry: retryBlends });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="blend-invite-dialog" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>Invite people to “{blend.name}”</DialogTitle>
          <DialogDescription>Nothing about them is used before they look at what the Blend asks for and join.</DialogDescription>
        </DialogHeader>
        {data.isPending ? (
          <ListSkeleton rows={3} />
        ) : data.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(data.error, "Couldn’t load what you may give.")}
          </p>
        ) : (
          <Tabs defaultValue="person" className="grid gap-3">
            <TabsList aria-label="How to invite">
              <TabsTrigger value="person">A person</TabsTrigger>
              <TabsTrigger value="link">A link</TabsTrigger>
            </TabsList>
            <TabsContent value="person" className="mt-0">
              <PersonForm blend={blend} data={data.data} />
            </TabsContent>
            <TabsContent value="link" className="mt-0">
              <LinkForm blend={blend} data={data.data} />
            </TabsContent>
          </Tabs>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Done
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
