"use client";

import { keepPreviousData, useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, Pencil, Search, ShieldOff, Trash2, UserPlus, Users } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { PageIntro } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { CreateUserDialog, EditUserDialog } from "@/components/settings/user-dialogs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { usersApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { User } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { roleLabel } from "@/lib/auth/permissions";
import { isRestricted, restrictionsSummary } from "@/lib/admin/admin";
import { formatRelativeTime } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { PrivacyNote } from "@/components/vault/recovery/privacy-note";

const PAGE_SIZE = 25;

function UsersAdmin() {
  const me = useCurrentUser();
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const q = useDebouncedValue(search.trim(), 300);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<User | null>(null);
  const [deleting, setDeleting] = useState<User | null>(null);
  const [revoking, setRevoking] = useState<User | null>(null);
  const [resetting2fa, setResetting2fa] = useState<User | null>(null);

  const users = useInfiniteQuery({
    queryKey: queryKeys.users(q),
    queryFn: ({ pageParam }) => usersApi.list({ q: q || undefined, cursor: pageParam, limit: PAGE_SIZE }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // While a search loads, the list stays (rows and their open menus) instead of flashing to a skeleton.
    placeholderData: keepPreviousData,
  });
  const items = users.data?.pages.flatMap((p) => p.items) ?? [];

  const remove = async (user: User) => {
    try {
      await usersApi.remove(user.id);
      toast.success(`Deleted @${user.username}`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.usersAll });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t delete the user."));
      throw error;
    }
  };

  const revokeSessions = async (user: User) => {
    try {
      await usersApi.revokeSessions(user.id);
      toast.success(`Signed @${user.username} out of every session`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t revoke sessions."));
      throw error;
    }
  };

  return (
    <div className="grid gap-5">
      <PageIntro
        title="Users"
        description="People with accounts on this server. Roles decide what each person can do."
        actions={
          <Button onClick={() => setCreating(true)}>
            <UserPlus aria-hidden /> Create user
          </Button>
        }
      />
      <div className="relative max-w-sm">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          type="search"
          aria-label="Search users"
          placeholder="Search by name, username or email"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="pl-8"
        />
      </div>

      {users.isPending ? (
        <ListSkeleton rows={4} />
      ) : users.isError ? (
        <ErrorState error={users.error} title="Couldn’t load users" onRetry={() => void users.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Users} title={q ? "No users match your search" : "No users"} description={q ? "Try a different name or email." : undefined} />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Users">
            {items.map((user) => {
              const isSelf = user.id === me.id;
              return (
                <li key={user.id} className="flex items-start gap-3 p-4 sm:items-center">
                  <div className="grid min-w-0 flex-1 gap-1.5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center sm:gap-4">
                    <div className="grid min-w-0 gap-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-sm font-medium">{user.display_name || user.username}</span>
                        {isSelf && <Badge variant="outline">You</Badge>}
                        {!user.is_active && <Badge variant="destructive">Disabled</Badge>}
                        {user.two_factor_enabled && <Badge variant="outline">2FA</Badge>}
                        {isRestricted(user.restrictions) && (
                          <Badge variant="outline" title={restrictionsSummary(user.restrictions)} data-testid="restricted-badge">
                            Restricted
                          </Badge>
                        )}
                      </div>
                      <span className="truncate text-xs text-muted-foreground">
                        @{user.username}
                        {user.email ? ` · ${user.email}` : ""}
                        {user.email && user.email_verified === false ? " (unverified)" : ""}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 sm:justify-end">
                      <div className="flex flex-wrap gap-1">
                        {user.roles.map((role) => (
                          <Badge key={role} variant="secondary">
                            {roleLabel(role)}
                          </Badge>
                        ))}
                      </div>
                      <span className="text-xs text-muted-foreground sm:w-32">
                        {user.last_login_at ? `Active ${formatRelativeTime(user.last_login_at)}` : "Never signed in"}
                      </span>
                    </div>
                  </div>
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${user.username}`}>
                        <MoreHorizontal aria-hidden />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => setEditing(user)}>
                        <Pencil aria-hidden /> Edit
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => setRevoking(user)}>
                        <ShieldOff aria-hidden /> Sign out everywhere
                      </DropdownMenuItem>
                      {user.two_factor_enabled && (
                        <DropdownMenuItem onSelect={() => setResetting2fa(user)}>
                          <ShieldOff aria-hidden /> Turn off two-factor
                        </DropdownMenuItem>
                      )}
                      {!isSelf && (
                        <>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(user)}>
                            <Trash2 aria-hidden /> Delete
                          </DropdownMenuItem>
                        </>
                      )}
                    </DropdownMenuContent>
                  </DropdownMenu>
                </li>
              );
            })}
          </ul>
          {users.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void users.fetchNextPage()} disabled={users.isFetchingNextPage}>
              {users.isFetchingNextPage ? "Loading…" : "Load more"}
            </Button>
          )}
        </div>
      )}

      <CreateUserDialog open={creating} onOpenChange={setCreating} />
      <EditUserDialog user={editing} currentUserId={me.id} onOpenChange={(open) => !open && setEditing(null)} />
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={`Delete @${deleting?.username ?? ""}?`}
        description={
          <>
            Their account, sessions and personal settings are removed. This can’t be undone. Music files are not affected.
            {deleting && <PrivacyNote kind="account_deletion" userId={deleting.id} />}
          </>
        }
        confirmLabel="Delete user"
        destructive
        onConfirm={() => (deleting ? remove(deleting) : undefined)}
      />
      <ConfirmDialog
        open={Boolean(resetting2fa)}
        onOpenChange={(open) => !open && setResetting2fa(null)}
        title={`Turn off two-factor sign-in for @${resetting2fa?.username ?? ""}?`}
        description="Use this when they’ve lost their phone and their recovery codes. Their password alone will sign them in until they turn it on again. They’ll be notified."
        confirmLabel="Turn off two-factor"
        destructive
        onConfirm={async () => {
          if (!resetting2fa) return;
          try {
            await usersApi.disableTwoFactor(resetting2fa.id);
            void queryClient.invalidateQueries({ queryKey: queryKeys.usersAll });
            toast.success(`Two-factor sign-in is off for @${resetting2fa.username}`);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t turn off two-factor sign-in."));
            throw error;
          }
        }}
      />
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={`Sign @${revoking?.username ?? ""} out everywhere?`}
        description={revoking?.id === me.id ? "This includes the session you’re using now." : "They’ll need to sign in again on every device."}
        confirmLabel="Revoke sessions"
        destructive
        onConfirm={() => (revoking ? revokeSessions(revoking) : undefined)}
      />
    </div>
  );
}

export default function UsersSettingsPage() {
  return (
    <RequirePermission permission="users.manage">
      <UsersAdmin />
    </RequirePermission>
  );
}
