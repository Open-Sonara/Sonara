"use client";

/**
 * Sonara Blend (Phase 42), W1: `/blends/invitations`, invitations addressed to you, and `/blends/join/[token]`, a link.
 * Opening one (`?blend=<id>` here) shows what joining would share before anything is sent. Being invited and looking
 * share nothing. A link that ran out, was used up, was taken back or was for another Blend gets one answer, as the
 * server gives one.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { MailOpen, Unlink } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Person } from "@/components/blend/shared/person";
import { BlendCover, BlendsOff } from "@/components/blend/blend-parts";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { blendsOff, retryBlends } from "@/lib/blend/api";
import { BLENDS_HOME } from "@/lib/blend/nav";
import { INVITATION_INVALID, type InvitedBlend, joinProblem, type MyInvitation, peopleApi, peopleKeys } from "@/lib/blend/people";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDateTime } from "@/lib/utils/format";
import { JoinFlow } from "./join";

const UUID = /^[0-9a-f-]{36}$/i;

/** One invitation in the list (also the start of the Blend list). */
export function InvitationRow({ invitation, blend, href }: { invitation: MyInvitation; blend: InvitedBlend; href: string }) {
  const options = useBlendOptions().data;
  const type = labelOf(options?.types, blend.type);
  const role = labelOf(options?.roles, invitation.role);
  return (
    <li className="flex flex-wrap items-center gap-3 px-3 py-3 sm:px-4" data-testid="blend-invitation">
      <BlendCover blend={{ artwork_url: blend.artwork_url, cover_urls: [] }} className="size-12" />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p className="truncate font-medium">{blend.name}</p>
        <p className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
          {invitation.from && (
            <>
              <Person person={invitation.from} /> <span>invites you</span>
            </>
          )}
          {role && <span>as {role.toLowerCase()}</span>}
          {type && <span>· {type}</span>}
          <span>· until {formatDateTime(invitation.expires_at)}</span>
        </p>
      </div>
      <Button asChild size="sm">
        <Link href={href}>Look and decide</Link>
      </Button>
    </li>
  );
}

function Invitation({ id }: { id: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: peopleKeys.consent(id), queryFn: () => peopleApi.consent(id), retry: retryBlends, staleTime: Infinity });
  const back = (
    <Button type="button" variant="ghost" onClick={() => router.push(pathname)}>
      Not now
    </Button>
  );
  if (query.isPending)
    return (
      <LoadingRegion label="Loading the invitation">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (query.isError) {
    if (blendsOff(query.error)) return <BlendsOff />;
    const said = joinProblem(query.error);
    if (said)
      return (
        <EmptyState
          icon={Unlink}
          title="This invitation isn’t open"
          description={said}
          action={
            <Button asChild variant="outline">
              <Link href={pathname}>Your invitations</Link>
            </Button>
          }
        />
      );
    return <ErrorState error={query.error} title="Couldn’t load the invitation" onRetry={() => void query.refetch()} />;
  }
  return (
    <JoinFlow
      offer={query.data}
      reload={async () => (await query.refetch()).data}
      onDeclined={() => {
        void queryClient.removeQueries({ queryKey: peopleKeys.consent(id) });
        router.push(pathname);
      }}
      cancel={back}
    />
  );
}

export function InvitationsPage() {
  const params = useSearchParams();
  const pathname = usePathname();
  const open = params.get("blend");
  const list = useQuery({ queryKey: peopleKeys.mine, queryFn: peopleApi.mine, retry: retryBlends });
  if (open && UUID.test(open)) return <Invitation id={open} />;
  if (list.isPending)
    return (
      <LoadingRegion label="Loading your invitations">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (blendsOff(list.error)) return <BlendsOff />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load your invitations" onRetry={() => void list.refetch()} />;
  const items = list.data.items;
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="blend-invitations-title" data-testid="blend-invitations">
      <div className="grid gap-1">
        <h2 id="blend-invitations-title" className="text-lg font-semibold tracking-tight">
          Invitations
        </h2>
        <p className="text-sm text-muted-foreground">Looking at an invitation shares nothing. Nothing about you is used before you join, and then only what you allow.</p>
      </div>
      {items.length === 0 ? (
        <EmptyState icon={MailOpen} title="No invitations waiting" description="When somebody invites you to a Blend, it’s here. A link someone sent you opens its own page." />
      ) : (
        <ul className="divide-y rounded-xl border">
          {items.map(({ invitation, blend }) => (
            <InvitationRow key={blend.id} invitation={invitation} blend={blend} href={`${pathname}?blend=${blend.id}`} />
          ))}
        </ul>
      )}
    </section>
  );
}

export function JoinPage({ token }: { token: string }) {
  const query = useQuery({ queryKey: peopleKeys.offer(token), queryFn: () => peopleApi.byToken(token), retry: retryBlends, staleTime: Infinity });
  if (query.isPending)
    return (
      <LoadingRegion label="Loading the invitation">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (query.isError) {
    if (blendsOff(query.error)) return <BlendsOff />;
    if (isApiError(query.error) && (query.error.status === 404 || query.error.status === 403)) {
      return (
        <EmptyState
          icon={Unlink}
          title="This link doesn’t work"
          description={joinProblem(query.error) ?? INVITATION_INVALID}
          action={
            <Button asChild variant="outline">
              <Link href={BLENDS_HOME}>Your Blends</Link>
            </Button>
          }
          className="mt-2"
        />
      );
    }
    return <ErrorState error={query.error} title="Couldn’t open the link" onRetry={() => void query.refetch()} />;
  }
  return (
    <section className="grid min-w-0 gap-3" aria-label="Invitation" data-testid="blend-join-page">
      <JoinFlow
        offer={query.data}
        token={token}
        reload={async () => (await query.refetch()).data}
        cancel={
          <Button asChild variant="ghost">
            <Link href={BLENDS_HOME}>Not now</Link>
          </Button>
        }
      />
    </section>
  );
}
