"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NewPasswordField } from "@/components/ui/password-field";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { libraryApi, rolesApi, usersApi } from "@/lib/api/endpoints";
import { restrictionsEqual, restrictionsFromForm } from "@/lib/admin/admin";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Role, UpdateUserRequest, User } from "@/lib/api/types";
import { roleLabel } from "@/lib/auth/permissions";
import { rootPlace } from "@/lib/storage/location-display";
import {
  hasErrors,
  validateEmail,
  validatePassword,
  validateUsername,
  type FieldErrors,
} from "@/lib/utils/validation";

export function useRoles() {
  return useQuery({ queryKey: queryKeys.roles, queryFn: rolesApi.list, staleTime: 5 * 60_000 });
}

function RolePicker({ roles, value, onChange, error }: { roles: Role[] | undefined; value: string[]; onChange: (v: string[]) => void; error?: string }) {
  return (
    <fieldset className="grid gap-2" aria-describedby={error ? "roles-error" : undefined}>
      <legend className="pb-1 text-sm font-medium">Roles</legend>
      {!roles ? (
        <div className="grid gap-2" aria-hidden>
          <Skeleton className="h-10" />
          <Skeleton className="h-10" />
        </div>
      ) : (
        roles.map((role) => {
          const id = `role-${role.code}`;
          return (
            <div key={role.code} className="flex items-start gap-3 rounded-lg border p-2.5">
              <Checkbox
                id={id}
                checked={value.includes(role.code)}
                onCheckedChange={(on) => onChange(on ? [...value, role.code] : value.filter((r) => r !== role.code))}
                aria-describedby={`${id}-desc`}
              />
              <div className="grid gap-0.5">
                <Label htmlFor={id} className="text-sm font-medium">
                  {role.name || roleLabel(role.code)}
                </Label>
                <span id={`${id}-desc`} className="text-xs text-muted-foreground">
                  {role.description}
                </span>
              </div>
            </div>
          );
        })
      )}
      {error && (
        <p id="roles-error" role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
    </fieldset>
  );
}

function invalidateUsers(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: queryKeys.usersAll });
}

// ---------------------------------------------------------------------------

export function CreateUserDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        {open && <CreateUserForm onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function CreateUserForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const roles = useRoles();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [selectedRoles, setSelectedRoles] = useState<string[]>(["user"]);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () =>
      usersApi.create({
        username: username.trim().toLowerCase(),
        password,
        display_name: displayName.trim() || null,
        email: email.trim() || null,
        roles: selectedRoles,
      }),
    onSuccess: (user) => {
      invalidateUsers(queryClient);
      toast.success(`Created @${user.username}`);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(error.fieldErrors);
      else if (isApiError(error) && error.code === "conflict") setErrors({ username: error.message || "That username or email is taken." });
      else setFormError(errorMessage(error, "Couldn’t create the user."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const next: FieldErrors = {};
    const u = validateUsername(username);
    if (u) next.username = u;
    const p = validatePassword(password, username);
    if (p) next.password = p;
    const e = validateEmail(email);
    if (e) next.email = e;
    if (selectedRoles.length === 0) next.roles = "Choose at least one role.";
    setErrors(next);
    if (!hasErrors(next)) create.mutate();
  };

  return (
    <form onSubmit={submit} noValidate className="grid gap-4">
      <DialogHeader>
        <DialogTitle>Create a user</DialogTitle>
        <DialogDescription>Share the password with them securely; they can change it in their profile.</DialogDescription>
      </DialogHeader>
      <FormAlert>{formError}</FormAlert>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Username" error={errors.username}>
          {(control) => <Input {...control} autoComplete="off" autoCapitalize="none" spellCheck={false} value={username} onChange={(e) => setUsername(e.target.value)} />}
        </FormField>
        <FormField label="Display name" optional error={errors.display_name}>
          {(control) => <Input {...control} autoComplete="off" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
        </FormField>
        <FormField label="Email" optional error={errors.email} className="sm:col-span-2">
          {(control) => <Input {...control} type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />}
        </FormField>
        <div className="sm:col-span-2">
          <NewPasswordField label="Initial password" value={password} onChange={setPassword} username={username} error={errors.password} />
        </div>
      </div>
      <RolePicker roles={roles.data?.items} value={selectedRoles} onChange={setSelectedRoles} error={errors.roles} />
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Creating…" : "Create user"}
        </Button>
      </DialogFooter>
    </form>
  );
}

// ---------------------------------------------------------------------------

export function EditUserDialog({ user, currentUserId, onOpenChange }: { user: User | null; currentUserId: string; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={Boolean(user)} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        {user && <EditUserForm user={user} isSelf={user.id === currentUserId} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function EditUserForm({ user, isSelf, onDone }: { user: User; isSelf: boolean; onDone: () => void }) {
  const queryClient = useQueryClient();
  const roles = useRoles();
  const [displayName, setDisplayName] = useState(user.display_name);
  const [email, setEmail] = useState(user.email ?? "");
  const [selectedRoles, setSelectedRoles] = useState<string[]>(user.roles);
  const [active, setActive] = useState(user.is_active);
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, staleTime: 60_000 });
  const [hideExplicit, setHideExplicit] = useState(user.restrictions?.hide_explicit ?? false);
  const [rootIds, setRootIds] = useState<string[]>(user.restrictions?.library_root_ids ?? []);

  const update = useMutation({
    mutationFn: (body: UpdateUserRequest) => usersApi.update(user.id, body),
    onSuccess: (saved) => {
      invalidateUsers(queryClient);
      toast.success(`Saved @${saved.username}`);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(error.fieldErrors);
      else setFormError(errorMessage(error, "Couldn’t save the user."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const next: FieldErrors = {};
    if (!displayName.trim()) next.display_name = "Enter a display name.";
    const e = validateEmail(email);
    if (e) next.email = e;
    if (password) {
      const p = validatePassword(password, user.username);
      if (p) next.password = p;
    }
    if (selectedRoles.length === 0) next.roles = "Choose at least one role.";
    setErrors(next);
    if (hasErrors(next)) return;

    const body: UpdateUserRequest = {};
    if (displayName.trim() !== user.display_name) body.display_name = displayName.trim();
    if ((email.trim() || null) !== user.email) body.email = email.trim() || null;
    if (JSON.stringify([...selectedRoles].sort()) !== JSON.stringify([...user.roles].sort())) body.roles = selectedRoles;
    if (active !== user.is_active) body.is_active = active;
    if (password) body.password = password;
    const restrictions = restrictionsFromForm(hideExplicit, rootIds, roots.data ? roots.data.items.map((r) => r.id) : rootIds);
    if (!restrictionsEqual(restrictions, user.restrictions)) body.restrictions = restrictions;
    if (Object.keys(body).length === 0) {
      onDone();
      return;
    }
    update.mutate(body);
  };

  return (
    <form onSubmit={submit} noValidate className="grid gap-4">
      <DialogHeader>
        <DialogTitle>Edit @{user.username}</DialogTitle>
        <DialogDescription>Disabling an account or setting a new password signs that person out everywhere.</DialogDescription>
      </DialogHeader>
      <FormAlert>{formError}</FormAlert>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Display name" error={errors.display_name}>
          {(control) => <Input {...control} value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
        </FormField>
        <FormField label="Email" optional error={errors.email}>
          {(control) => <Input {...control} type="email" value={email} onChange={(e) => setEmail(e.target.value)} />}
        </FormField>
      </div>
      <RolePicker roles={roles.data?.items} value={selectedRoles} onChange={setSelectedRoles} error={errors.roles} />
      <div className="rounded-xl border px-4">
        <SwitchRow
          title="Account active"
          description={isSelf ? "You can’t disable your own account." : "Disabled accounts can’t sign in."}
          disabled={isSelf}
          control={(p) => <Switch {...p} checked={active} disabled={isSelf} onCheckedChange={setActive} />}
        />
      </div>
      {errors.is_active && <p role="alert" className="text-[0.8rem] text-destructive">{errors.is_active}</p>}
      <fieldset className="grid gap-3 rounded-xl border px-4 py-3" data-testid="user-restrictions">
        <legend className="px-1 text-sm font-medium">Content restrictions</legend>
        <p className="text-xs text-muted-foreground">The server hides restricted content everywhere for this person: browsing, search, playlists, streaming and recommendations.</p>
        <SwitchRow
          className="py-0"
          title="Hide explicit tracks"
          description="Only tracks tagged explicit are hidden. Tracks without the tag stay visible, so check your tags."
          control={(p) => <Switch {...p} checked={hideExplicit} onCheckedChange={setHideExplicit} />}
        />
        <div className="grid gap-2">
          <p className="text-sm font-medium">Only these library folders</p>
          <p className="text-xs text-muted-foreground">Leave all unticked to allow every folder.</p>
          {roots.isPending ? (
            <p className="text-xs text-muted-foreground">Loading library folders…</p>
          ) : roots.isError ? (
            <p className="text-xs text-destructive">{errorMessage(roots.error, "Couldn’t load library folders.")}</p>
          ) : roots.data.items.length === 0 ? (
            <p className="text-xs text-muted-foreground">No library folders yet.</p>
          ) : (
            <div className="grid gap-1.5">
              {roots.data.items.map((root) => (
                <Label key={root.id} className="flex min-w-0 items-center gap-2 text-sm font-normal">
                  <Checkbox
                    checked={rootIds.includes(root.id)}
                    onCheckedChange={(v) => setRootIds((ids) => (v === true ? [...new Set([...ids, root.id])] : ids.filter((x) => x !== root.id)))}
                  />
                  <span className="min-w-0 truncate" title={rootPlace(root)}>
                    {root.name}
                  </span>
                </Label>
              ))}
            </div>
          )}
          {errors.restrictions && <p role="alert" className="text-[0.8rem] text-destructive">{errors.restrictions}</p>}
        </div>
      </fieldset>
      <details className="group rounded-xl border px-4 py-3">
        <summary className="cursor-pointer text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">Set a new password</summary>
        <div className="pt-3">
          <NewPasswordField label="New password" value={password} onChange={setPassword} username={user.username} error={errors.password} />
        </div>
      </details>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={update.isPending}>
          {update.isPending ? "Saving…" : "Save changes"}
        </Button>
      </DialogFooter>
    </form>
  );
}
