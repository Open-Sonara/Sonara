"use client";

/**
 * Settings → Integrations → Scrobbling (Phase 43): your accounts at ListenBrainz, a compatible server or Last.fm, what
 * they get, what wasn't sent, how plays come from there, and for administrators what this server allows. Works with Sonara Insights and Sonara's
 * own history off.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, FlaskConical, KeyRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState, type RefObject } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { focusInstead } from "@/components/blend/people/parts";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useGuestDemo } from "@/lib/auth/use-demo";
import {
  lastfmCallbackResult,
  refetchWhileWaiting,
  SCROBBLING_PATH,
  scrobblingApi,
  scrobblingKeys,
  type ScrobbleAccount,
  type Scrobbling,
} from "@/lib/scrobbling/scrobbling";
import { AccountCard } from "./account-card";
import { ComingBack } from "./coming-back";
import { ConnectList, TokenDialog, useConnectLastfm } from "./connect";
import { ScrobblingServer } from "./server-settings";

/** Handles `?lastfm=connected|error&message=` once, when Last.fm sent the browser back, then strips it. */
function CallbackHandler({ onError }: { onError: (message: string) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const handled = useRef(false);
  useEffect(() => {
    const result = lastfmCallbackResult(params);
    if (!result || handled.current) return;
    handled.current = true;
    if (result.kind === "connected") {
      toast.success("Last.fm connected");
      void queryClient.invalidateQueries({ queryKey: scrobblingKeys.all });
    } else {
      onError(result.message);
    }
    router.replace(SCROBBLING_PATH, { scroll: false });
  }, [params, router, queryClient, onError]);
  return null;
}

function Accounts({
  accounts,
  onReconnect,
  list,
}: {
  accounts: ScrobbleAccount[];
  onReconnect: (account: ScrobbleAccount) => void;
  list: RefObject<HTMLDivElement | null>;
}) {
  return (
    <SettingsSection
      id="scrobble-accounts"
      title="Your accounts"
      description="A play is sent when it ends, if you heard at least half of the track or four minutes of it. When a service can’t be reached, plays wait for up to 14 days."
    >
      <div ref={list} tabIndex={-1} role="group" aria-label="Your scrobbling accounts" className="min-w-0 rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {accounts.length === 0 ? (
          <p className="text-sm text-muted-foreground">No account connected. Nothing you play is sent anywhere.</p>
        ) : (
          <ul className="grid gap-3">
            {accounts.map((account) => (
              <AccountCard key={account.id} account={account} list={list} onReconnect={() => onReconnect(account)} />
            ))}
          </ul>
        )}
      </div>
    </SettingsSection>
  );
}

/** What happens while Sonara keeps no history (the same preference as Insights' "share plays with services"). */
function HistoryOff({ data }: { data: Scrobbling }) {
  const queryClient = useQueryClient();
  const share = useMutation({
    mutationFn: scrobblingApi.shareWhileHistoryOff,
    onSuccess: (saved) => queryClient.setQueryData(scrobblingKeys.overview, saved),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the setting.")),
  });
  return (
    <SettingsSection
      id="scrobble-history"
      title="When Sonara keeps no history"
      description={
        <>
          {data.history_enabled ? "Your listening history is on, so this changes nothing right now." : "Your listening history is off."} You turn it
          on or off under{" "}
          <Link href="/settings/privacy" className="font-medium text-brand-text underline underline-offset-4">
            Privacy
          </Link>
          .
        </>
      }
    >
      <SwitchRow
        className="py-0"
        title="Send plays to connected services while my history is off"
        description="The accounts above, and modules that may see your activity, still get your plays. Sonara keeps only what it needs to send them, and not to send them twice."
        control={(p) => (
          <Switch
            {...p}
            checked={share.isPending ? share.variables : data.share_while_history_off}
            disabled={share.isPending}
            onCheckedChange={(on) => share.mutate(on)}
          />
        )}
      />
    </SettingsSection>
  );
}

function Content({ isAdmin, canImport }: { isAdmin: boolean; canImport: boolean }) {
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ address: string | null } | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const lastfm = useConnectLastfm();
  const openDialog = (address: string | null) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setDialog({ address });
  };
  const query = useQuery({
    queryKey: scrobblingKeys.overview,
    queryFn: scrobblingApi.get,
    refetchInterval: (q) => refetchWhileWaiting(q.state.data),
  });
  const data = query.data;
  const full = data !== undefined && data.accounts.length >= data.max_accounts;
  return (
    <>
      <Suspense fallback={null}>
        <CallbackHandler onError={setCallbackError} />
      </Suspense>
      {callbackError && <FormAlert>{callbackError}</FormAlert>}
      {query.isPending ? (
        <div className="grid gap-5" aria-hidden>
          <Skeleton className="h-40" />
          <Skeleton className="h-56" />
        </div>
      ) : !data ? (
        <ErrorState error={query.error} title="Couldn’t load your scrobbling accounts" onRetry={() => void query.refetch()} />
      ) : (
        <>
          {!data.enabled && (
            <p role="status" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty" data-testid="scrobbling-off">
              {isAdmin
                ? "Scrobbling is turned off for this server (below), so nothing is sent."
                : "An administrator turned scrobbling off for this server, so nothing is sent."}
            </p>
          )}
          {(data.enabled || data.accounts.length > 0) && (
            <Accounts
              accounts={data.accounts}
              list={list}
              onReconnect={(account) => (account.service === "lastfm" ? lastfm.mutate() : openDialog(account.server))}
            />
          )}
          {data.enabled && (
            <>
              <SettingsSection
                id="scrobble-connect"
                title="Connect an account"
                description={
                  full
                    ? `You have ${data.max_accounts} accounts, the most you can have. Disconnect one to connect another.`
                    : "Only what you play from then on is sent. With several accounts, each gets every play."
                }
              >
                <ConnectList
                  services={data.services}
                  isAdmin={isAdmin}
                  full={full}
                  onToken={(custom) => openDialog(custom ? "" : null)}
                />
              </SettingsSection>
              <HistoryOff data={data} />
            </>
          )}
        </>
      )}
      {canImport && <ComingBack />}
      {isAdmin && <ScrobblingServer />}
      {dialog && <TokenDialog address={dialog.address} onClose={() => setDialog(null)} onCloseAutoFocus={(event) => focusInstead(event, opener.current, list.current)} />}
    </>
  );
}

export function ScrobblingPage() {
  const user = useCurrentUser();
  const demo = useGuestDemo();
  return (
    <div className="grid min-w-0 gap-5">
      <div className="grid gap-2">
        <Link
          href="/settings/integrations"
          className="inline-flex min-h-6 w-fit items-center gap-1 rounded text-sm text-muted-foreground underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ArrowLeft className="size-4" aria-hidden /> Integrations
        </Link>
        <PageIntro
          title="Scrobbling"
          description="Keep your listening history at ListenBrainz, Last.fm or a server of your own up to date with what you play here. Nothing is sent until you connect an account."
        />
      </div>
      {demo ? (
        <EmptyState icon={FlaskConical} title="Not available in the demo" description="Demo guests can’t connect accounts at other services." />
      ) : !hasPermission(user, "library.stream") ? (
        <EmptyState
          icon={KeyRound}
          title="Your account can’t play music"
          description="Scrobbling sends what you play. Ask an administrator for the “Stream music” permission."
        />
      ) : (
        <Content isAdmin={hasPermission(user, "system.manage")} canImport={hasPermission(user, "migration.use")} />
      )}
    </div>
  );
}
