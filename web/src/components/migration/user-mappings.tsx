"use client";

/**
 * Sonara Migration (Phase 38), MX: where each source account's data goes (administrators, server sources; §54.26): an
 * existing Sonara account, a new account claimed through an invitation, a profile that holds the data until someone
 * claims it, or nothing. Suggestions (same username, display name or address) are never applied by themselves: every
 * row is confirmed by a person. Conflicts are shown before migrating; claim links are shown once.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Link2, Plus, Trash2, UserRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { usersApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "@/lib/migration/api";
import { type AccountState, centerApi, centerKeys, type ClaimLink, isNotSupported, USER_ACTION_LABELS, type UserMappingConflict, type UserSuggestion } from "@/lib/migration/center";
import { USER_MAPPING_ACTIONS, type PlanView, type UserMapping, type UserMappingAction } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";

interface Row {
  source_user_id: string;
  name: string | null;
  display_name: string | null;
  is_admin: boolean;
  readable: Record<string, string>;
  suggestions: UserSuggestion["suggestions"];
  mapping: UserMapping | null;
  account: AccountState | null;
}

/** Source accounts (as discovered, when that's built) joined with the plan's mappings and the accounts' states. */
export function mappingRows(found: UserSuggestion[] | null, mappings: UserMapping[], accounts: AccountState[]): Row[] {
  const byId = new Map(mappings.map((m) => [m.source_user_id, m]));
  const states = new Map(accounts.map((a) => [a.source_user_id, a]));
  const rows: Row[] = (found ?? []).map((s) => ({ source_user_id: s.source_user_id, name: s.name, display_name: s.display_name, is_admin: s.is_admin, readable: s.readable, suggestions: s.suggestions, mapping: byId.get(s.source_user_id) ?? null, account: states.get(s.source_user_id) ?? null }));
  const seen = new Set(rows.map((r) => r.source_user_id));
  for (const m of mappings) {
    if (!seen.has(m.source_user_id)) rows.push({ source_user_id: m.source_user_id, name: m.source_user_name, display_name: null, is_admin: false, readable: {}, suggestions: [], mapping: m, account: states.get(m.source_user_id) ?? null });
  }
  return rows;
}

export function AccountPicker({ value, onChange, id }: { value: UUID | null; onChange: (id: UUID) => void; id?: string }) {
  const people = useQuery({ queryKey: ["migration", "accounts-picker"], queryFn: () => usersApi.list({ limit: 200 }) });
  if (people.isError) return <p className="text-sm text-destructive">{errorMessage(people.error)}</p>;
  const options = (people.data?.items ?? []).map((u) => ({ value: u.id, label: u.display_name && u.display_name !== u.username ? `${u.display_name} (${u.username})` : u.username }));
  return <SelectField id={id} value={value ?? ""} onValueChange={onChange} options={options} placeholder={people.isPending ? "Loading accounts…" : "Choose an account"} />;
}

function ClaimLinkDialog({ planId, row, onClose }: { planId: UUID; row: Row; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const [hours, setHours] = useState(14 * 24);
  const [link, setLink] = useState<ClaimLink | null>(null);
  const create = useMutation({
    mutationFn: () => centerApi.claimLink(planId, row.source_user_id, { email: email.trim() || null, expires_in_hours: hours }),
    onSuccess: (answer) => {
      setLink(answer);
      void queryClient.invalidateQueries({ queryKey: centerKeys.accounts(planId) });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const url = link ? `${typeof window === "undefined" ? "" : window.location.origin}${link.path}` : "";
  const valid = Number.isInteger(hours) && hours >= 1 && hours <= 720;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Invite {row.display_name ?? row.name ?? row.source_user_id} to claim their account</DialogTitle>
          <DialogDescription>Whoever opens the link chooses the account’s username and password, and gets everything imported into it. A new link replaces any earlier one.</DialogDescription>
        </DialogHeader>
        {link ? (
          <div className="grid gap-3" data-testid="claim-link">
            <p className="text-sm">Copy the link now: it isn’t shown again. It works until {formatDateTime(link.expires_at)}.</p>
            <div className="flex min-w-0 items-center gap-2">
              <Input readOnly value={url} aria-label="Claim link" className="font-mono text-xs" onFocus={(e) => e.currentTarget.select()} />
              <CopyButton value={url} label="Copy the link" />
            </div>
          </div>
        ) : (
          <div className="grid gap-3">
            <FormField label="Their e-mail address" optional hint="Only someone using this address can claim the account, and it then counts as verified. Never taken from the other app.">
              {(control) => <Input {...control} type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />}
            </FormField>
            <FormField label="Valid for" error={valid ? null : "Between 1 and 720 hours"}>
              {(control) => <NumberInput {...control} value={hours} onValueChange={setHours} suffix="hours" />}
            </FormField>
          </div>
        )}
        <DialogFooter>
          {link ? (
            <Button onClick={onClose}>Done</Button>
          ) : (
            <>
              <Button variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button onClick={() => create.mutate()} disabled={create.isPending || !valid}>
                <Link2 aria-hidden /> Create the link
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function accountLine(row: Row): string | null {
  const a = row.account;
  if (!a || !a.user_id) return null;
  if (a.claimed) return `Claimed by ${a.username}`;
  if (a.action === "existing") return a.active ? `Goes to ${a.username}` : `Goes to ${a.username} (disabled)`;
  if (a.invite?.status === "pending") return `Account ${a.username} waits to be claimed (invitation until ${formatDateTime(a.invite.expires_at)})`;
  return `Account ${a.username} waits to be claimed`;
}

function MappingRow({ plan, row, disabled, onClaim }: { plan: PlanView; row: Row; disabled?: boolean; onClaim: (row: Row) => void }) {
  const queryClient = useQueryClient();
  const [action, setAction] = useState<UserMappingAction>(row.mapping?.action ?? "existing");
  const [userId, setUserId] = useState<UUID | null>(row.mapping?.user_id ?? null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(plan.id) });
  };
  const save = useMutation({
    mutationFn: (input: { action: UserMappingAction; user_id: UUID | null }) => centerApi.setUserMapping(plan.id, { source_user_id: row.source_user_id, action: input.action, user_id: input.action === "existing" ? input.user_id : null, source_user_name: row.name ?? row.display_name }),
    onSuccess: () => {
      toast.success("Saved.");
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const remove = useMutation({
    mutationFn: () => centerApi.deleteUserMapping(plan.id, row.source_user_id),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error)),
  });
  const label = row.display_name ?? row.name ?? row.source_user_id;
  const line = accountLine(row);
  const claimable = row.account && (row.account.action === "create" || row.account.action === "historical") && row.account.user_id && !row.account.claimed;
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border p-3" data-testid="user-mapping-row" data-source-user={row.source_user_id}>
      <div className="flex flex-wrap items-center gap-2">
        <UserRound className="size-4 text-muted-foreground" aria-hidden />
        <span className="font-medium">{label}</span>
        {row.name && row.name !== label && <span className="text-sm text-muted-foreground">{row.name}</span>}
        {row.is_admin && <ToneBadge tone="warning">Administrator in the source</ToneBadge>}
        {!row.mapping && <ToneBadge tone="neutral">Not mapped: nothing of theirs is imported</ToneBadge>}
      </div>
      {line && <p className="text-sm">{line}</p>}
      {Object.keys(row.readable).length > 0 && <p className="text-xs text-muted-foreground">Readable with these credentials: {Object.entries(row.readable).map(([k, v]) => `${k} (${v})`).join(", ")}</p>}
      {row.suggestions.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">Suggested:</span>
          {row.suggestions.map((s) => (
            <Button key={s.user_id} variant="outline" size="sm" disabled={disabled || save.isPending} onClick={() => { setAction("existing"); setUserId(s.user_id); save.mutate({ action: "existing", user_id: s.user_id }); }}>
              Use {s.username} ({s.reason})
            </Button>
          ))}
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Their data goes to">{(control) => <SelectField {...control} value={action} onValueChange={setAction} options={USER_MAPPING_ACTIONS.map((a) => ({ value: a, label: USER_ACTION_LABELS[a] }))} disabled={disabled} />}</FormField>
        {action === "existing" && <FormField label="Sonara account">{(control) => <AccountPicker id={control.id} value={userId} onChange={setUserId} />}</FormField>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => save.mutate({ action, user_id: userId })} disabled={disabled || save.isPending || (action === "existing" && !userId)}>
          Confirm
        </Button>
        {claimable && (
          <Button size="sm" variant="outline" onClick={() => onClaim(row)}>
            <Link2 aria-hidden /> Claim link
          </Button>
        )}
        {row.mapping && (
          <Button size="sm" variant="ghost" onClick={() => remove.mutate()} disabled={disabled || remove.isPending} aria-label={`Remove the mapping of ${label}`}>
            <Trash2 aria-hidden /> Remove
          </Button>
        )}
      </div>
    </li>
  );
}

function AddSourceAccount({ plan, disabled }: { plan: PlanView; disabled?: boolean }) {
  const queryClient = useQueryClient();
  const [sourceUserId, setSourceUserId] = useState("");
  const [name, setName] = useState("");
  const add = useMutation({
    mutationFn: () => centerApi.setUserMapping(plan.id, { source_user_id: sourceUserId.trim(), action: "exclude", source_user_name: name.trim() || null }),
    onSuccess: () => {
      setSourceUserId("");
      setName("");
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(plan.id) });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <form
      className="grid gap-3 rounded-xl border border-dashed p-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end"
      onSubmit={(e) => {
        e.preventDefault();
        if (sourceUserId.trim()) add.mutate();
      }}
    >
      <FormField label="Account id in the source">{(control) => <Input {...control} value={sourceUserId} onChange={(e) => setSourceUserId(e.target.value)} disabled={disabled} />}</FormField>
      <FormField label="Name" optional>{(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} disabled={disabled} />}</FormField>
      <Button type="submit" variant="outline" disabled={disabled || add.isPending || !sourceUserId.trim()}>
        <Plus aria-hidden /> Add
      </Button>
    </form>
  );
}

function Conflicts({ conflicts }: { conflicts: UserMappingConflict[] }) {
  if (conflicts.length === 0) return <p className="text-sm text-muted-foreground">No conflicts.</p>;
  return (
    <ul className="grid gap-2" aria-label="Conflicts">
      {conflicts.map((c, i) => (
        <li key={`${c.kind}-${i}`} className={c.severity === "blocking" ? "flex items-start gap-2 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm" : "flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm"} data-testid="user-mapping-conflict" data-severity={c.severity}>
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>
            {c.severity === "blocking" && <span className="font-medium">Fix before migrating: </span>}
            {c.text}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function UserMappingsEditor({ plan, disabled }: { plan: PlanView; disabled?: boolean }) {
  const [claiming, setClaiming] = useState<Row | null>(null);
  const mappings = useQuery({ queryKey: centerKeys.userMappings(plan.id), queryFn: () => centerApi.userMappings(plan.id) });
  const accounts = useQuery({ queryKey: centerKeys.accounts(plan.id), queryFn: () => centerApi.accounts(plan.id) });
  const found = useQuery({ queryKey: centerKeys.suggestions(plan.id), queryFn: () => centerApi.suggestions(plan.id), retry: false });
  if (mappings.isPending || accounts.isPending) {
    return (
      <LoadingRegion label="Loading the accounts">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (mappings.isError) return <ErrorState error={mappings.error} onRetry={() => void mappings.refetch()} />;
  if (accounts.isError) return <ErrorState error={accounts.error} onRetry={() => void accounts.refetch()} />;
  const discoveryMissing = found.isError && isNotSupported(found.error);
  const rows = mappingRows(found.data?.items ?? null, mappings.data.items, accounts.data.items);
  return (
    <div className="grid gap-4" data-testid="user-mappings">
      <p className="text-sm text-muted-foreground">
        Nothing is matched by name automatically: confirm where each account’s playlists, likes and history go. New accounts can’t sign in until someone claims them with the invitation; passwords are never copied from the other app.
      </p>
      {mappings.data.conflicts !== null && <Conflicts conflicts={mappings.data.conflicts} />}
      {discoveryMissing && (
        <div className="flex items-start gap-3 rounded-xl border p-4 text-sm" data-testid="accounts-not-listed">
          <UserRound className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <div className="grid gap-1">
            <p className="font-medium">This source doesn’t list its accounts</p>
            <p className="text-muted-foreground">Add the accounts you want to migrate by their ID in the source (as its play history or its own settings show them); each starts as “Don’t import” until you confirm where it goes.</p>
          </div>
        </div>
      )}
      {found.isError && !discoveryMissing && <ErrorState error={found.error} title="Couldn’t read the source’s accounts" onRetry={() => void found.refetch()} />}
      {rows.length > 0 && (
        <ul className="grid gap-2">
          {rows.map((row) => (
            <MappingRow key={`${row.source_user_id}-${row.mapping?.action ?? "none"}-${row.mapping?.user_id ?? ""}`} plan={plan} row={row} disabled={disabled} onClaim={setClaiming} />
          ))}
        </ul>
      )}
      {(discoveryMissing || rows.length === 0) && <AddSourceAccount plan={plan} disabled={disabled} />}
      {claiming && <ClaimLinkDialog planId={plan.id} row={claiming} onClose={() => setClaiming(null)} />}
    </div>
  );
}
