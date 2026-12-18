"use client";

/** Connecting an account: a token for ListenBrainz and compatible servers, Last.fm's own page for Last.fm. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { serviceKeysHref } from "@/lib/integrations/service-keys";
import {
  fieldMessage,
  LISTENBRAINZ_TOKEN_URL,
  scrobblingApi,
  scrobblingKeys,
  unavailableText,
  type ScrobbleService,
  type ScrobbleServiceId,
} from "@/lib/scrobbling/scrobbling";
import type { FieldErrors } from "@/lib/utils/validation";

/** Sends the browser to Last.fm's page, which sends it back here. */
export function useConnectLastfm() {
  return useMutation({
    mutationFn: scrobblingApi.authorizeLastfm,
    onSuccess: ({ authorize_url }) => window.location.assign(authorize_url),
    onError: (error) => toast.error(fieldMessage(error, "lastfm", "Couldn’t start the Last.fm sign-in.")),
  });
}

/** `address` null: ListenBrainz itself; otherwise a server of one's own, "" when its address isn't known yet. */
export function TokenDialog({
  address: initial,
  onClose,
  onCloseAutoFocus,
}: {
  address: string | null;
  onClose: () => void;
  onCloseAutoFocus: (event: Event) => void;
}) {
  const queryClient = useQueryClient();
  const custom = initial !== null;
  const [address, setAddress] = useState(initial ?? "");
  const [token, setToken] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const connect = useMutation({
    mutationFn: (body: { token: string; address?: string }) => scrobblingApi.connectListenBrainz(body),
    gcTime: 0, // the token isn't kept in the page's memory afterwards
    onSuccess: (account) => {
      toast.success(`Connected ${account.external_user} on ${account.name}`);
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
      onClose();
    },
    onError: (error) => {
      const shown: FieldErrors = {};
      for (const name of custom ? ["token", "address"] : ["token"]) {
        if (isApiError(error) && error.fieldErrors[name]) shown[name] = fieldMessage(error, name, "");
      }
      setErrors(shown);
      setFailure(Object.keys(shown).length > 0 ? null : errorMessage(error, "Couldn’t connect the account."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const problems: FieldErrors = {};
    if (custom && !/^https?:\/\/\S+$/i.test(address.trim())) problems.address = "Enter the full address, starting with https:// or http://.";
    if (token.trim() === "") problems.token = "Paste the token.";
    setErrors(problems);
    setFailure(null);
    if (Object.keys(problems).length > 0) return;
    connect.mutate(custom ? { token: token.trim(), address: address.trim() } : { token: token.trim() });
  };
  return (
    <Dialog open onOpenChange={(open) => !open && !connect.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="scrobble-connect-dialog" onCloseAutoFocus={onCloseAutoFocus}>
        <form onSubmit={submit} noValidate className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{custom ? "Connect your own server" : "Connect ListenBrainz"}</DialogTitle>
            <DialogDescription>
              {custom
                ? "A server that takes plays the way ListenBrainz does, such as Maloja or your own ListenBrainz. Sonara checks the token there before it saves it."
                : "Copy your user token from your ListenBrainz settings. Sonara checks it there before it saves it."}
            </DialogDescription>
          </DialogHeader>
          {failure && <FormAlert>{failure}</FormAlert>}
          {custom && (
            <FormField
              label="Address"
              error={errors.address}
              hint={
                <>
                  The address its documentation gives for ListenBrainz clients. For Maloja it ends in{" "}
                  <code className="font-mono">/apis/listenbrainz</code>.
                </>
              }
            >
              {(control) => (
                <Input
                  {...control}
                  className="font-mono"
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                  placeholder="https://maloja.example.com/apis/listenbrainz"
                  inputMode="url"
                  maxLength={500}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                />
              )}
            </FormField>
          )}
          <FormField
            label={custom ? "Token or API key" : "User token"}
            error={errors.token}
            hint={
              custom ? undefined : (
                <a
                  href={LISTENBRAINZ_TOKEN_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-medium text-brand-text underline-offset-4 hover:underline"
                >
                  Open your ListenBrainz settings <ExternalLink className="size-3.5" aria-hidden />
                  <span className="sr-only">(new tab)</span>
                </a>
              )
            }
          >
            {(control) => (
              <Input
                {...control}
                type="password"
                className="font-mono"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                maxLength={500}
                // A browser's saved password must never be filled in here.
                autoComplete="new-password"
                data-1p-ignore
                data-lpignore="true"
                autoCapitalize="none"
                spellCheck={false}
              />
            )}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={connect.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={connect.isPending}>
              {connect.isPending ? "Checking…" : "Connect"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const TEXT: Record<ScrobbleServiceId, { description: string; action: string }> = {
  listenbrainz: {
    description: "The open listening history of the MetaBrainz Foundation, who also run MusicBrainz. What you listened to is public there.",
    action: "Connect ListenBrainz",
  },
  custom: { description: "Maloja, your own ListenBrainz, or another server that takes plays the same way.", action: "Connect your own server" },
  lastfm: {
    description: "You sign in on Last.fm’s own page and allow access there. Your settings there decide who sees your plays.",
    action: "Connect Last.fm",
  },
};

export function ConnectList({
  services,
  isAdmin,
  full,
  onToken,
}: {
  services: ScrobbleService[];
  isAdmin: boolean;
  /** No more accounts can be added. */
  full: boolean;
  onToken: (custom: boolean) => void;
}) {
  const lastfm = useConnectLastfm();
  const leaving = lastfm.isPending || lastfm.isSuccess; // the browser is on its way to Last.fm
  return (
    <ul className="grid gap-2" aria-label="Services" data-testid="scrobble-services">
      {services.map((service) => {
        const reason = unavailableText(service, isAdmin);
        const isLastfm = service.id === "lastfm";
        return (
          <li
            key={service.id}
            className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-xl border p-4"
            data-testid={`scrobble-service-${service.id}`}
          >
            <div className="grid min-w-0 flex-1 basis-60 gap-0.5">
              <h3 className="text-sm font-medium">{service.name}</h3>
              <p className="text-[0.8rem] text-pretty text-muted-foreground">{TEXT[service.id].description}</p>
              {reason && (
                <p className="text-[0.8rem] text-pretty" data-testid="scrobble-unavailable">
                  {reason}{" "}
                  {service.reason === "no_server_key" && isAdmin && (
                    <Link href={serviceKeysHref("lastfm")} className="font-medium text-brand-text underline underline-offset-4">
                      Add them
                    </Link>
                  )}
                </p>
              )}
            </div>
            {service.available && (
              <Button
                size="sm"
                variant="outline"
                disabled={full || (isLastfm && leaving)}
                onClick={() => (isLastfm ? lastfm.mutate() : onToken(service.id === "custom"))}
              >
                {isLastfm && leaving ? "Opening Last.fm…" : TEXT[service.id].action}
              </Button>
            )}
          </li>
        );
      })}
    </ul>
  );
}
