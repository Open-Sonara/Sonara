"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, List, Pencil, Plus, Send, Trash2, Webhook as WebhookIcon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Button } from "@/components/ui/button";
import { DemoAware } from "@/components/demo/demo-reason";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { eventWebhooksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { EventWebhook, HookDelivery } from "@/lib/api/types";
import { eventLabel, groupEvents, outcomeTone } from "@/lib/modules/modules";
import { formatDateTime } from "@/lib/utils/format";
import { SettingsSection } from "./settings-section";

const KEY = ["me", "event-webhooks"] as const;
const EVENTS_KEY = ["me", "event-webhooks", "events"] as const;

export function SigningSecret({ secret, format, testId = "event-webhook-secret" }: { secret: string; format: React.ReactNode; testId?: string }) {
  return (
    <div className="grid gap-2 rounded-xl border bg-muted/40 p-3" data-testid={testId}>
      <p className="text-sm font-medium">Signing secret (shown once)</p>
      <div className="flex min-w-0 items-center gap-2">
        <code className="min-w-0 flex-1 font-mono text-xs break-all">{secret}</code>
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
      <p className="text-xs text-muted-foreground">{format}</p>
    </div>
  );
}

const FORMAT = (
  <>
    Each delivery carries <code className="font-mono">X-Sonara-Event</code>, <code className="font-mono">X-Sonara-Delivery</code>, <code className="font-mono">X-Sonara-Timestamp</code> and{" "}
    <code className="font-mono">X-Sonara-Signature: sha256=&lt;hex&gt;</code>, the HMAC-SHA256 of <code className="font-mono">&lt;timestamp&gt;.&lt;body&gt;</code> with this secret. The body is{" "}
    <code className="font-mono">{"{ id, type, version, ts, user_id, payload }"}</code>.
  </>
);

function EventChoices({ value, onChange, error }: { value: string[]; onChange: (v: string[]) => void; error?: string }) {
  const events = useQuery({ queryKey: EVENTS_KEY, queryFn: eventWebhooksApi.events, staleTime: 5 * 60_000 });
  if (events.isPending) return <Skeleton className="h-32" />;
  const groups = groupEvents(events.data?.items ?? []);
  const toggle = (type: string, on: boolean) => onChange(on ? [...new Set([...value, type])] : value.filter((t) => t !== type));
  return (
    <div className="grid gap-3" data-testid="event-choices">
      {(
        [
          ["Your activity", groups.user],
          ["Library and system", groups.system],
        ] as const
      )
        .filter(([, items]) => items.length > 0)
        .map(([title, items]) => (
          <fieldset key={title} className="grid gap-1.5">
            <legend className="pb-1 text-sm font-medium">{title}</legend>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {items.map((type) => (
                <Label key={type} className="flex items-start gap-2 text-sm font-normal">
                  <Checkbox className="mt-0.5" checked={value.includes(type)} onCheckedChange={(v) => toggle(type, v === true)} />
                  <span className="grid">
                    {eventLabel(type)}
                    <code className="font-mono text-xs text-muted-foreground">{type}</code>
                  </span>
                </Label>
              ))}
            </div>
          </fieldset>
        ))}
      {error && <p className="text-sm text-destructive">{error}</p>}
    </div>
  );
}

function WebhookForm({ existing, onDone }: { existing: EventWebhook | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(existing?.name ?? "");
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState<string[]>(existing?.event_types ?? []);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () =>
      existing
        ? eventWebhooksApi.update(existing.id, { name: name.trim(), event_types: events, ...(url.trim() ? { url: url.trim() } : {}) })
        : eventWebhooksApi.create({ name: name.trim(), url: url.trim(), event_types: events }),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: KEY });
      if (!existing && saved.secret) {
        setSecret(saved.secret);
        return;
      }
      toast.success(existing ? "Event webhook saved." : "Event webhook added.");
      onDone();
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) {
        const next: Record<string, string> = {};
        for (const [k, v] of Object.entries(e.fields)) next[k.split(".")[0] === "body" ? (k.split(".")[1] ?? k) : k.split(".")[0]] = v[0] ?? "Check this field.";
        setErrors(next);
        return;
      }
      setFormError(errorMessage(e, "Couldn’t save the event webhook."));
    },
  });
  if (secret)
    return (
      <>
        <DialogHeader>
          <DialogTitle>Event webhook added</DialogTitle>
          <DialogDescription>Copy the signing secret now; it isn’t shown again.</DialogDescription>
        </DialogHeader>
        <SigningSecret secret={secret} format={FORMAT} />
        <DialogFooter>
          <Button onClick={onDone}>Done</Button>
        </DialogFooter>
      </>
    );
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!name.trim()) found.name = "Give it a name.";
    if (!existing && !url.trim()) found.url = "Enter the address.";
    else if (url.trim() && !/^https:\/\/\S+$/i.test(url.trim())) found.url = "Use an https:// address.";
    if (events.length === 0) found.event_types = "Choose at least one event.";
    setErrors(found);
    setFormError(null);
    if (Object.keys(found).length === 0) save.mutate();
  };
  return (
    <form className="grid gap-4" noValidate onSubmit={submit}>
      <DialogHeader>
        <DialogTitle>{existing ? "Edit event webhook" : "Add an event webhook"}</DialogTitle>
        <DialogDescription>Sonara sends a signed JSON request to this address when the events you pick happen.</DialogDescription>
      </DialogHeader>
      <FormAlert>{formError}</FormAlert>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} placeholder="Home automation" />}
      </FormField>
      <FormField
        label="Address"
        error={errors.url}
        hint={existing ? `Currently ${existing.url_hint}. Leave empty to keep it.` : "An https:// address that accepts JSON POST requests. Addresses on your own network work only when an administrator allows them."}
      >
        {(control) => <Input {...control} type="url" inputMode="url" autoComplete="off" spellCheck={false} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/hooks/sonara" />}
      </FormField>
      <EventChoices value={events} onChange={setEvents} error={errors.event_types} />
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

export function DeliveriesTable({ items, label }: { items: HookDelivery[]; label: string }) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">No deliveries yet.</p>;
  return (
    <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label={label} tabIndex={0}>
      <table className="w-full min-w-[34rem] text-sm">
        <thead className="bg-muted/50 text-left text-xs">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">When</th>
            <th scope="col" className="px-3 py-2 font-medium">Event</th>
            <th scope="col" className="px-3 py-2 font-medium">Status</th>
            <th scope="col" className="px-3 py-2 font-medium">Attempts</th>
            <th scope="col" className="px-3 py-2 font-medium">Answer</th>
          </tr>
        </thead>
        <tbody>
          {items.map((d) => (
            <tr key={d.id} className="border-t align-top">
              <td className="px-3 py-2 whitespace-nowrap">{formatDateTime(d.created_at)}</td>
              <td className="px-3 py-2 font-mono text-xs">{d.event_type}</td>
              <td className="px-3 py-2">
                <ToneBadge tone={outcomeTone(d.status)}>{d.status}</ToneBadge>
              </td>
              <td className="px-3 py-2 tabular-nums">{d.attempts}</td>
              <td className="px-3 py-2 text-xs break-words">
                {[d.response_status ? `HTTP ${d.response_status}` : null, d.duration_ms !== null ? `${d.duration_ms} ms` : null, d.error].filter(Boolean).join(" · ") || "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function WebhookRow({ hook, onEdit }: { hook: EventWebhook; onEdit: () => void }) {
  const queryClient = useQueryClient();
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [showDeliveries, setShowDeliveries] = useState(false);
  const [removing, setRemoving] = useState(false);
  const deliveries = useQuery({ queryKey: [...KEY, hook.id, "deliveries"], queryFn: () => eventWebhooksApi.deliveries(hook.id), enabled: showDeliveries });
  const test = useMutation({
    mutationFn: () => eventWebhooksApi.test(hook.id),
    onSuccess: (r) => {
      setResult(r.ok ? { ok: true, text: `Test sent${r.status ? ` (HTTP ${r.status})` : ""}.` } : { ok: false, text: `The test failed${r.status ? ` (HTTP ${r.status})` : ""}${r.error ? `: ${r.error}` : "."}` });
      void queryClient.invalidateQueries({ queryKey: KEY });
    },
    onError: (e) => setResult({ ok: false, text: errorMessage(e, "The test couldn’t be sent.") }),
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => eventWebhooksApi.update(hook.id, { enabled }),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: KEY });
      toast.success(saved.enabled ? "Turned on; failures were reset." : "Turned off.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the webhook.")),
  });
  return (
    <li className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="event-webhook">
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <WebhookIcon className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="truncate text-sm font-medium">{hook.name}</span>
            {!hook.enabled ? <ToneBadge tone="neutral">Off</ToneBadge> : hook.failures > 0 ? <ToneBadge tone="warning">{hook.failures} failed in a row</ToneBadge> : <ToneBadge tone="good">On</ToneBadge>}
          </div>
          <span className="truncate font-mono text-xs text-muted-foreground" title={hook.url_hint}>
            {hook.url_hint}
          </span>
          <span className="text-xs text-muted-foreground">
            {hook.event_types.length === 1 ? eventLabel(hook.event_types[0]) : `${hook.event_types.length} events`}
            {hook.last_delivery_at ? ` · last ${hook.last_status ?? "delivery"} ${formatDateTime(hook.last_delivery_at)}` : " · nothing sent yet"}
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
        <Button size="sm" variant="ghost" aria-expanded={showDeliveries} onClick={() => setShowDeliveries((v) => !v)}>
          <List aria-hidden /> Deliveries
        </Button>
        <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(true)}>
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      {result && (
        <p role="status" className={result.ok ? "text-sm text-success" : "text-sm text-destructive"} data-testid="event-webhook-test" data-ok={result.ok}>
          {result.text}
        </p>
      )}
      {showDeliveries && (deliveries.isPending ? <Skeleton className="h-20" /> : <DeliveriesTable items={deliveries.data?.items ?? []} label={`Deliveries for ${hook.name}`} />)}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title={`Delete “${hook.name}”?`}
        description="Events stop going to this address."
        confirmLabel="Delete webhook"
        destructive
        onConfirm={async () => {
          try {
            await eventWebhooksApi.remove(hook.id);
            void queryClient.invalidateQueries({ queryKey: KEY });
            toast.success("Event webhook deleted.");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the webhook."));
            throw error;
          }
        }}
      />
    </li>
  );
}

/** Settings → Developer: your own webhooks for Sonara events. */
export function EventWebhooksSection() {
  const hooks = useQuery({ queryKey: KEY, queryFn: eventWebhooksApi.list });
  const [editing, setEditing] = useState<EventWebhook | "new" | null>(null);
  const items = hooks.data?.items ?? [];
  return (
    <div id="event-webhooks" className="scroll-mt-20">
      <SettingsSection
        title="Event webhooks"
        description="Get Sonara events on your own server without writing a module: your plays and playlists, and library or system events your role can see. Up to 10."
      >
        {hooks.isPending ? (
          <Skeleton className="h-24" />
        ) : hooks.isError ? (
          <ErrorState error={hooks.error} title="Couldn’t load your event webhooks" onRetry={() => void hooks.refetch()} />
        ) : (
          <div className="grid gap-3" data-testid="event-webhooks">
            {items.length === 0 ? (
              <p className="text-sm text-muted-foreground">No event webhooks yet.</p>
            ) : (
              <ul className="grid gap-2">
                {items.map((h) => (
                  <WebhookRow key={h.id} hook={h} onEdit={() => setEditing(h)} />
                ))}
              </ul>
            )}
            <div>
              <DemoAware feature="outbound">
                {(demo) => (
                  <Button variant="outline" onClick={() => setEditing("new")} disabled={items.length >= 10 || demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="event-webhook-add">
                    <Plus aria-hidden /> Add an event webhook
                  </Button>
                )}
              </DemoAware>
            </div>
          </div>
        )}
      </SettingsSection>
      <Dialog open={editing !== null} onOpenChange={(o) => !o && setEditing(null)}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="event-webhook-dialog">
          {editing !== null && <WebhookForm key={editing === "new" ? "new" : editing.id} existing={editing === "new" ? null : editing} onDone={() => setEditing(null)} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}
