"use client";

import { useMutation, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { ChevronDown, Plug, Unplug } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { DemoAware } from "@/components/demo/demo-reason";
import { SettingsSection } from "@/components/settings/settings-section";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { spotifyApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { SpotifyStatus } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { spotifyAccountState, spotifyErrorMessage, validateCallbackAddress } from "@/lib/integrations/spotify";
import { cn } from "@/lib/utils";
import { SpotifyPlaylists } from "./spotify-playlists";

function useConnect() {
  return useMutation({
    mutationFn: spotifyApi.authorize,
    onSuccess: ({ authorize_url }) => {
      // Spotify's sign-in page; it redirects back to /settings/integrations.
      if (/^https:\/\//i.test(authorize_url)) window.location.assign(authorize_url);
      else toast.error("The server returned an unexpected Spotify sign-in address.");
    },
    onError: (error) => toast.error(spotifyErrorMessage(error, "Couldn’t start the Spotify sign-in.")),
  });
}

/** Fallback for when the browser can't open the redirect address (e.g. a loopback URI from another device). */
function PasteCallback({ redirectUri }: { redirectUri: string | null }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const complete = useMutation({
    mutationFn: () => spotifyApi.complete(address.trim()),
    onSuccess: (status) => {
      queryClient.setQueryData(queryKeys.spotifyStatus, status);
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyPlaylists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
      toast.success("Spotify connected");
      setAddress("");
      setOpen(false);
    },
    onError: (err) => setError(spotifyErrorMessage(err, "Couldn’t finish connecting Spotify.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const problem = validateCallbackAddress(address);
    setError(problem);
    if (!problem) complete.mutate();
  };
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="grid gap-3">
      <CollapsibleTrigger asChild>
        <button
          type="button"
          className="inline-flex w-fit items-start gap-1 rounded-sm text-left text-sm text-muted-foreground underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChevronDown className={cn("mt-0.5 size-4 shrink-0 transition-transform duration-150", open && "rotate-180")} aria-hidden />
          Spotify sent you to a page that didn’t load?
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <form noValidate onSubmit={submit} className="grid gap-3 rounded-xl border bg-background/40 p-3">
          <p className="text-sm text-muted-foreground">
            After you approve, Spotify sends the browser to{" "}
            {redirectUri ? <code className="break-all text-foreground">{redirectUri}</code> : "the redirect address"}. If that address can’t open
            here (for example a 127.0.0.1 address while you use Sonara from another device), copy the full address of the page that failed to load
            from the address bar and paste it below. It works for 10 minutes after you click Connect.
          </p>
          <FormField label="Address of the page that didn’t load" error={error}>
            {(control) => (
              <Input
                {...control}
                className="font-mono"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="http://127.0.0.1:8080/api/v1/integrations/spotify/callback?code=…&state=…"
                inputMode="url"
                autoComplete="off"
                spellCheck={false}
              />
            )}
          </FormField>
          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={complete.isPending}>
              {complete.isPending ? "Connecting…" : "Finish connecting"}
            </Button>
          </div>
        </form>
      </CollapsibleContent>
    </Collapsible>
  );
}

function ConnectActions({ status, label }: { status: SpotifyStatus; label: string }) {
  const connect = useConnect();
  const demo = useDemoRestriction("account");
  return (
    <div className="grid gap-4">
      <div>
        <DemoAware feature="account">
          {(d) => (
            <Button type="button" onClick={() => connect.mutate()} disabled={connect.isPending || connect.isSuccess || d.disabled} aria-describedby={d["aria-describedby"]}>
              <Plug aria-hidden /> {connect.isPending || connect.isSuccess ? "Opening Spotify…" : label}
            </Button>
          )}
        </DemoAware>
      </div>
      {!demo && <PasteCallback redirectUri={status.redirect_uri} />}
    </div>
  );
}

function DisconnectButton({ name }: { name: string }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setConfirming(true)}>
        <Unplug aria-hidden /> Disconnect
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Disconnect Spotify?"
        description={`Sonara forgets the sign-in for ${name}. Spotify subscriptions stop syncing until you reconnect; imported playlists and downloaded music stay.`}
        confirmLabel="Disconnect"
        destructive
        onConfirm={async () => {
          try {
            await spotifyApi.disconnect();
          } catch (error) {
            toast.error(spotifyErrorMessage(error, "Couldn’t disconnect Spotify."));
            throw error;
          }
          queryClient.removeQueries({ queryKey: queryKeys.spotifyPlaylists });
          await queryClient.invalidateQueries({ queryKey: queryKeys.spotifyStatus });
          void queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
          toast.success("Spotify disconnected");
        }}
      />
    </>
  );
}

/** Every user: their own Spotify connection and playlists. */
export function SpotifyAccountCard({
  status,
  callbackError,
  isAdmin,
}: {
  status: UseQueryResult<SpotifyStatus>;
  callbackError: string | null;
  isAdmin: boolean;
}) {
  const user = useCurrentUser();
  const canImport = hasPermission(user, "imports.create");

  let body;
  if (status.isPending) {
    body = <Skeleton className="h-24" />;
  } else if (status.isError) {
    body = <ErrorState error={status.error} title="Couldn’t load your Spotify connection" onRetry={() => void status.refetch()} />;
  } else {
    const data = status.data;
    const state = spotifyAccountState(data);
    const name = data.account?.display_name || data.account?.external_user_id || "your Spotify account";
    if (state === "not_configured") {
      body = (
        <p className="text-sm text-muted-foreground" data-testid="spotify-account-state">
          {isAdmin
            ? "Spotify isn’t set up yet. Create the Spotify app and save its client ID in the section above; then you can connect here."
            : "Spotify isn’t set up on this server yet. An administrator needs to create a Spotify app and add its client ID in Settings → Integrations."}
        </p>
      );
    } else if (state === "connected") {
      body = (
        <div className="grid gap-5">
          <div className="flex flex-wrap items-center justify-between gap-3" data-testid="spotify-account-state">
            <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
              <Badge>Connected</Badge>
              <span className="min-w-0 truncate">
                Signed in as <span className="font-medium">{name}</span>
              </span>
            </div>
            <DisconnectButton name={name} />
          </div>
          {canImport ? (
            <section className="grid gap-3" aria-labelledby="spotify-playlists-title">
              <h3 id="spotify-playlists-title" className="text-sm font-medium">
                Your playlists
              </h3>
              <SpotifyPlaylists />
            </section>
          ) : (
            <p className="text-sm text-muted-foreground">Your role can’t import playlists, so Sonara doesn’t read them.</p>
          )}
        </div>
      );
    } else if (!canImport) {
      body = (
        <p className="text-sm text-muted-foreground" data-testid="spotify-account-state">
          Connecting Spotify is for importing playlists, which your role doesn’t allow. Ask an administrator if you need it.
        </p>
      );
    } else if (state === "error") {
      body = (
        <div className="grid gap-4" data-testid="spotify-account-state">
          <FormAlert>
            The connection to {name} stopped working
            {data.account?.last_error ? `: ${data.account.last_error}` : "."} Reconnect to keep importing and syncing.
          </FormAlert>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <ConnectActions status={data} label="Reconnect Spotify" />
            <DisconnectButton name={name} />
          </div>
        </div>
      );
    } else {
      body = (
        <div className="grid gap-4" data-testid="spotify-account-state">
          <p className="text-sm text-muted-foreground">
            Connect your Spotify account to import or monitor playlists you own or collaborate on. You’ll sign in on Spotify and come back here.
            Sonara asks only to read your playlists.
          </p>
          <ConnectActions status={data} label="Connect Spotify" />
        </div>
      );
    }
  }

  return (
    <SettingsSection
      id="spotify-account"
      title="Your Spotify account"
      description="Metadata only: Sonara reads playlist names and tracks. Missing songs are found on YouTube, under the authorized-source rules."
    >
      {callbackError && <FormAlert>Spotify didn’t connect: {callbackError}</FormAlert>}
      {body}
    </SettingsSection>
  );
}
