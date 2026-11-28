"use client";

import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { subscriptionsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { isSpotifyPlaylistLink } from "@/lib/integrations/spotify";
import { validateSubscriptionForm } from "@/lib/subscriptions/format";
import { SubscriptionFields, initialFormState, settingsBody, type SubscriptionFormState } from "./subscription-fields";

export function NewSubscriptionDialog({
  open,
  onOpenChange,
  initialUrl,
  initialName,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Prefills the link (e.g. "Monitor" on a Spotify playlist). */
  initialUrl?: string;
  initialName?: string;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl">
        {open && <NewSubscriptionForm onDone={() => onOpenChange(false)} initialUrl={initialUrl} initialName={initialName} />}
      </DialogContent>
    </Dialog>
  );
}

function NewSubscriptionForm({ onDone, initialUrl, initialName }: { onDone: () => void; initialUrl?: string; initialName?: string }) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const canAcquire = hasPermission(user, "acquisition.request");
  const canAuthorize = hasPermission(user, "acquisition.manage");
  const [state, setState] = useState<SubscriptionFormState>(() => ({
    ...initialFormState(canAcquire),
    url: initialUrl ?? "",
    name: initialName ?? "",
  }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [existingId, setExistingId] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => {
      const body = settingsBody(state, canAcquire);
      // Spotify links have nothing to authorize; the backend rejects authorize_source for them.
      const authorize = canAuthorize && body.acquisition_mode !== "none" && state.authorize_source && !isSpotifyPlaylistLink(state.url);
      return subscriptionsApi.create({ url: state.url.trim(), ...body, ...(authorize ? { authorize_source: true } : {}) });
    },
    onSuccess: (sub) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.acquisitionSources });
      toast.success(`Subscribed to “${sub.name}”. The first sync is running.`);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 409) {
        const id = error.details?.subscription_id;
        setExistingId(typeof id === "string" ? id : null);
        setErrors({ form: error.message || "You already subscribe to this source." });
        return;
      }
      setExistingId(null);
      // Field messages arrive in sentence-fragment form ("connect your Spotify account …").
      if (isApiError(error) && Object.keys(error.fields).length)
        setErrors(Object.fromEntries(Object.entries(error.fieldErrors).map(([field, message]) => [field, message.charAt(0).toUpperCase() + message.slice(1)])));
      else setErrors({ form: errorMessage(error, "Couldn’t create the subscription.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setExistingId(null);
    const next = validateSubscriptionForm(state, { requireUrl: true });
    setErrors(next);
    if (Object.keys(next).length === 0) create.mutate();
  };

  return (
    <form noValidate className="grid gap-5" onSubmit={submit}>
      <DialogHeader>
        <DialogTitle>New subscription</DialogTitle>
        <DialogDescription>
          Follow a YouTube playlist or channel, one of your Spotify playlists, or an RSS or podcast feed. Sonara checks it on your schedule and keeps a playlist that
          mirrors it, matching against your library first.
        </DialogDescription>
      </DialogHeader>
      {errors.form && (
        <FormAlert>
          {errors.form}
          {existingId && (
            <>
              {" "}
              <Link href={`/subscriptions/${existingId}`} className="font-medium underline-offset-4 hover:underline" onClick={onDone}>
                Open the existing subscription
              </Link>
            </>
          )}
        </FormAlert>
      )}
      <SubscriptionFields
        state={state}
        onChange={(patch) => setState((s) => ({ ...s, ...patch }))}
        errors={errors}
        mode="create"
        canAcquire={canAcquire}
        canAuthorize={canAuthorize}
      />
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Subscribing…" : "Subscribe"}
        </Button>
      </DialogFooter>
    </form>
  );
}
