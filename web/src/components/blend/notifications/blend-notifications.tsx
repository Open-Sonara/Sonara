"use client";

/**
 * Sonara Blend (Phase 42), W3: "Notifications" in a Blend's "My privacy" (the `MINE` slot): muting this Blend, each kind
 * of notification on or off for it (or as in your Blend preferences), how Blend notifications reach you (at once, or as
 * a daily or weekly digest: `/blends/digest`, for every Blend), and where the general settings are. Nobody else sees
 * these choices. They can be changed while the Blend is archived.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useId } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { blendPageBuilt } from "@/lib/blend/nav";
import { type BlendDigest, type BlendNotificationChoices, DIGEST_LABELS, type DigestFrequency, kindOn, notificationKeys, notificationsApi } from "@/lib/blend/notifications";
import type { BlendDetail } from "@/lib/blend/types";
import { useBlendOptions } from "@/lib/blend/use-blends";
import { Loading, QueryProblem } from "../insights/states";

export function BlendNotifications({ blend }: { blend: BlendDetail }) {
  const client = useQueryClient();
  const options = useBlendOptions();
  const query = useQuery({ queryKey: notificationKeys.mine(blend.id), queryFn: () => notificationsApi.get(blend.id), retry: retryBlends });
  const save = useMutation({
    mutationFn: (body: { muted?: boolean; kinds?: Record<string, boolean | null> }) => notificationsApi.set(blend.id, body),
    onSuccess: (saved: BlendNotificationChoices) => client.setQueryData(notificationKeys.mine(blend.id), saved),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  const labels = new Map((options.data?.notification_kinds ?? []).map((k) => [k.id, k]));
  const general = (
    <p className="text-sm text-muted-foreground">
      How notifications reach you at all (in the app, by email, quiet hours) is in{" "}
      <Link href="/settings/notifications" className="font-medium text-foreground underline underline-offset-4">
        your notification settings
      </Link>
      {blendPageBuilt("settings") ? (
        <>
          . What every Blend tells you by default is in{" "}
          <Link href="/blends/settings" className="font-medium text-foreground underline underline-offset-4">
            your Blend settings
          </Link>
        </>
      ) : null}
      .
    </p>
  );
  return (
    <section aria-labelledby="blend-notifications" className="grid min-w-0 gap-4" data-testid="blend-notifications">
      <div className="grid gap-1">
        <h2 id="blend-notifications" className="text-lg font-semibold tracking-tight">
          Notifications
        </h2>
        <p className="text-sm text-muted-foreground">What you hear about this Blend. Only you see these choices.</p>
      </div>
      {query.isPending ? (
        <Loading label="Loading your notification choices" rows={3} />
      ) : query.isError ? (
        <QueryProblem error={query.error} what="your notification choices" onRetry={() => void query.refetch()} />
      ) : (
        <div className="grid max-w-3xl divide-y rounded-xl border px-4">
          <SwitchRow
            title="Mute this Blend"
            description="No notifications about it at all, whatever is chosen below."
            disabled={save.isPending}
            control={(props) => <Switch {...props} checked={query.data.muted} disabled={save.isPending} onCheckedChange={(muted) => save.mutate({ muted })} data-testid="blend-notifications-mute" />}
          />
          {Object.keys(query.data.kinds).map((kind) => {
            const words = labels.get(kind);
            const own = query.data.kinds[kind];
            return (
              <SwitchRow
                key={kind}
                title={words?.label ?? kind}
                description={
                  <>
                    {words?.description}
                    {own === null || own === undefined ? (
                      <span className="block">As in your Blend settings.</span>
                    ) : (
                      <span className="block">
                        Chosen for this Blend.{" "}
                        <Button type="button" variant="link" className="h-auto p-0 text-xs" onClick={() => save.mutate({ kinds: { [kind]: null } })} disabled={save.isPending}>
                          Use your Blend settings again<span className="sr-only">: {words?.label ?? kind}</span>
                        </Button>
                      </span>
                    )}
                  </>
                }
                disabled={query.data.muted || save.isPending}
                control={(props) => (
                  <Switch {...props} checked={kindOn(query.data, kind)} disabled={query.data.muted || save.isPending} onCheckedChange={(on) => save.mutate({ kinds: { [kind]: on } })} />
                )}
              />
            );
          })}
        </div>
      )}
      <Digest />
      {general}
    </section>
  );
}

/** How Blend notifications reach you, for every Blend (`/blends/digest`). */
function Digest() {
  const client = useQueryClient();
  const id = useId();
  const query = useQuery({ queryKey: notificationKeys.digest, queryFn: notificationsApi.digest, retry: retryBlends });
  const save = useMutation({
    mutationFn: (frequency: DigestFrequency | null) => notificationsApi.setDigest(frequency),
    onSuccess: (saved: BlendDigest) => client.setQueryData(notificationKeys.digest, saved),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  if (query.isPending) return null;
  if (query.isError) return <QueryProblem error={query.error} what="how Blend notifications reach you" onRetry={() => void query.refetch()} />;
  const d = query.data;
  const value = d.chosen ?? "default";
  return (
    <fieldset className="grid max-w-3xl gap-2 rounded-xl border p-4" data-testid="blend-digest" disabled={!d.available || save.isPending}>
      <legend className="px-1 text-sm font-medium">How Blend notifications reach you</legend>
      <p className="text-xs text-muted-foreground">For all your Blends. Invitations, messages, endings, problems and being handed a Blend always come at once.</p>
      {!d.available ? (
        <p className="text-sm">This server sends every notification at once.</p>
      ) : (
        <RadioGroup value={value} onValueChange={(v) => save.mutate(v === "default" ? null : (v as DigestFrequency))} className="grid gap-2">
          {[
            { value: "default", label: `As the server sets it (${DIGEST_LABELS[d.server_default].label.toLowerCase()})`, description: "Follows the server if it changes." },
            ...(Object.keys(DIGEST_LABELS) as DigestFrequency[]).map((f) => ({ value: f, ...DIGEST_LABELS[f] })),
          ].map((o) => (
            <div key={o.value} className="flex items-start gap-3">
              <RadioGroupItem value={o.value} id={`${id}-${o.value}`} aria-describedby={`${id}-${o.value}-d`} className="mt-0.5" />
              <div className="grid gap-0.5">
                <Label htmlFor={`${id}-${o.value}`} className="text-sm">
                  {o.label}
                </Label>
                <p id={`${id}-${o.value}-d`} className="text-xs text-muted-foreground">
                  {o.description}
                </p>
              </div>
            </div>
          ))}
        </RadioGroup>
      )}
      {d.muted && <p className="text-sm">You turned off all Blend notifications in your notification settings, so none come either way.</p>}
    </fieldset>
  );
}
