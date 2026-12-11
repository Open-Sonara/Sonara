"use client";

/**
 * Settings → Subsonic apps (Phase 39): what to type into an app that speaks the Subsonic or OpenSubsonic API, and
 * the person's app passwords and Subsonic API keys (created here, each secret shown once; revoked and deleted here).
 * Shown with `subsonic.use`, never to demo guests (the server refuses them as well).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, Copy, FlaskConical, KeyRound, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { copyText } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { subsonicApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { MeSubsonic, SubsonicCredential, SubsonicCredentialKind } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";

/** Live (not revoked) app passwords and API keys one person may have (the server answers 409 beyond it). */
export const CREDENTIAL_LIMIT = 20;
const NAME_MAX = 100;

export const KIND_LABELS: Record<SubsonicCredentialKind, string> = { password: "App password", api_key: "API key" };
const KIND_NOUNS: Record<SubsonicCredentialKind, string> = { password: "app password", api_key: "API key" };

/** The address to type into an app: the server's public address, else this website's own (without a trailing slash). */
export function serverAddress(serverUrl: string | null | undefined, origin: string): string {
  return (serverUrl || origin).replace(/\/+$/, "");
}

export function liveCount(credentials: readonly SubsonicCredential[]): number {
  return credentials.filter((c) => !c.revoked_at).length;
}

/** "last used 5 minutes ago in DSub", "never used". */
export function lastUsedText(credential: Pick<SubsonicCredential, "last_used_at" | "last_client">): string {
  if (!credential.last_used_at) return "never used";
  const when = `last used ${formatRelativeTime(credential.last_used_at)}`;
  return credential.last_client ? `${when} in ${credential.last_client}` : when;
}

// --- copying ------------------------------------------------------------------------------------------------------

/**
 * A value to type into an app, with a copy button. The button says "Copied" for a moment and a polite live region
 * announces it, so screen reader users hear that it worked.
 */
export function CopyField({ label, value, testId, className }: { label: string; value: string; testId?: string; className?: string }) {
  const labelId = useId();
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 2500);
    return () => window.clearTimeout(t);
  }, [copied]);
  return (
    <div role="group" aria-labelledby={labelId} className={cn("grid min-w-0 gap-1.5", className)}>
      <span id={labelId} className="text-sm font-medium">
        {label}
      </span>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <code className="min-w-0 flex-1 basis-48 rounded-lg border bg-background/60 px-3 py-1.5 font-mono text-sm break-all" data-testid={testId}>
          {value}
        </code>
        <Button
          type="button"
          variant="outline"
          onClick={async () => {
            if (await copyText(value)) setCopied(true);
            else toast.error("Couldn’t copy automatically. Select the text and copy it manually.");
          }}
        >
          {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          <span>{copied ? "Copied" : `Copy ${label.toLowerCase()}`}</span>
        </Button>
      </div>
      <span className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {copied ? `${label} copied to the clipboard.` : ""}
      </span>
    </div>
  );
}

// --- creating -----------------------------------------------------------------------------------------------------

function CreateCredentialDialog({ kind, address, username, onClose }: { kind: SubsonicCredentialKind; address: string; username: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  // The secret lives only in this dialog's state: gone once it closes, and never in the query cache.
  const [secret, setSecret] = useState<string | null>(null);
  const noun = KIND_NOUNS[kind];
  const create = useMutation({
    mutationFn: (value: string) => subsonicApi.create({ name: value, kind }),
    gcTime: 0,
    onSuccess: (created) => {
      setSecret(created.secret);
      void queryClient.invalidateQueries({ queryKey: queryKeys.subsonic });
      void queryClient.invalidateQueries({ queryKey: queryKeys.subsonicAdmin });
    },
    onError: (e) => setError(errorMessage(e, `Couldn’t create the ${noun}.`)),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const value = name.trim();
    if (!value) return setError(`Give the ${noun} a name.`);
    if (value.length > NAME_MAX) return setError(`Use at most ${NAME_MAX} characters.`);
    setError(null);
    create.mutate(value);
  };
  return (
    <Dialog open onOpenChange={(open) => !open && !create.isPending && onClose()}>
      <DialogContent
        className="max-h-[92dvh] overflow-y-auto sm:max-w-lg"
        data-testid="subsonic-create-dialog"
        // A click outside shouldn't throw away a secret that is never shown again (Escape and Done still close).
        onInteractOutside={(event) => secret && event.preventDefault()}
      >
        {secret ? (
          <>
            <DialogHeader>
              <DialogTitle>Copy your new {noun}</DialogTitle>
              <DialogDescription>
                This is the only time it’s shown: you won’t see it again. If you lose it, revoke it and make a new one.
              </DialogDescription>
            </DialogHeader>
            <CopyField label={KIND_LABELS[kind]} value={secret} testId="subsonic-secret" />
            <p className="text-sm text-muted-foreground text-pretty">
              {kind === "password" ? (
                <>
                  In the app, connect to <span className="font-medium text-foreground break-all">{address}</span> as{" "}
                  <span className="font-medium text-foreground">{username}</span> with this password.
                </>
              ) : (
                <>
                  In the app, connect to <span className="font-medium text-foreground break-all">{address}</span> and enter this as the API key. No
                  username is needed.
                </>
              )}
            </p>
            <DialogFooter>
              <Button type="button" onClick={onClose}>
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} noValidate className="grid gap-4">
            <DialogHeader>
              <DialogTitle>New {noun}</DialogTitle>
              <DialogDescription>
                {kind === "password"
                  ? "Works in every Subsonic app, together with your username. Sonara makes the password for you."
                  : "Works on its own, without a username, in newer apps that support OpenSubsonic API keys."}
              </DialogDescription>
            </DialogHeader>
            <FormField label="Name" error={error} hint="So you can tell them apart, e.g. the app or the device: “Phone” or “Car”.">
              {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX + 10} autoFocus autoComplete="off" />}
            </FormField>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={onClose} disabled={create.isPending}>
                Cancel
              </Button>
              <Button type="submit" disabled={create.isPending}>
                {create.isPending ? "Creating…" : `Create ${noun}`}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

// --- the list -----------------------------------------------------------------------------------------------------

/** "••••7QX2", read as "ending in 7QX2". */
export function SecretHint({ hint }: { hint: string }) {
  return (
    <code className="font-mono text-xs text-muted-foreground">
      <span className="sr-only">ending in </span>
      <span aria-hidden>••••</span>
      {hint}
    </code>
  );
}

function CredentialRow({ credential, onRevoke, onDelete, deleting }: { credential: SubsonicCredential; onRevoke: () => void; onDelete: () => void; deleting: boolean }) {
  const revoked = Boolean(credential.revoked_at);
  return (
    <li className={cn("grid min-w-0 gap-1.5 rounded-xl border p-3", revoked && "border-dashed")} data-testid="subsonic-credential">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="min-w-0 font-medium break-words">{credential.name}</span>
        <Badge variant="secondary">{KIND_LABELS[credential.kind]}</Badge>
        <SecretHint hint={credential.hint} />
        {revoked && <Badge variant="outline">Revoked</Badge>}
        {revoked ? (
          <Button size="sm" variant="ghost" className="ml-auto text-destructive" onClick={onDelete} disabled={deleting} aria-label={`Delete ${credential.name}`}>
            <Trash2 aria-hidden /> {deleting ? "Deleting…" : "Delete"}
          </Button>
        ) : (
          <Button size="sm" variant="ghost" className="ml-auto text-destructive" onClick={onRevoke} aria-label={`Revoke ${credential.name}`}>
            <Ban aria-hidden /> Revoke
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Created {formatDateTime(credential.created_at)} · {lastUsedText(credential)}
        {credential.revoked_at && ` · revoked ${formatDateTime(credential.revoked_at)}`}
      </p>
    </li>
  );
}

function Credentials({ data, canCreate }: { data: MeSubsonic; canCreate: boolean }) {
  const queryClient = useQueryClient();
  const limitId = useId();
  const [creating, setCreating] = useState<SubsonicCredentialKind | null>(null);
  const [revoking, setRevoking] = useState<SubsonicCredential | null>(null);
  const changed = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.subsonic });
    void queryClient.invalidateQueries({ queryKey: queryKeys.subsonicAdmin });
  };
  const revoke = async (credential: SubsonicCredential) => {
    try {
      await subsonicApi.revoke(credential.id);
      toast.success(`Revoked “${credential.name}”. Apps using it stop working right away.`);
      changed();
    } catch (error) {
      toast.error(errorMessage(error, `Couldn’t revoke the ${KIND_NOUNS[credential.kind]}.`));
      throw error;
    }
  };
  const remove = useMutation({
    mutationFn: (credential: SubsonicCredential) => subsonicApi.revoke(credential.id),
    onSuccess: (_, credential) => {
      toast.success(`Deleted “${credential.name}”.`);
      changed();
    },
    onError: (error, credential) => toast.error(errorMessage(error, `Couldn’t delete the ${KIND_NOUNS[credential.kind]}.`)),
  });
  const items = data.credentials;
  const atLimit = liveCount(items) >= CREDENTIAL_LIMIT;
  const address = serverAddress(data.server_url, typeof window === "undefined" ? "" : window.location.origin);
  return (
    <SettingsSection
      id="subsonic-credentials"
      title="App passwords and API keys"
      description={
        canCreate
          ? "Make one for each app or device. App passwords work in every Subsonic app, with your username; API keys work in newer apps that support OpenSubsonic API keys."
          : "They’re kept while Subsonic apps are turned off and work again when they’re turned back on. You can still revoke them."
      }
    >
      <div className="grid gap-3" data-testid="subsonic-credentials">
        {items.length === 0 ? (
          <p className="text-sm text-muted-foreground">No app passwords or API keys yet.</p>
        ) : (
          <ul className="grid gap-2" aria-label="Your app passwords and API keys">
            {items.map((c) => (
              <CredentialRow
                key={c.id}
                credential={c}
                onRevoke={() => setRevoking(c)}
                onDelete={() => remove.mutate(c)}
                deleting={remove.isPending && remove.variables?.id === c.id}
              />
            ))}
          </ul>
        )}
        {canCreate && (
          <>
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => setCreating("password")} disabled={atLimit} aria-describedby={atLimit ? limitId : undefined}>
                <Plus aria-hidden /> New app password
              </Button>
              <Button variant="outline" onClick={() => setCreating("api_key")} disabled={atLimit} aria-describedby={atLimit ? limitId : undefined}>
                <KeyRound aria-hidden /> New API key
              </Button>
            </div>
            {atLimit && (
              <p id={limitId} className="text-sm text-muted-foreground" data-testid="subsonic-limit">
                You have {CREDENTIAL_LIMIT} app passwords and API keys, the most you can have. Revoke one to make another.
              </p>
            )}
          </>
        )}
        <p className="text-xs text-muted-foreground text-pretty">
          Changing your Sonara password doesn’t revoke app passwords. Revoke the ones you no longer use.
        </p>
      </div>
      {creating && <CreateCredentialDialog kind={creating} address={address} username={data.username} onClose={() => setCreating(null)} />}
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={`Revoke “${revoking?.name ?? ""}”?`}
        description={
          revoking?.kind === "api_key"
            ? "Apps using this API key are told it’s invalid from now on. This can’t be undone; make a new one if you need it again."
            : "Apps using this app password get “wrong username or password” from now on. This can’t be undone; make a new one if you need it again."
        }
        confirmLabel={`Revoke ${revoking ? KIND_NOUNS[revoking.kind] : ""}`.trim()}
        destructive
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
    </SettingsSection>
  );
}

// --- the page -----------------------------------------------------------------------------------------------------

function ConnectDetails({ data }: { data: MeSubsonic }) {
  const address = serverAddress(data.server_url, typeof window === "undefined" ? "" : window.location.origin);
  return (
    <SettingsSection
      id="subsonic-connect"
      title="Connect an app"
      description="In the app, add a server with this address and username. For the password, use an app password from below; apps that support API keys can use an API key instead."
    >
      <div className="grid gap-4 sm:grid-cols-2" data-testid="subsonic-connect">
        <CopyField label="Server address" value={address} testId="subsonic-server-address" />
        <CopyField label="Username" value={data.username} testId="subsonic-username" />
      </div>
      {!data.token_auth && (
        <p className="text-sm text-muted-foreground text-pretty" data-testid="subsonic-no-token">
          This server doesn’t accept the older token sign-in, so apps that can only sign in that way can’t connect. Apps that send the app password as it
          is, or use an API key, work.
        </p>
      )}
    </SettingsSection>
  );
}

function TurnedOff() {
  const canConfigure = hasPermission(useCurrentUser(), "system.manage");
  return (
    <p role="status" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty" data-testid="subsonic-off">
      Subsonic apps are turned off on this server, so apps can’t connect.{" "}
      {canConfigure ? (
        <>
          You can turn them on in{" "}
          <Link href="/settings/server?tab=subsonic" className="font-medium text-brand-text underline-offset-4 hover:underline">
            Server settings → Subsonic apps
          </Link>
          .
        </>
      ) : (
        "Ask your administrator if you’d like them turned on."
      )}
    </p>
  );
}

function SubsonicContent() {
  const mine = useQuery({ queryKey: queryKeys.subsonic, queryFn: subsonicApi.mine });
  if (mine.isPending) {
    return (
      <div className="grid gap-5" aria-hidden>
        <Skeleton className="h-36" />
        <Skeleton className="h-48" />
      </div>
    );
  }
  if (mine.isError) return <ErrorState error={mine.error} title="Couldn’t load your Subsonic apps" onRetry={() => void mine.refetch()} />;
  const data = mine.data;
  if (!data.enabled) {
    return (
      <>
        <TurnedOff />
        {data.credentials.length > 0 && <Credentials data={data} canCreate={false} />}
      </>
    );
  }
  return (
    <>
      <ConnectDetails data={data} />
      <Credentials data={data} canCreate />
    </>
  );
}

export function SubsonicSettingsPage() {
  const user = useCurrentUser();
  const demo = useGuestDemo();
  return (
    <div className="grid gap-5">
      <PageIntro
        title="Subsonic apps"
        description="Play your library in apps made for Subsonic, Airsonic and Navidrome, on your phone, computer or in the car. Each app signs in with an app password or API key you make here, never your Sonara password, so you can revoke one app without affecting the others."
      />
      {demo ? (
        <EmptyState icon={FlaskConical} title="Not available in the demo" description="Subsonic apps need app passwords, which demo guests can’t create." />
      ) : !hasPermission(user, "subsonic.use") ? (
        <EmptyState
          icon={KeyRound}
          title="Your account can’t use Subsonic apps"
          description="Ask an administrator to give your role the “Use Subsonic apps” permission."
        />
      ) : (
        <SubsonicContent />
      )}
    </div>
  );
}
