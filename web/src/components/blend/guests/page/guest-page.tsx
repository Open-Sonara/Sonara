"use client";

/**
 * Sonara Blend (Phase 42), guests (BQ): `/blend-guest`. With a link: what it leads to, and joining. Without one: the Blend
 * this browser is in as a guest, or a choice when there are several. Plain links only: leaving this page is a page load,
 * so nothing of the app runs here and nothing of a guest runs in the app.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { guestApi, retryGuest } from "@/lib/blend/guest-client";
import { guestSessions, markOf, useGuestState, type GuestSession } from "@/lib/blend/guest-session";
import { isApiError } from "@/lib/api/errors";
import { formatDate } from "@/lib/utils/format";
import { GuestJoinForm } from "./join";
import { GuestFrame, GuestTitle } from "./parts";
import { GuestRoom } from "./room";

/** How the last Blend ended for this guest, said above whatever comes next. */
export type Farewell = { how: "left" | "ended"; name: string };

function FarewellNote({ farewell }: { farewell: Farewell }) {
  return (
    <Alert role="status" data-testid="guest-farewell">
      <AlertDescription>
        {farewell.how === "left"
          ? `You left “${farewell.name}”. Your name, what you entered and your votes are deleted.`
          : `Your access to “${farewell.name}” has ended, and what you entered there is deleted. Ask the person who invited you if you’d like to come back.`}
      </AlertDescription>
    </Alert>
  );
}

function YourBlends({ sessions, onOpen }: { sessions: readonly GuestSession[]; onOpen: (ref: string) => void }) {
  return (
    <ul className="grid gap-2" aria-label="Your Blends">
      {sessions.map((s) => (
        <li key={s.ref} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3">
          <div className="min-w-0">
            <p className="font-medium break-words">{s.name}</p>
            <p className="text-sm text-muted-foreground">Until {formatDate(s.until)}</p>
          </div>
          <Button variant="outline" onClick={() => onOpen(s.ref)} aria-label={`Open ${s.name}`}>
            Open
          </Button>
        </li>
      ))}
    </ul>
  );
}

function Invitation({
  link,
  sessions,
  focus,
  note,
  onOpen,
  room,
}: {
  link: string;
  sessions: readonly GuestSession[];
  focus: boolean;
  note: ReactNode;
  onOpen: (ref: string) => void;
  room: (session: GuestSession) => ReactNode;
}) {
  // The end of the link is enough to tell links apart here; the link itself stays out of the cache's keys.
  const invitation = useQuery({
    queryKey: ["blend-guest", "invitation", markOf(link)],
    queryFn: ({ signal }) => guestApi.invitation(link, signal),
    retry: retryGuest,
  });
  const known = invitation.data && sessions.find((s) => s.ref === invitation.data.ref);
  if (known) return room(known); // in this Blend already, through another link
  if (invitation.data)
    return (
      <GuestFrame>
        {note}
        <GuestJoinForm link={link} invitation={invitation.data} focus={focus} onReload={() => invitation.refetch()} onJoined={onOpen} />
      </GuestFrame>
    );
  if (invitation.error) {
    const dead = isApiError(invitation.error) && invitation.error.status === 404;
    return (
      <GuestFrame>
        {note}
        <GuestTitle focus={focus}>{dead ? "This link doesn’t work" : "This Blend can’t be opened now"}</GuestTitle>
        <ErrorState error={invitation.error} title={dead ? "Ask for a new link" : "Try again later"} onRetry={dead ? undefined : () => void invitation.refetch()} />
        {sessions.length > 0 && <YourBlends sessions={sessions} onOpen={onOpen} />}
      </GuestFrame>
    );
  }
  return <Loading />;
}

function Loading() {
  return (
    <GuestFrame>
      <LoadingRegion label="Loading the Blend">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    </GuestFrame>
  );
}

export function GuestPage() {
  const state = useGuestState();
  const queryClient = useQueryClient();
  const [opened, setOpened] = useState<string | null>(null);
  const [farewell, setFarewell] = useState<Farewell | null>(null);
  const [moved, setMoved] = useState(false);
  if (!state) return <Loading />;
  const { link, sessions } = state;

  const open = (ref: string) => {
    setOpened(ref);
    setFarewell(null);
    setMoved(true);
  };
  const goodbye = (session: GuestSession, how: Farewell["how"]) => {
    if (how === "left") guestSessions.forgetLink(); // they just left: don't ask them to join again at once
    guestSessions.forget(session.ref);
    queryClient.removeQueries({ queryKey: ["blend-guest", session.ref] });
    setOpened(null);
    setFarewell({ how, name: session.name });
    setMoved(true);
  };
  const room = (session: GuestSession) => (
    <GuestRoom
      key={session.token}
      session={session}
      focus={moved}
      others={sessions.length > 1 ? () => { guestSessions.forgetLink(); setOpened(null); setMoved(true); } : undefined}
      onGone={(how) => goodbye(session, how)}
    />
  );

  const current =
    sessions.find((s) => s.ref === opened) ??
    (link ? sessions.find((s) => s.mark === markOf(link)) : sessions.length === 1 ? sessions[0] : undefined);
  if (current) return room(current);

  const note = farewell && <FarewellNote farewell={farewell} />;
  if (link) return <Invitation key={link} link={link} sessions={sessions} focus={moved} note={note} onOpen={open} room={room} />;
  return (
    <GuestFrame>
      {note}
      <GuestTitle focus={moved}>{sessions.length ? "Your Blends" : "Blend for guests"}</GuestTitle>
      {sessions.length ? (
        <YourBlends sessions={sessions} onOpen={open} />
      ) : (
        <p className="text-sm text-muted-foreground text-pretty">
          Open the link you were given to take part in a Blend without an account. If you joined before without being remembered on this device, ask for a new link.
        </p>
      )}
    </GuestFrame>
  );
}
