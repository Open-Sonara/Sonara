"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ExternalLink, FileDown, ListMusic, Plug, RefreshCw, Unplug } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { DemoAware } from "@/components/demo/demo-reason";
import { ServiceKeys } from "@/components/settings/service-keys";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { servicesApi, tidalApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { IntegrationSettings, TidalPlaylist, TidalStatus } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { listedPlaylists } from "@/lib/integrations/in-sonara";
import { TIDAL_CALLBACK_PATH, TIDAL_NOT_SET_UP, tidalAccountState, tidalErrorMessage, tidalPlaylistMeta, validateTidalCallback, validateTidalRedirect } from "@/lib/integrations/tidal";
import { linkError } from "@/lib/services/services";
import { cn } from "@/lib/utils";
import type { FieldErrors } from "@/lib/utils/validation";
import { InSonaraNote, ShowImportedSwitch } from "./in-sonara";

function useRefreshTidal() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.tidalStatus });
    void queryClient.invalidateQueries({ queryKey: queryKeys.tidalPlaylists });
    void queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
  };
}

/** The address the TIDAL app must list, for administrators to register, and an override for it. */
function RedirectAddress({ uri }: { uri: string }) {
  const queryClient = useQueryClient();
  const settings = useSettingsGroup("integrations", (value: IntegrationSettings): FieldErrors => {
    const problem = validateTidalRedirect(value.tidal_redirect_uri ?? "");
    const errors: FieldErrors = {};
    if (problem) errors.tidal_redirect_uri = problem;
    return errors;
  });
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (await settings.save()) void queryClient.invalidateQueries({ queryKey: queryKeys.tidalStatus });
  };
  return (
    <form noValidate onSubmit={(e) => void save(e)} className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="tidal-redirect">
      <div className="grid gap-1.5">
        <p className="text-sm font-medium">Redirect address for the TIDAL app</p>
        <div className="flex min-w-0 items-center gap-2">
          <code className="min-w-0 flex-1 break-all font-mono text-xs">{uri}</code>
          <CopyButton value={uri} label="Copy the redirect address" />
        </div>
        <p className="text-xs text-muted-foreground">
          Add it to your app at developer.tidal.com. By default it is SONARA_PUBLIC_URL followed by {TIDAL_CALLBACK_PATH} when the public address uses https,
          otherwise a 127.0.0.1 address.
        </p>
      </div>
      {settings.value && (
        <>
          <FormField
            label="Redirect address override"
            optional
            error={settings.errors.tidal_redirect_uri}
            hint="Leave empty to use the address above. Set it if Sonara is reached at another address or port. It must start with https:// or be a loopback address (http://127.0.0.1 or http://[::1])."
          >
            {(control) => (
              <Input
                {...control}
                className="font-mono"
                value={settings.value?.tidal_redirect_uri ?? ""}
                onChange={(e) => {
                  const next = e.target.value.trim() ? e.target.value.trim() : null;
                  settings.setDraft((c) => ({ ...c, tidal_redirect_uri: next }));
                }}
                placeholder={`https://music.example.com${TIDAL_CALLBACK_PATH}`}
                inputMode="url"
                autoComplete="off"
                spellCheck={false}
                data-testid="tidal-redirect-override"
              />
            )}
          </FormField>
          <div className="flex justify-end gap-2">
            {settings.dirty && (
              <Button type="button" variant="ghost" size="sm" onClick={settings.reset}>
                Discard changes
              </Button>
            )}
            <Button type="submit" size="sm" disabled={!settings.dirty || settings.saving} data-testid="tidal-redirect-save">
              {settings.saving ? "Saving…" : "Save"}
            </Button>
          </div>
        </>
      )}
    </form>
  );
}


/** Fallback for when the browser can't open the redirect address after signing in on TIDAL. */
function PasteCallback({ redirectUri }: { redirectUri: string }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshTidal();
  const [open, setOpen] = useState(false);
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const complete = useMutation({
    mutationFn: () => tidalApi.complete(address.trim()),
    onSuccess: (status) => {
      queryClient.setQueryData(queryKeys.tidalStatus, status);
      refresh();
      toast.success("TIDAL connected");
      setAddress("");
      setOpen(false);
    },
    onError: (err) => setError(tidalErrorMessage(err, "Couldn’t finish connecting TIDAL.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const problem = validateTidalCallback(address);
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
          TIDAL sent you to a page that didn’t load?
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <form noValidate onSubmit={submit} className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="tidal-paste">
          <p className="text-sm text-muted-foreground">
            After you approve, TIDAL sends the browser to <code className="break-all text-foreground">{redirectUri}</code>. If that address can’t open here, copy
            the full address of the page that failed to load from the address bar and paste it below. It works for 10 minutes after you click Connect.
          </p>
          <FormField label="Address of the page that didn’t load" error={error}>
            {(control) => (
              <Input
                {...control}
                className="font-mono"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder={`${redirectUri}?code=…&state=…`}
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

function ConnectActions({ status, label }: { status: TidalStatus; label: string }) {
  const connect = useMutation({
    mutationFn: tidalApi.authorize,
    onSuccess: ({ authorize_url }) => {
      // TIDAL's sign-in page; it redirects back to /settings/integrations.
      if (/^https:\/\//i.test(authorize_url)) window.location.assign(authorize_url);
      else toast.error("The server returned an unexpected TIDAL sign-in address.");
    },
    onError: (error) => toast.error(tidalErrorMessage(error, "Couldn’t start the TIDAL sign-in.")),
  });
  const demo = useDemoRestriction("account");
  return (
    <div className="grid gap-4">
      <div>
        <DemoAware feature="account">
          {(demo) => (
            <Button type="button" onClick={() => connect.mutate()} disabled={connect.isPending || connect.isSuccess || demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="tidal-connect">
              <Plug aria-hidden /> {connect.isPending || connect.isSuccess ? "Opening TIDAL…" : label}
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
  const refresh = useRefreshTidal();
  const [confirming, setConfirming] = useState(false);
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setConfirming(true)}>
        <Unplug aria-hidden /> Disconnect
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Disconnect TIDAL?"
        description={`Sonara forgets the sign-in for ${name}. Imported playlists and your music stay.`}
        confirmLabel="Disconnect"
        destructive
        onConfirm={async () => {
          try {
            await tidalApi.disconnect();
          } catch (error) {
            toast.error(tidalErrorMessage(error, "Couldn’t disconnect TIDAL."));
            throw error;
          }
          queryClient.removeQueries({ queryKey: queryKeys.tidalPlaylists });
          refresh();
          toast.success("TIDAL disconnected");
        }}
      />
    </>
  );
}

/** "Your TIDAL playlists", private ones included, each imported as a normal playlist import. Imported ones are hidden until shown. */
export function TidalPlaylists() {
  const router = useRouter();
  const queryClient = useQueryClient();
  // Not remembered: each visit lists what's left to import (see SpotifyPlaylists).
  const [showImported, setShowImported] = useState(false);
  const playlists = useQuery({
    queryKey: queryKeys.tidalPlaylists,
    queryFn: async () => {
      try {
        return await tidalApi.playlists();
      } catch (error) {
        // An expired connection flips the account; refresh the card.
        void queryClient.invalidateQueries({ queryKey: queryKeys.tidalStatus });
        throw error;
      }
    },
    retry: false,
  });
  const importPlaylist = useMutation({
    mutationFn: (playlist: TidalPlaylist) => servicesApi.importLink(playlist.url),
    onSuccess: (batch) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
      void queryClient.invalidateQueries({ queryKey: queryKeys.tidalPlaylists });
      toast.success(`Importing “${batch.name}”. Review the matches next.`);
      router.push(`/imports/${batch.batch_id}`);
    },
    onError: (error) => toast.error(linkError(error).message),
  });

  if (playlists.isPending) return <ListSkeleton rows={3} />;
  if (playlists.isError) {
    return <ErrorState error={new Error(tidalErrorMessage(playlists.error, "TIDAL didn’t return your playlists."))} title="Couldn’t load your TIDAL playlists" onRetry={() => void playlists.refetch()} />;
  }
  const items = playlists.data.items;
  if (items.length === 0) return <EmptyState icon={ListMusic} title="No playlists on this TIDAL account" description="Playlists you create on TIDAL appear here." />;
  const { shown, imported } = listedPlaylists(items, showImported);
  // The accessible name starts with what the button shows ("Import again Night Drive").
  const importLabel = (p: TidalPlaylist) => (importPlaylist.isPending && importPlaylist.variables?.id === p.id ? "Importing…" : p.in_sonara ? "Import again" : "Import");
  return (
    <div className="grid min-w-0 gap-3" data-testid="tidal-playlists">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {items.length.toLocaleString("en-US")} playlist{items.length === 1 ? "" : "s"}, private ones included
        </p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {imported > 0 && <ShowImportedSwitch count={imported} checked={showImported} onCheckedChange={setShowImported} />}
          <Button type="button" size="sm" variant="ghost" onClick={() => void playlists.refetch()} disabled={playlists.isFetching}>
            <RefreshCw className={cn(playlists.isFetching && "animate-spin motion-reduce:animate-none")} aria-hidden /> Refresh
          </Button>
        </div>
      </div>
      {shown.length === 0 && (
        <p className="rounded-xl border border-dashed px-3 py-6 text-center text-sm text-muted-foreground" data-testid="tidal-all-imported">
          Every playlist on this account is already imported.
        </p>
      )}
      <ul className="grid gap-2">
        {shown.map((p) => (
          <li key={p.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 px-3 py-2.5" data-testid="tidal-playlist">
            {/* Cover art isn't shown: the gateway's CSP doesn't allow TIDAL's image host. */}
            <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground" aria-hidden>
              <ListMusic className="size-5" />
            </span>
            <div className="grid min-w-0 flex-1 basis-40 gap-0.5">
              <span className="flex min-w-0 items-center gap-1.5">
                <span className="truncate text-sm font-medium" title={p.name}>
                  {p.name}
                </span>
                {p.url && (
                  <a
                    href={p.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="shrink-0 rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                    aria-label={`Open “${p.name}” on TIDAL`}
                  >
                    <ExternalLink className="size-3.5" aria-hidden />
                  </a>
                )}
              </span>
              {tidalPlaylistMeta(p) && <span className="truncate text-xs text-muted-foreground">{tidalPlaylistMeta(p)}</span>}
              {p.in_sonara && <InSonaraNote value={p.in_sonara} />}
            </div>
            <Button type="button" size="sm" variant="outline" disabled={!p.url || importPlaylist.isPending} onClick={() => importPlaylist.mutate(p)} aria-label={`${importLabel(p)} ${p.name}`}>
              <FileDown aria-hidden /> {importLabel(p)}
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Every user: their own TIDAL connection and playlists. Administrators also see the redirect address to register. */
export function TidalAccountCard({ callbackError, isAdmin }: { callbackError: string | null; isAdmin: boolean }) {
  const user = useCurrentUser();
  const canImport = hasPermission(user, "imports.create");
  const status = useQuery({ queryKey: queryKeys.tidalStatus, queryFn: tidalApi.status });

  let body;
  if (status.isPending) {
    body = <Skeleton className="h-24" />;
  } else if (status.isError) {
    body = <ErrorState error={status.error} title="Couldn’t load your TIDAL connection" onRetry={() => void status.refetch()} />;
  } else {
    const data = status.data;
    const state = tidalAccountState(data);
    const name = data.account?.display_name || data.account?.external_user_id || "your TIDAL account";
    if (state === "not_configured") {
      body = (
        <div className="grid gap-3" data-testid="tidal-account-state">
          <p className="text-sm text-muted-foreground text-pretty">{isAdmin ? TIDAL_NOT_SET_UP.admin : TIDAL_NOT_SET_UP.other}</p>
          {isAdmin && <ServiceKeys ids={["tidal"]} />}
        </div>
      );
    } else if (state === "connected") {
      body = (
        <div className="grid gap-5">
          <div className="flex flex-wrap items-center justify-between gap-3" data-testid="tidal-account-state">
            <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
              <Badge>Connected</Badge>
              <span className="min-w-0 truncate">
                Signed in as <span className="font-medium">{name}</span>
              </span>
            </div>
            <DisconnectButton name={name} />
          </div>
          {canImport ? (
            <section className="grid gap-3" aria-labelledby="tidal-playlists-title">
              <h3 id="tidal-playlists-title" className="text-sm font-medium">
                Your TIDAL playlists
              </h3>
              <TidalPlaylists />
            </section>
          ) : (
            <p className="text-sm text-muted-foreground">Your role can’t import playlists, so Sonara doesn’t read them.</p>
          )}
          {isAdmin && <RedirectAddress uri={data.redirect_uri} />}
        </div>
      );
    } else if (!canImport) {
      body = (
        <p className="text-sm text-muted-foreground" data-testid="tidal-account-state">
          Connecting TIDAL is for importing playlists, which your role doesn’t allow. Ask an administrator if you need it.
        </p>
      );
    } else if (state === "expired") {
      body = (
        <div className="grid gap-4" data-testid="tidal-account-state">
          <FormAlert>
            The connection to {name} stopped working{data.account?.last_error ? `: ${data.account.last_error}` : "."} Reconnect to keep importing.
          </FormAlert>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <ConnectActions status={data} label="Reconnect TIDAL" />
            <DisconnectButton name={name} />
          </div>
        </div>
      );
    } else {
      body = (
        <div className="grid gap-4" data-testid="tidal-account-state">
          <p className="text-sm text-muted-foreground text-pretty">
            Connect your TIDAL account to import your own playlists, private ones included. You’ll sign in on TIDAL and come back here. Sonara asks only to read
            your playlists and profile.
          </p>
          <ConnectActions status={data} label="Connect TIDAL" />
          {isAdmin && <RedirectAddress uri={data.redirect_uri} />}
        </div>
      );
    }
  }

  return (
    <SettingsSection
      id="tidal-account"
      title="Your TIDAL account"
      description="Metadata only: Sonara reads playlist names and tracks. TIDAL’s audio is never streamed or downloaded; missing songs are matched against your library."
    >
      {callbackError && <FormAlert>TIDAL didn’t connect: {callbackError}</FormAlert>}
      {body}
      {isAdmin && status.data && <RedirectAddress uri={status.data.redirect_uri} />}
    </SettingsSection>
  );
}
