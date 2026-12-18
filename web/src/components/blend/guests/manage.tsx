"use client";

/**
 * Sonara Blend (Phase 42), guests (BQ): guests without an account, for the people who run a Blend: make a link, see which
 * ones are open and who came, take links back and end a guest's access. For the Participants page:
 * `<BlendGuests blend={useBlend()} />`. Shows nothing to people who may not make guest links.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, UserRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { guestsApi, guestsKey, type BlendGuest, type BlendGuests as Guests, type GuestLink } from "@/lib/blend/guests";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { formatDate, formatDateTime } from "@/lib/utils/format";

const HOURS = [1, 6, 24, 72, 168, 336, 720, 2160, 4320, 8760] as const;
const USES = [1, 2, 5, 10, 25, 50] as const;

const plural = (n: number, one: string) => `${n.toLocaleString("en-US")} ${n === 1 ? one : `${one}s`}`;
const hoursText = (h: number) => (h < 24 ? plural(h, "hour") : plural(h / 24, "day"));

/** The durations up to the server's limit, with the limit itself and the default. */
export function durations(limits: Guests["limits"]): number[] {
  const longest = limits.max_days * 24;
  return [...new Set([...HOURS.filter((h) => h <= longest), longest, limits.default_hours])].sort((a, b) => a - b);
}

function NewLink({ blend, limits, full }: { blend: BlendDetail; limits: Guests["limits"]; full: boolean }) {
  const queryClient = useQueryClient();
  const [hours, setHours] = useState(String(limits.default_hours));
  const [uses, setUses] = useState("1");
  const create = useMutation({
    mutationFn: () => guestsApi.createLink(blend.id, { expires_in_hours: Number(hours), max_uses: uses === "any" ? undefined : Number(uses) }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: guestsKey(blend.id) }),
  });
  const made = create.data;
  const address = made && typeof window !== "undefined" ? new URL(made.path, window.location.origin).toString() : "";
  return (
    <div className="grid gap-4 rounded-lg border p-4">
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <FormField label="Works for" className="w-36">
          {(props) => (
            <Select value={hours} onValueChange={setHours}>
              <SelectTrigger {...props} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {durations(limits).map((h) => (
                  <SelectItem key={h} value={String(h)}>
                    {hoursText(h)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </FormField>
        <FormField label="How many can join" className="w-40">
          {(props) => (
            <Select value={uses} onValueChange={setUses}>
              <SelectTrigger {...props} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {USES.filter((n) => n <= Math.max(1, limits.max_guests)).map((n) => (
                  <SelectItem key={n} value={String(n)}>
                    {plural(n, "guest")}
                  </SelectItem>
                ))}
                <SelectItem value="any">No limit</SelectItem>
              </SelectContent>
            </Select>
          )}
        </FormField>
        <Button type="submit" disabled={create.isPending || full}>
          <Link2 aria-hidden /> {create.isPending ? "Making the link…" : "Make a guest link"}
        </Button>
      </form>
      <p className="text-sm text-muted-foreground text-pretty">
        {full
          ? `This Blend has ${limits.max_open_links} open guest links, the most it can have. Take one back first.`
          : "Whoever has the link can join without an account until it runs out. The access of everyone who joined with it ends at the same time, and what they entered is deleted."}
      </p>
      {create.error && <FormAlert>{errorMessage(create.error, "Couldn’t make the link.")}</FormAlert>}
      {made && (
        <div className="grid gap-2 rounded-lg bg-muted/50 p-3" role="status" data-testid="guest-link">
          <FormField label="The new link" hint={`Copy it now: it isn’t shown again. It works until ${formatDateTime(made.link.expires_at)}.`}>
            {(props) => (
              <div className="flex flex-wrap gap-2">
                <Input {...props} readOnly value={address} onFocus={(e) => e.target.select()} className="min-w-0 flex-1 font-mono text-xs" />
                <CopyButton value={address} label="Copy link" />
              </div>
            )}
          </FormField>
        </div>
      )}
    </div>
  );
}

function linkUse(link: GuestLink): string {
  if (link.max_uses === null) return `${plural(link.uses, "guest")} joined with it`;
  return `${link.uses} of ${plural(link.max_uses, "guest")} joined`;
}

function guestFacts(guest: BlendGuest): string {
  const until = formatDateTime(guest.expires_at);
  const facts = guest.joined_at ? [`Joined ${formatDate(guest.joined_at)}`, `until ${until}`] : [`Until ${until}`];
  // The day is the server's (UTC); noon keeps it the same day here.
  if (guest.last_seen_on) facts.push(`last here ${formatDate(`${guest.last_seen_on}T12:00:00`)}`);
  if (guest.added_music === false) facts.push("hasn’t entered any music yet");
  return facts.join(" · ");
}

type Asking = { kind: "link"; link: GuestLink } | { kind: "guest"; guest: BlendGuest } | { kind: "off" };

function Lists({ blend, data }: { blend: BlendDetail; data: Guests }) {
  const queryClient = useQueryClient();
  const [asking, setAsking] = useState<Asking | null>(null);
  const [open, setOpen] = useState(false); // apart from `asking`, so the words stay while the dialog closes
  const ask = (what: Asking) => {
    setAsking(what);
    setOpen(true);
  };
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
    void queryClient.invalidateQueries({ queryKey: blendKeys.list });
  };
  const act = useMutation({
    mutationFn: async (what: Asking) => {
      if (what.kind === "link") await guestsApi.revokeLink(blend.id, what.link.id);
      else if (what.kind === "guest") await guestsApi.remove(blend.id, what.guest.member_id);
      else await blendsApi.update(blend.id, { allow_guests: false, expected_version: blend.version });
    },
    onSettled: refresh, // also after a failure: somebody else may have changed it
    onError: (error) => toast.error(errorMessage(error, "That didn’t work.")),
  });
  const said: Record<Asking["kind"], { title: string; description: string; confirm: string }> = {
    link: { title: "Take this link back?", description: "Nobody can join with it anymore. Guests who already did stay until their time is over.", confirm: "Take back" },
    guest: {
      title: asking?.kind === "guest" ? `Remove ${asking.guest.name}?` : "",
      description: "Their access ends now, and what they entered and their votes are deleted. This can’t be undone. With a link that still works, they could join again.",
      confirm: "Remove",
    },
    off: {
      title: "Stop taking guests?",
      description: "Open guest links stop working, and everyone who is here as a guest is removed with what they entered. This can’t be undone.",
      confirm: "Stop and remove guests",
    },
  };
  const words = said[asking?.kind ?? "link"];
  return (
    <>
      {data.links.length > 0 && (
        <div className="grid gap-2">
          <h3 className="text-sm font-medium">Open links</h3>
          <ul className="grid gap-2" aria-label="Open guest links">
            {data.links.map((link) => (
              <li key={link.id} className="flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2">
                <Link2 className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <div className="min-w-0 flex-1 text-sm">
                  <p>{linkUse(link)}</p>
                  <p className="text-xs text-muted-foreground">
                    Made {formatDate(link.created_at)} · works until {formatDateTime(link.expires_at)}
                  </p>
                </div>
                <Button variant="ghost" size="sm" onClick={() => ask({ kind: "link", link })} aria-label={`Take back the link made ${formatDateTime(link.created_at)}`}>
                  Take back
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="grid gap-2">
        <h3 className="text-sm font-medium">Guests</h3>
        {data.guests.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nobody is here as a guest now.</p>
        ) : (
          <ul className="grid gap-2" aria-label="Guests">
            {data.guests.map((guest) => (
              <li key={guest.member_id} className="flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2">
                <UserRound className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <div className="min-w-0 flex-1 text-sm">
                  <p className="font-medium break-words">{guest.name}</p>
                  <p className="text-xs text-muted-foreground text-pretty">{guestFacts(guest)}</p>
                </div>
                <Button variant="ghost" size="sm" onClick={() => ask({ kind: "guest", guest })} aria-label={`Remove ${guest.name}`}>
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
      {data.allow_guests && blend.access.configure && (
        <Button variant="outline" size="sm" className="justify-self-start" onClick={() => ask({ kind: "off" })}>
          Stop taking guests
        </Button>
      )}
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={words.title}
        description={words.description}
        confirmLabel={words.confirm}
        destructive
        onConfirm={() => (asking ? act.mutateAsync(asking) : undefined)}
      />
    </>
  );
}

/** What can be done about guests now: make a link, or why not. */
function Doorway({ blend, data }: { blend: BlendDetail; data: Guests }) {
  const queryClient = useQueryClient();
  const allow = useMutation({
    mutationFn: () => blendsApi.update(blend.id, { allow_guests: true, expected_version: blend.version }),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) }),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t turn guests on.")),
  });
  if (data.can_create) return <NewLink blend={blend} limits={data.limits} full={data.links.length >= data.limits.max_open_links} />;
  const note = (text: string) => <p className="text-sm text-muted-foreground text-pretty">{text}</p>;
  if (blend.status === "archived" || blend.status === "expired") return note("This Blend has ended, so nobody new can join.");
  if (!data.available) return note("Guests are turned off on this server. An administrator can turn them on in the settings of Sonara Blend.");
  if (blend.type === "duo") return note("A Duo is for two people. Change the Blend’s type to let guests in.");
  if (!blend.access.configure) return note("This Blend doesn’t take guests. Someone who can change its settings can turn them on.");
  return (
    <div className="grid justify-items-start gap-3">
      {note("This Blend doesn’t take guests. When it does, you can make links for people without an account: they choose artists and genres, rate the playlist and vote, and can’t play anything.")}
      <Button variant="outline" disabled={allow.isPending} onClick={() => allow.mutate()}>
        Let guests in
      </Button>
    </div>
  );
}

export function BlendGuests({ blend }: { blend: BlendDetail }) {
  const guests = useQuery({
    queryKey: guestsKey(blend.id),
    queryFn: () => guestsApi.list(blend.id),
    enabled: blend.access.guest_links,
    retry: retryBlends,
  });
  if (!blend.access.guest_links) return null;
  return (
    <section className="grid max-w-2xl gap-4" aria-labelledby="blend-guests" data-testid="blend-guests">
      <div className="grid gap-1">
        <h2 id="blend-guests" className="text-base font-semibold">
          Guests without an account
        </h2>
        {guests.data?.allow_guests && guests.data.available && (
          <p className="text-sm text-muted-foreground">
            {plural(guests.data.guests.length, "guest")} of {guests.data.limits.max_guests}. They count as participants.
          </p>
        )}
      </div>
      {guests.data ? (
        <>
          <Doorway blend={blend} data={guests.data} />
          {(guests.data.allow_guests || guests.data.links.length > 0 || guests.data.guests.length > 0) && <Lists blend={blend} data={guests.data} />}
        </>
      ) : guests.error ? (
        <ErrorState error={guests.error} title="Couldn’t load the guests" onRetry={() => void guests.refetch()} />
      ) : (
        <LoadingRegion label="Loading the guests">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      )}
    </section>
  );
}
