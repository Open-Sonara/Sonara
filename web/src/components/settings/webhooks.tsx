"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Pencil, Plus, Send, Trash2, Webhook as WebhookIcon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DemoAware } from "@/components/demo/demo-reason";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { webhooksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ItemList, NotificationCategorySetting, Webhook, WebhookKind } from "@/lib/api/types";
import { categoriesSummary, validateWebhook, webhookStatus, type WebhookForm } from "@/lib/notifications/webhooks";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

const OFF_MESSAGE = "Webhooks are turned off on this server. An administrator can turn them on in notification settings.";

function SecretBox({ secret }: { secret: string }) {
  return (
    <div className="grid gap-2 rounded-xl border bg-muted/40 p-3" data-testid="webhook-secret">
      <p className="text-sm font-medium">Signing secret (shown once)</p>
      <div className="flex min-w-0 items-center gap-2">
        <code className="min-w-0 flex-1 break-all font-mono text-xs">{secret}</code>
        <Button
          type="button"
          size="icon-sm"
          variant="outline"
          aria-label="Copy the signing secret"
          onClick={() => void navigator.clipboard.writeText(secret).then(() => toast.success("Secret copied"), () => toast.error("Couldn’t copy. Select it and copy by hand."))}
        >
          <Copy aria-hidden />
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Every request carries <code className="font-mono">X-Sonara-Timestamp</code> (Unix seconds) and{" "}
        <code className="font-mono">X-Sonara-Signature: sha256=&lt;hex&gt;</code>, the HMAC-SHA256 of <code className="font-mono">&lt;timestamp&gt;.&lt;body&gt;</code> with
        this secret. Recompute it on your side and compare before trusting a request.
      </p>
    </div>
  );
}

function WebhookDialog({
  existing,
  categories,
  open,
  onOpenChange,
}: {
  existing: Webhook | null;
  categories: NotificationCategorySetting[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="webhook-dialog">
        {open && <WebhookFormBody existing={existing} categories={categories} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function WebhookFormBody({ existing, categories, onDone }: { existing: Webhook | null; categories: NotificationCategorySetting[]; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<WebhookForm>({ name: existing?.name ?? "", kind: existing?.kind ?? "discord", url: "", categories: existing?.categories ?? [] });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () =>
      existing
        ? webhooksApi.update(existing.id, { name: form.name.trim(), categories: form.categories, ...(form.url.trim() ? { url: form.url.trim() } : {}) })
        : webhooksApi.create({ name: form.name.trim(), kind: form.kind, url: form.url.trim(), categories: form.categories }),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.webhooks });
      const s = (saved as Webhook & { secret?: string | null }).secret;
      if (!existing && s) {
        setSecret(s);
        toast.success("Webhook added");
        return;
      }
      toast.success(existing ? "Webhook saved" : "Webhook added");
      onDone();
    },
    onError: (e) => {
      if (isApiError(e) && e.status === 403) return setFormError(OFF_MESSAGE);
      if (isApiError(e) && Object.keys(e.fields).length) {
        const next: Record<string, string> = {};
        for (const [k, v] of Object.entries(e.fields)) next[k.split(".").pop() ?? k] = v[0] ?? "Check this field.";
        setErrors(next);
        return;
      }
      setFormError(errorMessage(e, "Couldn’t save the webhook."));
    },
  });
  if (secret) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>Webhook added</DialogTitle>
          <DialogDescription>Copy the signing secret now; it isn’t shown again. You can make a new one later.</DialogDescription>
        </DialogHeader>
        <SecretBox secret={secret} />
        <DialogFooter>
          <Button onClick={onDone}>Done</Button>
        </DialogFooter>
      </>
    );
  }
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found = validateWebhook(form, Boolean(existing));
    setErrors(found);
    setFormError(null);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const toggleCategory = (key: string, on: boolean) =>
    setForm((f) => ({ ...f, categories: on ? [...new Set([...f.categories, key])] : f.categories.filter((c) => c !== key) }));
  return (
    <form className="grid gap-4" noValidate onSubmit={submit}>
      <DialogHeader>
        <DialogTitle>{existing ? "Edit webhook" : "Add a webhook"}</DialogTitle>
        <DialogDescription>New notifications are sent on as they arrive.</DialogDescription>
      </DialogHeader>
      <FormAlert>{formError}</FormAlert>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} maxLength={120} placeholder="Family Discord" />}
      </FormField>
      {!existing && (
        <FormField label="Type">
          {(control) => (
            <SelectField
              {...control}
              value={form.kind}
              onValueChange={(kind: WebhookKind) => setForm((f) => ({ ...f, kind }))}
              options={[
                { value: "discord", label: "Discord channel" },
                { value: "generic", label: "Any service (JSON, signed)" },
              ]}
            />
          )}
        </FormField>
      )}
      <FormField
        label="Address"
        error={errors.url}
        hint={
          existing
            ? `Currently ${existing.url_hint}. Leave empty to keep it.`
            : form.kind === "discord"
              ? "In Discord: Server Settings → Integrations → Webhooks → New Webhook → Copy Webhook URL."
              : "An https:// address on the public internet that accepts JSON POST requests. Addresses on your own network and http:// work only for administrators, and only when the server allows them."
        }
      >
        {(control) => (
          <Input
            {...control}
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            value={form.url}
            onChange={(e) => setForm((f) => ({ ...f, url: e.target.value }))}
            placeholder={form.kind === "discord" ? "https://discord.com/api/webhooks/…" : "https://example.com/hooks/sonara"}
          />
        )}
      </FormField>
      <fieldset className="grid gap-2">
        <legend className="pb-1 text-sm font-medium">Categories</legend>
        <p className="text-xs text-muted-foreground">Leave all unticked to send every category you receive.</p>
        <div className="grid gap-2 sm:grid-cols-2">
          {categories.map((c) => (
            <Label key={c.key} className="flex items-center gap-2 text-sm font-normal">
              <Checkbox checked={form.categories.includes(c.key)} onCheckedChange={(v) => toggleCategory(c.key, v === true)} />
              {c.label}
            </Label>
          ))}
        </div>
      </fieldset>
      {(existing ? existing.kind : form.kind) === "generic" && !existing && (
        <p className="text-xs text-muted-foreground">
          Requests are signed: after saving you get a secret, and each request carries an HMAC-SHA256 signature of <code className="font-mono">&lt;timestamp&gt;.&lt;body&gt;</code>.
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : existing ? "Save" : "Add webhook"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function WebhookRow({ hook, labels, onEdit }: { hook: Webhook; labels: Record<string, string>; onEdit: () => void }) {
  const queryClient = useQueryClient();
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const replace = (saved: Webhook) =>
    queryClient.setQueryData<ItemList<Webhook>>(queryKeys.webhooks, (old) => (old ? { items: old.items.map((w) => (w.id === saved.id ? saved : w)) } : old));
  const test = useMutation({
    mutationFn: () => webhooksApi.test(hook.id),
    onSuccess: (r) => {
      replace(r.webhook);
      setResult(
        r.ok
          ? { ok: true, text: `Test sent${r.status_code ? ` (HTTP ${r.status_code})` : ""}.` }
          : { ok: false, text: `The test failed${r.status_code ? ` (HTTP ${r.status_code})` : ""}${r.error ? `: ${r.error}` : "."}` },
      );
    },
    onError: (e) => setResult({ ok: false, text: isApiError(e) && e.status === 403 ? OFF_MESSAGE : errorMessage(e, "The test couldn’t be sent.") }),
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => webhooksApi.update(hook.id, { enabled }),
    onSuccess: replace,
    onError: (e) => toast.error(isApiError(e) && e.status === 403 ? OFF_MESSAGE : errorMessage(e, "Couldn’t change the webhook.")),
  });
  const rotate = useMutation({
    mutationFn: () => webhooksApi.newSecret(hook.id),
    onSuccess: (r) => setSecret(r.secret),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make a new secret.")),
  });
  const status = webhookStatus(hook);
  return (
    <li className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="webhook-row">
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <WebhookIcon className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="truncate text-sm font-medium">{hook.name}</span>
            <Badge variant="secondary">{hook.kind === "discord" ? "Discord" : "JSON"}</Badge>
            <span
              className={cn(
                "text-xs font-medium",
                status.tone === "ok" && "text-success",
                status.tone === "warning" && "text-warning",
                status.tone === "error" && "text-destructive",
                status.tone === "muted" && "text-muted-foreground",
              )}
              data-testid="webhook-status"
            >
              {status.label}
            </span>
          </div>
          <span className="truncate font-mono text-xs text-muted-foreground" title={hook.url_hint}>
            {hook.url_hint}
          </span>
          <span className="text-xs text-muted-foreground">
            {categoriesSummary(hook.categories, labels)}
            {hook.last_sent_at ? ` · last sent ${formatDateTime(hook.last_sent_at)}` : ""}
          </span>
          {hook.last_error && <span className="text-xs text-destructive">Last error: {hook.last_error}</span>}
        </div>
        <Switch checked={hook.enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} aria-label={`${hook.name} on`} />
      </div>
      <div className="flex flex-wrap gap-1">
        <Button size="sm" variant="ghost" onClick={() => test.mutate()} disabled={test.isPending}>
          <Send aria-hidden /> {test.isPending ? "Sending…" : "Test"}
        </Button>
        <Button size="sm" variant="ghost" onClick={onEdit}>
          <Pencil aria-hidden /> Edit
        </Button>
        {hook.kind === "generic" && (
          <Button size="sm" variant="ghost" onClick={() => rotate.mutate()} disabled={rotate.isPending}>
            <KeyRound aria-hidden /> New secret
          </Button>
        )}
        <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(true)}>
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      {result && (
        <p role="status" className={cn("text-sm", result.ok ? "text-success" : "text-destructive")} data-testid="webhook-test-result" data-ok={result.ok}>
          {result.text}
        </p>
      )}
      {secret && <SecretBox secret={secret} />}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title={`Delete “${hook.name}”?`}
        description="Notifications stop going to this address."
        confirmLabel="Delete webhook"
        destructive
        onConfirm={async () => {
          try {
            await webhooksApi.remove(hook.id);
            queryClient.setQueryData<ItemList<Webhook>>(queryKeys.webhooks, (old) => (old ? { items: old.items.filter((w) => w.id !== hook.id) } : old));
            toast.success("Webhook deleted");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the webhook."));
            throw error;
          }
        }}
      />
    </li>
  );
}

/** The user's webhooks (Settings → Notifications). */
export function WebhooksSection({ categories }: { categories: NotificationCategorySetting[] }) {
  const hooks = useQuery({ queryKey: queryKeys.webhooks, queryFn: webhooksApi.list });
  const [editing, setEditing] = useState<Webhook | null>(null);
  const [open, setOpen] = useState(false);
  const labels = Object.fromEntries(categories.map((c) => [c.key, c.label]));
  const items = hooks.data?.items ?? [];
  return (
    <SettingsSection
      title="Webhooks"
      description="Send your notifications to a Discord channel or any service that accepts JSON, such as Home Assistant or ntfy."
      footer={
        <DemoAware feature="outbound">
          {(demo) => (
            <Button
              onClick={() => {
                setEditing(null);
                setOpen(true);
              }}
              disabled={items.length >= 10 || demo.disabled}
              aria-describedby={demo["aria-describedby"]}
              data-testid="webhook-add"
            >
              <Plus aria-hidden /> Add webhook
            </Button>
          )}
        </DemoAware>
      }
    >
      {hooks.isPending ? (
        <Skeleton className="h-24" />
      ) : hooks.isError ? (
        isApiError(hooks.error) && hooks.error.status === 403 ? (
          <p className="text-sm text-muted-foreground">{OFF_MESSAGE}</p>
        ) : (
          <ErrorState error={hooks.error} title="Couldn’t load your webhooks" onRetry={() => void hooks.refetch()} />
        )
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No webhooks yet.</p>
      ) : (
        <ul className="grid gap-2" aria-label="Your webhooks">
          {items.map((hook) => (
            <WebhookRow
              key={hook.id}
              hook={hook}
              labels={labels}
              onEdit={() => {
                setEditing(hook);
                setOpen(true);
              }}
            />
          ))}
        </ul>
      )}
      {items.length >= 10 && <p className="text-xs text-muted-foreground">You can have at most 10 webhooks.</p>}
      <WebhookDialog existing={editing} categories={categories} open={open} onOpenChange={setOpen} />
    </SettingsSection>
  );
}

/** Server-wide webhook switches (system.manage). */
export function WebhookServerSettings() {
  const settings = useSettingsGroup("notifications");
  const v = settings.value;
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title="Webhooks on this server"
        description="Server-wide switches for everyone’s webhooks."
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-24" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load notification settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid">
              <SwitchRow
                className="pt-0"
                title="Allow webhooks"
                description="Let people send their notifications to Discord or other services. When off, no webhook sends anything."
                control={(p) => <Switch {...p} checked={v.webhooks_enabled} onCheckedChange={(webhooks_enabled) => settings.setDraft((c) => ({ ...c, webhooks_enabled }))} />}
              />
              <SwitchRow
                className="pb-0"
                title="Allow addresses on your own network"
                description="Also allow http:// addresses and private networks (like 192.168.x.x or 10.x.x.x), for services such as Home Assistant or ntfy running at home. Anyone with a webhook could then make this server send requests to devices on that network. This server’s own addresses stay blocked either way."
                control={(p) => (
                  <Switch {...p} checked={v.allow_private_networks} onCheckedChange={(allow_private_networks) => settings.setDraft((c) => ({ ...c, allow_private_networks }))} />
                )}
              />
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}
