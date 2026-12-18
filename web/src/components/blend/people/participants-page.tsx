"use client";

/**
 * Sonara Blend (Phase 42), W1: `/blends/[id]/participants`. Who is in the Blend (people and guests) with their role, the
 * part of the playlist that was for them where they share statistics, and their weight where the weighting uses weights;
 * inviting people by name or link and the invitations that wait; changing roles and weights, removing someone, handing the
 * Blend over, and leaving. What each control does comes from the server (`can` on each person, `access` on the Blend).
 * Anonymous people are "Participant": nothing on the page leads from one of their entries to another.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, UserPlus } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type RefObject, useRef, useState } from "react";
import { toast } from "sonner";
import { BlendGuests } from "@/components/blend/guests/manage";
import { Person } from "@/components/blend/shared/person";
import { useBlend } from "@/components/blend/blend-shell";
import { BlendsOff } from "@/components/blend/blend-parts";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { blendsApi, blendsOff, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import { type BlendMember, type BlendMembers, hoursText, type MadeInvitation, peopleApi, peopleKeys, type SentInvitation, usesText } from "@/lib/blend/people";
import type { BlendDetail, BlendRole } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { InviteDialog, MadeLink } from "./invite-dialog";
import { LeaveDialog } from "./leave-dialog";
import { ArchivedNote, focusInstead, isClosed, NotAllowed, OfflineNote, Section, useOffline } from "./parts";

type Action = { kind: "role" | "weight" | "remove" | "transfer"; member: BlendMember };
/** What a dialog of this page is given: what to do when it closes, and where focus goes then. */
type DialogProps = { onDone: (changed: boolean) => void; onCloseAutoFocus: (event: Event) => void };

const count = (n: number, one: string) => `${n.toLocaleString("en-US")} ${n === 1 ? one : `${one}s`}`;

function MemberRow({
  member,
  blend,
  share,
  onAction,
  menuRef,
}: {
  member: BlendMember;
  blend: BlendDetail;
  share: { share: number; weight: number } | undefined;
  onAction: (a: Action) => void;
  menuRef: (element: HTMLButtonElement | null) => void;
}) {
  const options = useBlendOptions().data;
  const role = labelOf(options?.roles, member.role) ?? member.role;
  const closed = isClosed(blend);
  const actions = closed
    ? member.can.take_over
      ? (["transfer"] as const)
      : ([] as const)
    : ([...(member.can.roles.length > 0 ? ["role"] : []), ...(member.can.weight && blend.weighting === "custom" ? ["weight"] : []), ...(member.can.take_over ? ["transfer"] : []), ...(member.can.remove ? ["remove"] : [])] as Action["kind"][]);
  const name = member.you ? "You" : member.name;
  const words: Record<Action["kind"], string> = { role: "Change role…", weight: "Change weight…", transfer: "Hand the Blend over…", remove: member.kind === "guest" ? "Remove guest…" : "Remove…" };
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2.5 sm:px-4" data-testid="blend-member">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
        <Person person={member} size="md" suffix={member.kind === "guest" ? "(guest)" : undefined} />
        <ToneBadge tone="neutral">{role}</ToneBadge>
        {member.away && <ToneBadge tone="warning">Account turned off</ToneBadge>}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        {member.joined_at && <span>Joined {formatDate(member.joined_at)}</span>}
        {share && (
          <span>
            {share.share}% of the playlist{blend.weighting !== "equal" ? ` (meant: ${share.weight}%)` : ""}
          </span>
        )}
        {blend.weighting === "custom" && member.weight !== null && <span>Weight {member.weight.toLocaleString("en-US")}</span>}
        {blend.weighting === "custom" && member.weight === null && (member.you || member.can.weight) && <span>Weight like everyone else</span>}
      </div>
      {actions.length > 0 && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button ref={menuRef} variant="ghost" size="icon-sm" aria-label={`Manage ${name}`}>
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {actions.map((kind) => (
              <DropdownMenuItem key={kind} variant={kind === "remove" ? "destructive" : "default"} onSelect={() => onAction({ kind, member })}>
                {words[kind]}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </li>
  );
}

function RoleDialog({ blend, member, onDone, onCloseAutoFocus }: { blend: BlendDetail; member: BlendMember } & DialogProps) {
  const options = useBlendOptions().data;
  const queryClient = useQueryClient();
  const [role, setRole] = useState<BlendRole>(member.role);
  const save = useMutation({
    mutationFn: () => peopleApi.updateMember(blend.id, member.member_id, { role }),
    onSuccess: (members) => {
      queryClient.setQueryData(blendKeys.members(blend.id), members);
      void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
      toast.success("Role changed.");
      onDone(true);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the role.")),
  });
  const roles = [...new Set([member.role, ...member.can.roles])];
  return (
    <Dialog open onOpenChange={(open) => !open && onDone(false)}>
      <DialogContent className="sm:max-w-md" data-testid="blend-role-dialog" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>Role of {member.name}</DialogTitle>
          <DialogDescription>What they may do in this Blend. What they share stays their own choice.</DialogDescription>
        </DialogHeader>
        <fieldset className="grid gap-1.5">
          <legend className="sr-only">Role</legend>
          {roles.map((r) => {
            const word = options?.roles.find((o) => o.id === r);
            return (
              <label key={r} className="flex cursor-pointer items-start gap-2 rounded-lg p-1.5 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                <input type="radio" name="blend-role" checked={role === r} onChange={() => setRole(r)} className="mt-1 size-4 accent-[var(--foreground)]" />
                <span className="grid gap-0.5">
                  <span className="text-sm">{word?.label ?? r}</span>
                  {word?.description && <span className="text-xs text-muted-foreground">{word.description}</span>}
                </span>
              </label>
            );
          })}
        </fieldset>
        {member.role === "viewer" && role !== "viewer" && <p className="text-sm text-muted-foreground">They joined to listen along, so they share nothing until they choose what to share themselves.</p>}
        {member.role !== "viewer" && role === "viewer" && <p className="text-sm text-muted-foreground">As a viewer nothing about them is used anymore. Their choices stay, unused.</p>}
        <DialogFooter>
          <Button variant="outline" onClick={() => onDone(false)}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending || role === member.role}>
            {save.isPending ? "Saving…" : "Change role"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function WeightDialog({ blend, member, onDone, onCloseAutoFocus }: { blend: BlendDetail; member: BlendMember } & DialogProps) {
  const queryClient = useQueryClient();
  const [weight, setWeight] = useState<number>(member.weight ?? 1);
  const [same, setSame] = useState(member.weight === null);
  const bad = !same && (!Number.isFinite(weight) || weight < 0 || weight > 10);
  const save = useMutation({
    mutationFn: () => peopleApi.updateMember(blend.id, member.member_id, { weight: same ? null : weight }),
    onSuccess: (members) => {
      queryClient.setQueryData(blendKeys.members(blend.id), members);
      toast.success("Weight saved. It counts with the next playlist.");
      onDone(true);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the weight.")),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onDone(false)}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>How much {member.name} counts</DialogTitle>
          <DialogDescription>With custom weighting, a person with weight 2 counts twice as much as one with 1. Nobody is guaranteed a share.</DialogDescription>
        </DialogHeader>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={same} onChange={(e) => setSame(e.target.checked)} className="size-4 accent-[var(--foreground)]" /> Like everyone else
        </label>
        {!same && (
          <FormField label="Weight" hint="0 to 10" error={bad ? "Enter a number from 0 to 10." : null}>
            {(c) => <NumberInput {...c} value={weight} onValueChange={setWeight} />}
          </FormField>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onDone(false)}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending || bad}>
            {save.isPending ? "Saving…" : "Save weight"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RemoveDialog({ blend, member, onDone, onCloseAutoFocus }: { blend: BlendDetail; member: BlendMember } & DialogProps) {
  const queryClient = useQueryClient();
  const [removeTracks, setRemoveTracks] = useState(false);
  const guest = member.kind === "guest";
  const remove = async () => {
    try {
      await peopleApi.removeMember(blend.id, member.member_id, removeTracks);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t remove them."));
      throw error;
    }
    queryClient.setQueryData<BlendMembers>(blendKeys.members(blend.id), (old) => (old ? { ...old, items: old.items.filter((m) => m !== member) } : old));
    void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
    toast.success(`${member.name} ${guest ? "is no longer a guest" : "is no longer in the Blend"}.`);
    onDone(true);
  };
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onDone(false)}
      title={`Remove ${member.name}?`}
      description={
        <span className="grid gap-2">
          <span>
            {guest
              ? "Their access ends now, and their name, what they entered, their ratings and their votes are deleted."
              : "Their votes, notes, switches and scores in this Blend are deleted, as when they leave. The Blend’s open invitation links end too, so nobody comes straight back with one."}
          </span>
          {!guest && (
            <label className="flex items-center gap-2 text-foreground">
              <input type="checkbox" checked={removeTracks} onChange={(e) => setRemoveTracks(e.target.checked)} className="size-4 accent-[var(--foreground)]" /> Also take out the tracks they added
            </label>
          )}
        </span>
      }
      confirmLabel="Remove"
      destructive
      onConfirm={remove}
      onCloseAutoFocus={onCloseAutoFocus}
    />
  );
}

function TransferDialog({ blend, members, preset, onDone, onCloseAutoFocus }: { blend: BlendDetail; members: BlendMember[]; preset: BlendMember | null } & DialogProps) {
  const queryClient = useQueryClient();
  const candidates = members.filter((m) => m.can.take_over);
  const [pick, setPick] = useState(preset ? Math.max(0, candidates.indexOf(preset)) : 0);
  const to = candidates[pick];
  const transfer = useMutation({
    mutationFn: () => peopleApi.transfer(blend.id, (to as BlendMember).member_id),
    onSuccess: (next) => {
      queryClient.setQueryData(blendKeys.detail(blend.id), next);
      void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      toast.success(`${to?.name} owns the Blend now. You stay as an administrator.`);
      onDone(true);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t hand the Blend over.")),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onDone(false)}>
      <DialogContent className="sm:max-w-md" data-testid="blend-transfer-dialog" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>Hand “{blend.name}” over</DialogTitle>
          <DialogDescription>It takes effect at once and they’re told. You stay in the Blend as an administrator. Only people who take part under their name and may run Blends on this server can take it.</DialogDescription>
        </DialogHeader>
        {candidates.length === 0 ? (
          <p className="text-sm">Nobody here can take it over right now.</p>
        ) : (
          <fieldset className="grid gap-1.5">
            <legend className="mb-1 text-sm font-medium">New owner</legend>
            {candidates.map((m, i) => (
              <label key={m.member_id} className="flex cursor-pointer items-center gap-2 rounded-lg p-1.5 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                <input type="radio" name="blend-new-owner" checked={pick === i} onChange={() => setPick(i)} className="size-4 accent-[var(--foreground)]" />
                <Person person={m} />
              </label>
            ))}
          </fieldset>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onDone(false)}>
            Cancel
          </Button>
          <Button onClick={() => transfer.mutate()} disabled={transfer.isPending || !to} data-testid="blend-transfer-confirm">
            {transfer.isPending ? "Handing over…" : to ? `Hand over to ${to.name}` : "Hand over"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function InvitationRow({ blend, item, onMade }: { blend: BlendDetail; item: SentInvitation; onMade: (made: MadeInvitation) => void }) {
  const options = useBlendOptions().data;
  const queryClient = useQueryClient();
  const offline = useOffline();
  const [revoking, setRevoking] = useState(false);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: peopleKeys.invited(blend.id) });
  const resend = useMutation({
    mutationFn: () => peopleApi.resend(blend.id, item.id),
    onSuccess: (made) => {
      refresh();
      if (made.path) onMade(made);
      toast.success(item.link ? "The link has a new address; the old one stopped working." : "Asked again. The time starts anew.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t ask again.")),
  });
  const who = item.person ? item.person.name : "A link";
  const uses = usesText(item.uses, item.max_uses);
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2.5 sm:px-4" data-testid="blend-sent-invitation">
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p className="flex flex-wrap items-center gap-2 text-sm font-medium">
          <span className="truncate">{who}</span>
          <ToneBadge tone="neutral">{labelOf(options?.roles, item.role) ?? item.role}</ToneBadge>
          {!item.works && <ToneBadge tone="warning">Doesn’t work now</ToneBadge>}
        </p>
        <p className="text-xs text-muted-foreground">
          {[item.person ? `@${item.person.username}` : null, item.by ? `by ${item.by.you ? "you" : item.by.name}` : null, uses, `until ${formatDateTime(item.expires_at)}`].filter(Boolean).join(" · ")}
        </p>
      </div>
      <div className="flex gap-1">
        <Button variant="ghost" size="sm" onClick={() => resend.mutate()} disabled={resend.isPending || offline} aria-label={`Ask again: ${who}`}>
          Ask again
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setRevoking(true)} disabled={offline} aria-label={`Take back: ${who}`}>
          Take back
        </Button>
      </div>
      <ConfirmDialog
        open={revoking}
        onOpenChange={setRevoking}
        title="Take this invitation back?"
        description={item.link ? "Nobody can join with this link anymore. Whoever joined with it stays." : "It stops working. If they joined already, they stay."}
        confirmLabel="Take back"
        destructive
        onConfirm={async () => {
          try {
            await peopleApi.revoke(blend.id, item.id);
            refresh();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t take it back."));
            throw error;
          }
        }}
      />
    </li>
  );
}

function Invitations({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: peopleKeys.invited(blend.id), queryFn: () => peopleApi.invitations(blend.id), retry: retryBlends });
  const [made, setMade] = useState<MadeInvitation | null>(null);
  if (query.isPending) return <ListSkeleton rows={2} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the invitations" onRetry={() => void query.refetch()} />;
  const items = query.data.items;
  return (
    <Section
      title="Invitations waiting for an answer"
      description={`Someone who declined, or joined without their name, looks the same here as someone who hasn’t answered: the invitation waits until it runs out. Invitations work for at most ${hoursText(query.data.max_hours)}.`}
      testId="blend-sent-invitations"
    >
      {made && <MadeLink made={made} />}
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">None.</p>
      ) : (
        <ul className="divide-y rounded-xl border bg-background">
          {items.map((item) => (
            <InvitationRow key={item.id} blend={blend} item={item} onMade={setMade} />
          ))}
        </ul>
      )}
    </Section>
  );
}

/** Your own place: leave, or (the owner) the ways out. `button`: its button, the one or the other. */
function YourPlace({ blend, members, onTransfer, button }: { blend: BlendDetail; members: BlendMember[]; onTransfer: () => void; button: RefObject<HTMLButtonElement | null> }) {
  const [leaving, setLeaving] = useState(false);
  const offline = useOffline();
  if (!blend.me) return null;
  if (blend.me.role === "owner") {
    const canHand = members.some((m) => m.can.take_over);
    return (
      <Section title="Your place" description="You own this Blend, so you can’t simply leave it." testId="blend-your-place">
        {canHand ? (
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm">Hand it over to someone, then leave if you like. You stay as an administrator after handing it over.</p>
            <Button ref={button} variant="outline" onClick={onTransfer} disabled={offline}>
              Hand the Blend over…
            </Button>
          </div>
        ) : (
          <p className="text-sm">
            Nobody here can take it over: that needs someone who takes part under their name and may run Blends on this server. You can invite someone, or{" "}
            <Link href={blendHref(blend.id, "/settings")} className="font-medium underline-offset-4 hover:underline">
              archive or delete it in Settings
            </Link>
            .
          </p>
        )}
      </Section>
    );
  }
  return (
    <Section title="Your place" testId="blend-your-place">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm">Leaving deletes what you gave this Blend; you choose what happens to your copy and the tracks you added.</p>
        <Button ref={button} variant="outline" onClick={() => setLeaving(true)} disabled={offline} data-testid="blend-leave">
          Leave the Blend…
        </Button>
      </div>
      <LeaveDialog blend={blend} open={leaving} onOpenChange={setLeaving} onCloseAutoFocus={(event) => focusInstead(event, button.current)} />
    </Section>
  );
}

export function ParticipantsPage() {
  const blend = useBlend();
  const params = useSearchParams();
  const offline = useOffline();
  const heading = useRef<HTMLHeadingElement>(null);
  const inviteButton = useRef<HTMLButtonElement>(null);
  const placeButton = useRef<HTMLButtonElement>(null);
  const menus = useRef(new Map<string, HTMLButtonElement>());
  // where focus goes when a person's dialog closes: back to their menu, or to the list's heading once their row went away
  const back = useRef<HTMLElement | null>(null);
  const [inviting, setInviting] = useState(params.get("invite") === "1" && blend.access.invite && !isClosed(blend));
  const [action, setAction] = useState<Action | null>(null);
  const [transferring, setTransferring] = useState(false);
  const members = useQuery({ queryKey: blendKeys.members(blend.id), queryFn: () => peopleApi.members(blend.id), retry: retryBlends });
  const tracks = useQuery({ queryKey: blendKeys.tracks(blend.id), queryFn: () => blendsApi.tracks(blend.id), enabled: blend.has_playlist, retry: retryBlends });
  const shares = new Map((tracks.data?.shares?.people ?? []).map((p) => [p.member_id, { share: p.share, weight: p.weight }]));
  const act = (next: Action) => {
    back.current = menus.current.get(next.member.member_id) ?? null;
    setAction(next);
  };
  const done = (changed: boolean, kind: Action["kind"]) => {
    if (changed && kind === "remove") back.current = heading.current;
    setAction(null);
  };
  const toOpener = (event: Event) => focusInstead(event, back.current, heading.current);
  if (members.isPending)
    return (
      <LoadingRegion label="Loading who is in the Blend">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (blendsOff(members.error)) return <BlendsOff />;
  if (members.isError) return <ErrorState error={members.error} title="Couldn’t load who is in this Blend" onRetry={() => void members.refetch()} />;
  const data = members.data;
  const closed = isClosed(blend);
  const others = data.items.filter((m) => !m.you);
  return (
    <div className="grid min-w-0 gap-5" data-testid="blend-participants">
      <ArchivedNote blend={blend} />
      <OfflineNote />
      <section className="grid min-w-0 gap-3" aria-labelledby="blend-people-title">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div className="grid gap-0.5">
            <h2 id="blend-people-title" ref={heading} tabIndex={-1} className="text-lg font-semibold tracking-tight outline-none">
              Who is in it
            </h2>
            <p className="text-sm text-muted-foreground">
              {[count(data.participants, "participant"), data.guests > 0 ? count(data.guests, "guest") : null, data.viewers > 0 ? count(data.viewers, "viewer") : null].filter(Boolean).join(", ")}. Room for {count(data.capacity, "participant")}.
            </p>
          </div>
          {blend.access.invite && !closed && (
            <Button ref={inviteButton} onClick={() => setInviting(true)} disabled={offline} data-testid="blend-invite">
              <UserPlus aria-hidden /> Invite people
            </Button>
          )}
        </div>
        {others.length === 0 && <p className="text-sm text-muted-foreground">{blend.has_playlist ? "Nobody else is in this Blend now." : "Nobody else is here yet. The playlist is made when the first person joins."}</p>}
        <ul className="divide-y rounded-xl border" aria-labelledby="blend-people-title">
          {data.items.map((m) => (
            <MemberRow
              key={m.member_id}
              member={m}
              blend={blend}
              share={shares.get(m.member_id)}
              onAction={act}
              menuRef={(element) => {
                if (element) menus.current.set(m.member_id, element);
                else menus.current.delete(m.member_id);
              }}
            />
          ))}
        </ul>
        {tracks.data?.shares && tracks.data.shares.hidden > 0 && <p className="text-xs text-muted-foreground">Parts of the playlist are shown only for people who share their statistics and name.</p>}
        {!blend.access.invite && !closed && <NotAllowed>Only people whose role allows it can invite others. Ask the owner if you’d like someone to join.</NotAllowed>}
      </section>
      {blend.access.invite && <Invitations blend={blend} />}
      <BlendGuests blend={blend} />
      <YourPlace blend={blend} members={data.items} onTransfer={() => setTransferring(true)} button={placeButton} />
      {inviting && <InviteDialog blend={blend} open={inviting} onOpenChange={setInviting} onCloseAutoFocus={(event) => focusInstead(event, inviteButton.current, heading.current)} />}
      {action?.kind === "role" && <RoleDialog blend={blend} member={action.member} onDone={(c) => done(c, "role")} onCloseAutoFocus={toOpener} />}
      {action?.kind === "weight" && <WeightDialog blend={blend} member={action.member} onDone={(c) => done(c, "weight")} onCloseAutoFocus={toOpener} />}
      {action?.kind === "remove" && <RemoveDialog blend={blend} member={action.member} onDone={(c) => done(c, "remove")} onCloseAutoFocus={toOpener} />}
      {(action?.kind === "transfer" || transferring) && (
        <TransferDialog
          blend={blend}
          members={data.items}
          preset={action?.kind === "transfer" ? action.member : null}
          onDone={(c) => {
            setTransferring(false);
            done(c, "transfer");
          }}
          onCloseAutoFocus={(event) => focusInstead(event, transferring ? placeButton.current : back.current, heading.current)}
        />
      )}
    </div>
  );
}
