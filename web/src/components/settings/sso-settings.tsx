"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { rolesApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { OidcSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission, roleLabel } from "@/lib/auth/permissions";
import type { FieldErrors } from "@/lib/utils/validation";
import { ServiceKeys } from "./service-keys";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

/** Client-side checks mirroring the documented rules (the server has the final word). */
export function validateOidc(v: OidcSettings): FieldErrors {
  const e: FieldErrors = {};
  if (!v.provider_name.trim()) e.provider_name = "Give the button a name.";
  if (v.issuer) {
    try {
      const u = new URL(v.issuer);
      const local = u.hostname === "localhost" || u.hostname === "127.0.0.1" || u.hostname === "[::1]";
      if (u.protocol !== "https:" && !(u.protocol === "http:" && local)) e.issuer = "Use an https:// address (http:// only for localhost).";
    } catch {
      e.issuer = "Enter the full issuer address, like https://auth.example.com/application/o/sonara/.";
    }
  }
  if (!v.scopes.split(/\s+/).includes("openid")) e.scopes = "Scopes must include openid.";
  if (v.enabled && !v.issuer) e.issuer = "Turning single sign-on on needs the issuer.";
  if (v.enabled && !v.client_id) e.client_id = "Turning single sign-on on needs the client ID.";
  return e;
}

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <p className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-2.5 text-xs">
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
      <span>{children}</span>
    </p>
  );
}

function SsoForm() {
  const user = useCurrentUser();
  const isAdmin = hasPermission(user, "system.manage");
  const settings = useSettingsGroup("oidc", validateOidc);
  const roles = useQuery({ queryKey: queryKeys.roles, queryFn: rolesApi.list, enabled: hasPermission(user, "users.manage"), staleTime: 5 * 60_000 });
  const [origin, setOrigin] = useState("");
  useEffect(() => {
    // The browser's own address: correct behind the gateway unless SONARA_PUBLIC_URL says otherwise.
    queueMicrotask(() => setOrigin(window.location.origin));
  }, []);
  const v = settings.value;
  const e = settings.errors;
  const set = <K extends keyof OidcSettings>(key: K, value: OidcSettings[K]) => settings.setDraft((c) => ({ ...c, [key]: value }));
  const redirect = `${origin}/api/v1/auth/oidc/callback`;
  const submit = (ev: FormEvent) => {
    ev.preventDefault();
    void settings.save();
  };

  // Two forms around the client secret, which is saved on its own (a form can't hold another): both save the settings.
  return (
    <div className="grid gap-6">
      <form noValidate onSubmit={submit} className="grid gap-6">
        <SettingsSection title="Redirect URI" description="Register this address as the redirect (callback) URI in your identity provider’s application settings.">
          <div className="flex min-w-0 items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded-md bg-muted px-2 py-1.5 font-mono text-sm" data-testid="oidc-redirect-uri">
              {redirect}
            </code>
            <CopyButton value={redirect} label="Copy redirect URI" />
          </div>
          <p className="text-xs text-muted-foreground">If Sonara is reached through a different public address, set SONARA_PUBLIC_URL; the redirect URI then uses that address.</p>
        </SettingsSection>
        <SettingsSection
          title="Provider"
          description="Works with any OpenID Connect provider, such as Authentik, Authelia, Keycloak, Zitadel or Google."
          footer={
            v && (
              <>
                {settings.dirty && (
                  <Button type="button" variant="ghost" onClick={settings.reset}>
                    Discard changes
                  </Button>
                )}
                <Button type="submit" disabled={!settings.dirty || settings.saving}>
                  {settings.saving ? "Saving…" : "Save changes"}
                </Button>
              </>
            )
          }
        >
          {settings.query.isPending ? (
            <Skeleton className="h-96" />
          ) : settings.query.isError ? (
            <ErrorState error={settings.query.error} title="Couldn’t load single sign-on settings" onRetry={() => void settings.query.refetch()} />
          ) : (
            v && (
              <div className="grid gap-4">
                <SwitchRow
                  className="pt-0"
                  title="Allow single sign-on"
                  description="Show “Sign in with …” on the sign-in page."
                  control={(p) => <Switch {...p} checked={v.enabled} onCheckedChange={(enabled) => set("enabled", enabled)} />}
                />
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField label="Button name" error={e.provider_name} hint="Shown as “Sign in with …”.">
                    {(c) => <Input {...c} value={v.provider_name} onChange={(ev) => set("provider_name", ev.target.value)} />}
                  </FormField>
                  <FormField label="Client ID" error={e.client_id}>
                    {(c) => <Input {...c} value={v.client_id ?? ""} onChange={(ev) => set("client_id", ev.target.value.trim() || null)} autoComplete="off" spellCheck={false} />}
                  </FormField>
                  <FormField label="Issuer" error={e.issuer} hint="Exactly as in the provider’s discovery document." className="sm:col-span-2">
                    {(c) => <Input {...c} type="url" value={v.issuer ?? ""} onChange={(ev) => set("issuer", ev.target.value.trim() || null)} placeholder="https://auth.example.com/application/o/sonara/" spellCheck={false} />}
                  </FormField>
                </div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField label="Scopes" error={e.scopes} hint="Space-separated; must include openid.">
                    {(c) => <Input {...c} value={v.scopes} onChange={(ev) => set("scopes", ev.target.value)} spellCheck={false} />}
                  </FormField>
                  <FormField label="Username claim" error={e.username_claim}>
                    {(c) => <Input {...c} value={v.username_claim} onChange={(ev) => set("username_claim", ev.target.value)} spellCheck={false} />}
                  </FormField>
                  <FormField label="Groups claim" error={e.groups_claim}>
                    {(c) => <Input {...c} value={v.groups_claim} onChange={(ev) => set("groups_claim", ev.target.value)} spellCheck={false} />}
                  </FormField>
                  <FormField label="Allowed groups" error={e.allowed_groups} hint="Comma-separated. Empty lets everyone the provider accepts sign in.">
                    {(c) => (
                      <Input
                        {...c}
                        value={v.allowed_groups.join(", ")}
                        onChange={(ev) => set("allowed_groups", ev.target.value.split(",").map((g) => g.trim()).filter(Boolean))}
                        spellCheck={false}
                      />
                    )}
                  </FormField>
                </div>
              </div>
            )
          )}
        </SettingsSection>
      </form>
      {isAdmin && (
        <SettingsSection
          id="oidc-client-secret"
          title="Client secret"
          description="If your provider gives the application a client secret, enter it here. It’s saved on its own, apart from Save changes, and stored encrypted; it’s never shown again."
        >
          <ServiceKeys ids={["oidc"]} bare />
        </SettingsSection>
      )}
      {v && (
        <form noValidate onSubmit={submit}>
          <SettingsSection title="Accounts" description="What happens when someone signs in for the first time through the provider.">
            <SwitchRow
              className="pt-0"
              title="Create accounts automatically"
              description="New people get a Sonara account with the role below. They have no password until they set one."
              control={(p) => <Switch {...p} checked={v.auto_register} onCheckedChange={(auto_register) => set("auto_register", auto_register)} />}
            />
            {v.auto_register && (
              <Warning>Anyone your identity provider lets in (and who passes the allowed groups) gets an account here. Limit access with allowed groups if your provider has open sign-up.</Warning>
            )}
            <FormField label="Role for new accounts" error={e.default_role} className="max-w-xs">
              {(c) =>
                roles.data ? (
                  <SelectField {...c} value={v.default_role} onValueChange={(r) => set("default_role", r)} options={roles.data.items.map((r) => ({ value: r.code, label: roleLabel(r.code) }))} />
                ) : (
                  <Input {...c} value={v.default_role} onChange={(ev) => set("default_role", ev.target.value)} />
                )
              }
            </FormField>
            <SwitchRow
              title="Link by e-mail address"
              description="Connect a provider sign-in to the existing Sonara account with the same verified e-mail address."
              control={(p) => <Switch {...p} checked={v.link_by_email} onCheckedChange={(link_by_email) => set("link_by_email", link_by_email)} />}
            />
            {v.link_by_email && (
              <Warning>
                Only turn this on if you trust the provider to verify e-mail addresses. Whoever controls an address at the provider can sign in to the Sonara account that uses it, including an administrator’s.
              </Warning>
            )}
          </SettingsSection>
        </form>
      )}
    </div>
  );
}

export function SsoSettingsPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Single sign-on" description="Let people sign in with an OpenID Connect identity provider. Sonara’s own two-factor step is skipped for them; the provider handles it." />
      <SsoForm />
    </div>
  );
}
