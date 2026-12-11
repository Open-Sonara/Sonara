"use client";

/**
 * Settings → Server settings → Subsonic apps (Phase 39): the `subsonic` settings group (system.manage) and, for
 * `users.manage`, everyone's app passwords and Subsonic API keys with revoke (a second delete removes revoked ones).
 */

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, KeyRound, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SwitchRow } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { subsonicApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SubsonicAdminCredential, SubsonicSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import type { FieldErrors } from "@/lib/utils/validation";
import { SettingsSection } from "./settings-section";
import { KIND_LABELS, lastUsedText, SecretHint } from "./subsonic-settings";

const PAGE_SIZE = 50;

/** The `subsonic` settings group's switches (in the Server settings tab's form). */
export function SubsonicSettingsFields({
  value,
  onChange,
}: {
  value: SubsonicSettings;
  onChange: (updater: (current: SubsonicSettings) => SubsonicSettings) => void;
  errors: FieldErrors;
}) {
  return (
    <div className="grid gap-4" data-testid="subsonic-settings">
      <SwitchRow
        className="py-0"
        title="Allow Subsonic apps"
        description="People sign their apps in with app passwords and API keys they make in Settings → Subsonic apps. When off, every app gets an error; app passwords and API keys are kept for when you turn this back on."
        control={(p) => <Switch {...p} checked={value.enabled} onCheckedChange={(enabled) => onChange((c) => ({ ...c, enabled }))} />}
      />
      <SwitchRow
        className="py-0"
        title="Accept token sign-in"
        description="Older apps need it. Instead of the app password they send an md5 hash of it with a salt, which is a weaker proof of the password. When off, apps have to send the app password as it is or use an API key; both work either way."
        control={(p) => <Switch {...p} checked={value.token_auth} onCheckedChange={(token_auth) => onChange((c) => ({ ...c, token_auth }))} />}
      />
    </div>
  );
}

function AdminRow({ credential, onRevoke, onDelete, deleting }: { credential: SubsonicAdminCredential; onRevoke: () => void; onDelete: () => void; deleting: boolean }) {
  const revoked = Boolean(credential.revoked_at);
  const owner = credential.display_name || `@${credential.username}`;
  return (
    <li className={cn("grid min-w-0 gap-1.5 p-4", revoked && "bg-muted/30")} data-testid="subsonic-admin-credential">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="min-w-0 text-sm font-medium break-words">{owner}</span>
        {credential.display_name && <span className="text-xs text-muted-foreground">@{credential.username}</span>}
        <Badge variant="secondary">{KIND_LABELS[credential.kind]}</Badge>
        {revoked && <Badge variant="outline">Revoked</Badge>}
        {revoked ? (
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto text-destructive"
            onClick={onDelete}
            disabled={deleting}
            aria-label={`Delete ${credential.name} of ${credential.username}`}
          >
            <Trash2 aria-hidden /> {deleting ? "Deleting…" : "Delete"}
          </Button>
        ) : (
          <Button size="sm" variant="ghost" className="ml-auto text-destructive" onClick={onRevoke} aria-label={`Revoke ${credential.name} of ${credential.username}`}>
            <Ban aria-hidden /> Revoke
          </Button>
        )}
      </div>
      <p className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm">
        <span className="min-w-0 break-words">{credential.name}</span>
        <SecretHint hint={credential.hint} />
      </p>
      <p className="text-xs text-muted-foreground break-words">
        Created {formatDateTime(credential.created_at)} · {lastUsedText(credential)}
        {credential.last_used_at && credential.last_ip && ` from ${credential.last_ip}`}
        {credential.revoked_at && ` · revoked ${formatDateTime(credential.revoked_at)}`}
      </p>
    </li>
  );
}

/** Everyone's app passwords and API keys (users.manage); renders nothing for anyone else. */
export function SubsonicCredentialsAdmin() {
  const user = useCurrentUser();
  const allowed = hasPermission(user, "users.manage");
  const queryClient = useQueryClient();
  const [revoking, setRevoking] = useState<SubsonicAdminCredential | null>(null);
  const list = useInfiniteQuery({
    queryKey: queryKeys.subsonicAdmin,
    queryFn: ({ pageParam }) => subsonicApi.everyone({ cursor: pageParam, limit: PAGE_SIZE }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: allowed,
  });
  const changed = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.subsonicAdmin });
    void queryClient.invalidateQueries({ queryKey: queryKeys.subsonic });
  };
  const revoke = async (credential: SubsonicAdminCredential) => {
    try {
      await subsonicApi.revokeAny(credential.id);
      toast.success(`Revoked “${credential.name}” of @${credential.username}. Apps using it stop working right away.`);
      changed();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t revoke it."));
      throw error;
    }
  };
  const remove = useMutation({
    mutationFn: (credential: SubsonicAdminCredential) => subsonicApi.revokeAny(credential.id),
    onSuccess: (_, credential) => {
      toast.success(`Deleted “${credential.name}” of @${credential.username}.`);
      changed();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete it.")),
  });
  if (!allowed) return null;
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <SettingsSection
      id="subsonic-everyone"
      title="Everyone’s app passwords and API keys"
      description="Newest first, with the app and address that last used each one. Revoking one stops it at once; the person can make a new one."
    >
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load app passwords and API keys" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={KeyRound} title="No app passwords or API keys yet" description="People make them in Settings → Subsonic apps." />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border" aria-label="Everyone’s app passwords and API keys" data-testid="subsonic-admin-credentials">
            {items.map((c) => (
              <AdminRow
                key={c.id}
                credential={c}
                onRevoke={() => setRevoking(c)}
                onDelete={() => remove.mutate(c)}
                deleting={remove.isPending && remove.variables?.id === c.id}
              />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Load more"}
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={`Revoke “${revoking?.name ?? ""}” of @${revoking?.username ?? ""}?`}
        description="Apps using it stop working right away. This can’t be undone; they can make a new one in Settings → Subsonic apps."
        confirmLabel={revoking?.kind === "api_key" ? "Revoke API key" : "Revoke app password"}
        destructive
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
    </SettingsSection>
  );
}
