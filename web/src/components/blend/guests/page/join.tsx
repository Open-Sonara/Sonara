"use client";

/** Sonara Blend (Phase 42), guests (BQ): what a link leads to, what is kept and who sees it, and joining. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { guestApi, guestKeys, type GuestInvitation } from "@/lib/blend/guest-client";
import { guestSessions, markOf } from "@/lib/blend/guest-session";
import { formatDateTime } from "@/lib/utils/format";
import { GuestDetailsFields, GuestTerms, sentDetails, type GuestDetails } from "./choices";
import { GuestCover, GuestTitle, Section } from "./parts";

export function GuestJoinForm({
  link,
  invitation,
  focus,
  onReload,
  onJoined,
}: {
  link: string;
  invitation: GuestInvitation;
  focus: boolean;
  onReload: () => unknown;
  onJoined: (ref: string) => void;
}) {
  const queryClient = useQueryClient();
  const [details, setDetails] = useState<GuestDetails>({ name: "", attribution: false, compatibility: false, anonymous: false });
  const [agreed, setAgreed] = useState(false);
  const [remember, setRemember] = useState(false);
  const [missing, setMissing] = useState<{ name?: string; agree?: string }>({});
  const join = useMutation({
    mutationFn: () => {
      const { name, ...choices } = sentDetails(details);
      return guestApi.join({ token: link, name, choices, consent_version: invitation.consent_version });
    },
    onSuccess: ({ token, me }) => {
      const { ref, name } = me.blend;
      queryClient.setQueryData(guestKeys.me(ref), me);
      // Opened first: the page moves on as soon as the Blend is remembered.
      onJoined(ref);
      guestSessions.save({ ref, name, token, until: me.until, mark: markOf(link), kept: remember });
      guestSessions.forgetLink();
    },
    onError: (error) => {
      if (isApiError(error) && ["blend_consent_required", "blend_full"].includes(error.code)) {
        setAgreed(false);
        onReload();
      }
    },
  });
  const nameError = missing.name ?? (isApiError(join.error) ? join.error.fields.name?.[0] : undefined);

  return (
    <>
      <div className="flex items-start gap-4">
        <GuestCover cover={invitation.cover} className="size-20 sm:size-24" />
        <div className="grid min-w-0 gap-1.5">
          <p className="text-sm text-muted-foreground">You’re invited to a Blend</p>
          <GuestTitle focus={focus}>{invitation.name}</GuestTitle>
          <p className="text-sm text-pretty">
            A Blend is a playlist made from the taste of everyone in it. You can take part until {formatDateTime(invitation.until)}, without an account.
          </p>
        </div>
      </div>
      {invitation.full ? (
        <FormAlert>This Blend is full. Ask the person who invited you to make room, then open the link again.</FormAlert>
      ) : (
        <form
          noValidate
          className="grid gap-6"
          onSubmit={(event) => {
            event.preventDefault();
            const gaps = {
              name: details.anonymous || details.name.trim() ? undefined : "Enter a name, or stay anonymous.",
              agree: agreed ? undefined : "Agree first. Nothing is stored unless you do.",
            };
            setMissing(gaps);
            join.reset();
            if (!gaps.name && !gaps.agree) join.mutate();
          }}
        >
          <Section title="What you can do" description="Nothing can be played here: you see titles, artists and covers.">
            <ul className="grid list-disc gap-1.5 pl-5 text-sm text-pretty">
              <li>Choose artists, genres and what you feel like, or bring a list of tracks.</li>
              <li>See the playlist and rate its tracks.</li>
              {invitation.votes && <li>Vote on tracks people suggest.</li>}
            </ul>
          </Section>
          <Section title="What is kept">
            <GuestTerms until={invitation.until} />
          </Section>
          <Section title="You in this Blend">
            <GuestDetailsFields value={details} onChange={setDetails} error={nameError} asked={invitation.asked} />
          </Section>
          <div className="grid gap-3">
            <div className="grid gap-1">
              <Label className="flex items-start gap-3 text-sm leading-snug font-normal">
                <Checkbox
                  className="mt-0.5"
                  checked={agreed}
                  onCheckedChange={(on) => setAgreed(on === true)}
                  aria-invalid={missing.agree && !agreed ? true : undefined}
                  aria-describedby={missing.agree && !agreed ? "guest-agree-error" : undefined}
                />
                I agree that what I enter is kept and used for this Blend as described here.
              </Label>
              {missing.agree && !agreed && (
                <p id="guest-agree-error" role="alert" className="pl-7 text-[0.8rem] text-destructive">
                  {missing.agree}
                </p>
              )}
            </div>
            <Label className="flex items-start gap-3 text-sm leading-snug font-normal">
              <Checkbox className="mt-0.5" checked={remember} onCheckedChange={(on) => setRemember(on === true)} />
              Remember me on this device. Without this, you can’t come back after closing this tab.
            </Label>
          </div>
          {join.error && !nameError && <FormAlert>{errorMessage(join.error, "Couldn’t join the Blend.")}</FormAlert>}
          <Button type="submit" size="lg" disabled={join.isPending} className="sm:justify-self-start">
            {join.isPending ? "Joining…" : "Join the Blend"}
          </Button>
        </form>
      )}
    </>
  );
}
