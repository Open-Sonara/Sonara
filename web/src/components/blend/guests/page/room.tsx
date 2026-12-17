"use client";

/** Sonara Blend (Phase 42), guests (BQ): a Blend for someone who takes part without an account. */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { isApiError } from "@/lib/api/errors";
import { accessClosed, accessEnded, guestApi, guestKeys, retryGuest, type GuestMe } from "@/lib/blend/guest-client";
import { guestSessions, type GuestSession } from "@/lib/blend/guest-session";
import { formatDateTime } from "@/lib/utils/format";
import { LeaveButton } from "./leave";
import { GuestMusicTab, draftOf, sameDraft, type MusicDraft } from "./music";
import { GuestCover, GuestFrame, GuestTitle } from "./parts";
import { GuestPlaylistTab } from "./playlist";
import { GuestPrivacyTab } from "./privacy";
import { GuestVotesTab } from "./votes";

/** How often the page asks whether something changed (there is no live connection without an account). */
const ASK_EVERY = 30_000;

function Closed({ session, error, focus, onRetry, onGone }: { session: GuestSession; error: unknown; focus: boolean; onRetry: () => void; onGone: (how: "left" | "ended") => void }) {
  const maintenance = isApiError(error) && error.status === 503;
  return (
    <>
      <GuestTitle focus={focus}>{session.name}</GuestTitle>
      <ErrorState error={error} title="This Blend can’t be opened now" onRetry={onRetry} />
      {!maintenance && (
        <div className="grid justify-items-start gap-3">
          <p className="text-sm text-muted-foreground text-pretty">What you entered is kept until {formatDateTime(session.until)}. You can have it deleted now.</p>
          <LeaveButton session={session} onGone={onGone} />
        </div>
      )}
    </>
  );
}

export function GuestRoom({
  session,
  focus,
  others,
  onGone,
}: {
  session: GuestSession;
  focus: boolean;
  /** Back to the other Blends, if this browser is in more than one. */
  others?: () => void;
  onGone: (how: "left" | "ended") => void;
}) {
  const { ref, token } = session;
  const me = useQuery({
    queryKey: guestKeys.me(ref),
    queryFn: ({ signal }) => guestApi.me(token, signal),
    refetchInterval: ASK_EVERY,
    retry: retryGuest,
  });
  const ended = accessEnded(me.error);
  useEffect(() => {
    if (ended) onGone("ended");
  }, [ended, onGone]);
  const name = me.data?.blend.name;
  const until = me.data?.until;
  useEffect(() => {
    if (name && until && (name !== session.name || until !== session.until)) guestSessions.save({ ...session, name, until });
  }, [name, until, session]);

  const body = () => {
    if (accessClosed(me.error)) return <Closed session={session} error={me.error} focus={focus} onRetry={() => void me.refetch()} onGone={onGone} />;
    if (me.data) return <Open session={session} me={me.data} focus={focus} onGone={onGone} />;
    if (me.error && !ended)
      return (
        <>
          <GuestTitle focus={focus}>{session.name}</GuestTitle>
          <ErrorState error={me.error} onRetry={() => void me.refetch()} />
        </>
      );
    return (
      <LoadingRegion label="Loading the Blend">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  };
  return (
    <GuestFrame>
      {others && (
        <Button variant="link" className="h-6 justify-self-start px-0" onClick={others}>
          Your other Blends
        </Button>
      )}
      {body()}
    </GuestFrame>
  );
}

function Open({ session, me, focus, onGone }: { session: GuestSession; me: GuestMe; focus: boolean; onGone: (how: "left" | "ended") => void }) {
  const { music } = me;
  const [tab, setTab] = useState(() => (music.artists.length || music.genres.length || music.list_tracks || music.profile ? "playlist" : "music"));
  // Kept here, so looking at the playlist in between doesn't lose what wasn't saved yet.
  const [edited, setEdited] = useState<MusicDraft | null>(null);
  const saved = draftOf(music);
  const draft = edited && !sameDraft(edited, saved) ? edited : null;
  return (
    <>
      <header className="flex items-center gap-4">
        <GuestCover cover={me.blend.cover} className="size-16 sm:size-20" />
        <div className="grid min-w-0 gap-1">
          <GuestTitle focus={focus}>{me.blend.name}</GuestTitle>
          <p className="text-sm text-muted-foreground text-pretty">
            {me.choices.anonymous ? "You’re in anonymously" : `You’re in as ${me.name}`}, until {formatDateTime(me.until)}.
          </p>
        </div>
      </header>
      <Tabs value={tab} onValueChange={setTab} className="gap-5">
        <TabsList className="w-full">
          <TabsTrigger value="music">Your music</TabsTrigger>
          <TabsTrigger value="playlist">Playlist</TabsTrigger>
          {me.can_vote && <TabsTrigger value="votes">Votes</TabsTrigger>}
          <TabsTrigger value="privacy">Privacy</TabsTrigger>
        </TabsList>
        <TabsContent value="music">
          <GuestMusicTab session={session} me={me} draft={draft ?? saved} changed={draft !== null} onChange={setEdited} />
        </TabsContent>
        <TabsContent value="playlist">
          <GuestPlaylistTab session={session} me={me} />
        </TabsContent>
        {me.can_vote && (
          <TabsContent value="votes">
            <GuestVotesTab session={session} />
          </TabsContent>
        )}
        <TabsContent value="privacy">
          <GuestPrivacyTab session={session} me={me} onGone={onGone} />
        </TabsContent>
      </Tabs>
    </>
  );
}
