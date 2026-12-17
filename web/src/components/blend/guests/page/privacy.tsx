"use client";

/** Sonara Blend (Phase 42), guests (BQ): what a guest decides about themselves, what is kept, and leaving. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { isApiError } from "@/lib/api/errors";
import { guestApi, guestKeys, type GuestMe } from "@/lib/blend/guest-client";
import { guestSessions, type GuestSession } from "@/lib/blend/guest-session";
import { GuestDetailsFields, GuestTerms, sentDetails, type GuestDetails } from "./choices";
import { LeaveButton } from "./leave";
import { Section } from "./parts";
import { useGuestFailure } from "./shared";

export function GuestPrivacyTab({ session, me, onGone }: { session: GuestSession; me: GuestMe; onGone: (how: "left" | "ended") => void }) {
  const queryClient = useQueryClient();
  const failed = useGuestFailure(session);
  const saved: GuestDetails = { name: me.name, ...me.choices };
  const [edited, setEdited] = useState<GuestDetails | null>(null);
  const [missing, setMissing] = useState(false);
  const details = edited ?? saved;
  const sent = sentDetails(details);
  const changed = (["name", "attribution", "compatibility", "anonymous"] as const).some((k) => sent[k] !== sentDetails(saved)[k]);
  const save = useMutation({
    mutationFn: () => {
      const { name, ...choices } = sent;
      return guestApi.update(session.token, choices.anonymous ? choices : { name, ...choices });
    },
    onSuccess: (fresh) => {
      queryClient.setQueryData(guestKeys.me(session.ref), fresh);
      setEdited(null);
    },
    onError: (error) => {
      if (!isApiError(error) || error.status !== 422) failed(error, "Couldn’t save your choices.");
    },
  });
  const nameError = missing && !sent.anonymous && !sent.name ? "Enter a name, or stay anonymous." : isApiError(save.error) ? save.error.fields.name?.[0] : undefined;
  return (
    <div className="grid gap-8">
      <Section title="You in this Blend" description="Changes apply at once, also to what people saw before.">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            setMissing(true);
            if (sent.anonymous || sent.name) save.mutate();
          }}
        >
          <GuestDetailsFields
            value={details}
            error={nameError}
            onChange={(value) => {
              setEdited(value);
              setMissing(false);
              save.reset();
            }}
          />
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" disabled={!changed || save.isPending}>
              {save.isPending ? "Saving…" : "Save"}
            </Button>
            <p role="status" className="text-sm text-muted-foreground">
              {save.isSuccess && !changed ? "Saved." : ""}
            </p>
          </div>
        </form>
      </Section>
      <Section title="This device">
        <SwitchRow
          className="py-0"
          title="Remember me on this device"
          description="Off: you can’t come back after closing this tab."
          control={(props) => <Switch {...props} checked={session.kept} onCheckedChange={(kept) => guestSessions.save({ ...session, kept })} />}
        />
      </Section>
      <Section title="What is kept">
        <GuestTerms until={me.until} />
      </Section>
      <Section title="Leave" description="Everything you gave this Blend is deleted at once. The playlist is made without you from then on.">
        <div>
          <LeaveButton session={session} onGone={onGone} />
        </div>
      </Section>
    </div>
  );
}
