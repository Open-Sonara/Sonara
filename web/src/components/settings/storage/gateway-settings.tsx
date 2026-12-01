"use client";

import { useMutation } from "@tanstack/react-query";
import { KeyRound, Play, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { storageApi } from "@/lib/storage/api";
import { buildGatewayBody, gatewayCheckVerdict, gatewayDirty, gatewayDraft, sonaraOriginIssue, validateGateway, workerSettings, type GatewayDraft } from "@/lib/storage/gateway";
import type { StorageLocation } from "@/lib/storage/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { hasErrors } from "@/lib/utils/validation";
import { probeAudio } from "./direct-check";
import { StorageNotice } from "./storage-parts";

/** Props that keep browsers and password managers away from the secret field. */
const SECRET_INPUT = { autoComplete: "new-password", "data-1p-ignore": true, "data-lpignore": "true", autoCapitalize: "none", autoCorrect: "off", spellCheck: false } as const;
const PLAIN_INPUT = { autoComplete: "off", autoCapitalize: "none", autoCorrect: "off", spellCheck: false } as const;
const REPO_LINK = "https://github.com/Open-Sonara/Sonara/tree/main/deploy/cloud-gateway";

/**
 * The cloud gateway (Phase 34) on an S3 location's Streaming tab: the Worker's address, the shared secret (written,
 * never shown; rotation keeps the previous one accepted until it's retired), a per-user stream limit, and the Worker
 * settings to copy.
 */
export function GatewaySettings({ location, onSaved }: { location: StorageLocation; onSaved: (l: StorageLocation) => void }) {
  const gw = location.gateway ?? null;
  const hasSecret = Boolean(gw?.secret);
  const [draft, setDraft] = useState<GatewayDraft>(() => gatewayDraft(gw));
  const [showErrors, setShowErrors] = useState(false);
  const [removing, setRemoving] = useState(false);
  const errors = validateGateway(draft, { hasSecret });
  const set = <K extends keyof GatewayDraft>(key: K, value: GatewayDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const save = useMutation({
    mutationFn: () => storageApi.updateLocation(location.id, { gateway: buildGatewayBody(draft) }),
    onSuccess: (l) => {
      onSaved(l);
      setDraft(gatewayDraft(l.gateway));
      setShowErrors(false);
      toast.success(draft.secret.trim() && hasSecret ? "New secret saved. The previous one is still accepted until you stop accepting it." : "Cloud gateway saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the cloud gateway.")),
  });
  const retire = useMutation({
    mutationFn: () => storageApi.updateLocation(location.id, { gateway: { url: gw?.url ?? "", retire_previous: true } }),
    onSuccess: (l) => {
      onSaved(l);
      toast.success("The previous secret is no longer accepted.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t retire the previous secret.")),
  });
  const remove = useMutation({
    mutationFn: () => storageApi.updateLocation(location.id, { gateway: null }),
    onSuccess: (l) => {
      onSaved(l);
      setDraft(gatewayDraft(null));
      toast.success("Cloud gateway removed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the cloud gateway.")),
  });
  const [checking, setChecking] = useState(false);
  const [verdict, setVerdict] = useState<{ ok: boolean; text: string } | null>(null);
  const check = async () => {
    setChecking(true);
    setVerdict(null);
    try {
      const { url } = await storageApi.gatewayCheck(location.id);
      const plain = await probeAudio(url);
      const withCors = plain === "ok" ? await probeAudio(url, { crossOrigin: true }) : null;
      setVerdict(gatewayCheckVerdict(plain, withCors));
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t start the check."));
    } finally {
      setChecking(false);
    }
  };
  const origin = typeof window === "undefined" ? "https://music.example.com" : window.location.origin;
  const originIssue = sonaraOriginIssue(origin);
  const snippet = workerSettings(location, origin);
  const inUse = location.streaming_mode === "gateway";
  const shown = showErrors ? errors : {};

  return (
    <section className="grid gap-4" aria-labelledby="gateway-heading" data-testid="gateway-settings">
      <div className="grid gap-1.5">
        <h3 id="gateway-heading" className="text-sm font-semibold">
          Cloud gateway (strict limits)
        </h3>
        <p className="text-sm text-muted-foreground">
          An optional Cloudflare Worker you deploy in front of this bucket. It serves music only to players holding a playback link from Sonara, stops each link at its byte budget, counts repeated and overlapping range requests once, limits how many devices of one account stream at once, and reports exactly what it sent. It reads the bucket through a binding, so the bucket stays private.
        </p>
        <p className="text-sm text-muted-foreground">
          Deploy the Worker from{" "}
          <a href={REPO_LINK} className="underline underline-offset-2" target="_blank" rel="noreferrer">
            deploy/cloud-gateway
          </a>{" "}
          to your Cloudflare account first; its README walks through it. Cloudflare bills its requests and Durable Object use to you, and Sonara can’t see that bill: add them to this provider’s prices if you want them in the estimates.
        </p>
      </div>
      <StorageNotice tone="info" testId="gateway-limits">
        A playback link works for anyone who has it until it expires, within its budget. Sonara can refuse a link more budget, and a new secret stops every link at once. Don’t give the bucket a public address (an r2.dev address or a custom domain on the bucket itself), or files can be fetched around the gateway.
      </StorageNotice>

      <form
        noValidate
        className="grid gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (hasErrors(errors)) {
            setShowErrors(true);
            return;
          }
          save.mutate();
        }}
      >
        <FormField label="Worker address" error={shown.url} hint="The Worker’s https address, such as https://media.example.com or https://sonara-gateway.you.workers.dev.">
          {(c) => <Input {...c} {...PLAIN_INPUT} type="url" className="font-mono" value={draft.url} onChange={(e) => set("url", e.target.value)} placeholder="https://media.example.com" />}
        </FormField>
        <FormField
          label={hasSecret ? "New shared secret" : "Shared secret"}
          optional={hasSecret}
          error={shown.secret}
          hint={
            hasSecret ? (
              <>
                Leave it empty to keep the current secret. A new one replaces it for new playback links; the current one stays accepted until you stop accepting it, so set it on the Worker as <code className="font-mono">GATEWAY_SECRET_PREVIOUS</code> while you switch.
              </>
            ) : (
              <>
                At least 32 characters, no spaces. Make one (for example with <code className="font-mono">openssl rand -base64 48</code>), enter it here and give it to the Worker with <code className="font-mono">npx wrangler secret put GATEWAY_SECRET</code>. Sonara never shows it again.
              </>
            )
          }
        >
          {(c) => <Input {...c} {...SECRET_INPUT} type="password" className="font-mono" value={draft.secret} onChange={(e) => set("secret", e.target.value)} />}
        </FormField>
        <FormField label="Devices streaming at once per account" optional error={shown.maxStreams} hint="Through the gateway. Empty for no limit here.">
          {(c) => <NumberInput {...c} value={draft.maxStreams} onValueChange={(v) => set("maxStreams", Number.isNaN(v) ? null : v)} className="sm:max-w-40" />}
        </FormField>
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="submit" disabled={!gatewayDirty(draft, gw) || save.isPending}>
            {save.isPending ? "Saving…" : gw ? "Save the gateway" : "Set up the gateway"}
          </Button>
        </div>
      </form>

      {gw && (
        <div className="grid gap-2 text-sm" data-testid="gateway-status">
          {gw.secret ? (
            <p>
              Secret <code className="font-mono">{gw.secret.fingerprint}</code>
              {gw.secret.set_at ? `, set ${formatDateTime(gw.secret.set_at)}` : ""}.{" "}
              {gw.secret.last_used_at ? `The Worker last reported to Sonara ${formatRelativeTime(gw.secret.last_used_at)}.` : "The Worker hasn’t reported to Sonara yet."}
            </p>
          ) : (
            <p>No secret is set. Enter the Worker’s secret above.</p>
          )}
          {gw.previous_secret && (
            <div className="grid gap-2 rounded-xl border px-4 py-3" data-testid="gateway-previous">
              <p>
                The previous secret <code className="font-mono">{gw.previous_secret.fingerprint}</code> is still accepted. Once the Worker uses only the new one (remove <code className="font-mono">GATEWAY_SECRET_PREVIOUS</code> from it), stop accepting the previous one.
              </p>
              <Button variant="outline" className="justify-self-start" onClick={() => retire.mutate()} disabled={retire.isPending}>
                <KeyRound aria-hidden /> {retire.isPending ? "Saving…" : "Stop accepting the previous secret"}
              </Button>
            </div>
          )}
          <div className="grid gap-2">
            <h4 className="text-sm font-medium">Check the gateway</h4>
            <p className="text-xs text-muted-foreground">Sonara puts a tiny silent test file in the bucket and this browser loads it through the gateway with a playback link, the way the player would.</p>
            <Button variant="outline" className="justify-self-start" onClick={() => void check()} disabled={checking || !gw.secret} data-testid="gateway-check">
              <Play aria-hidden /> {checking ? "Checking…" : "Check the gateway"}
            </Button>
            {verdict && (
              <StorageNotice tone={verdict.ok ? "info" : "warning"} testId="gateway-check-result">
                {verdict.text}
              </StorageNotice>
            )}
          </div>
          <div className="grid gap-1.5">
            <h4 className="text-sm font-medium">The Worker’s settings</h4>
            <p className="text-xs text-muted-foreground">For its wrangler.toml (start from wrangler.toml.example). The secret isn’t in here: set it with wrangler.</p>
            {originIssue && <p className="text-xs text-muted-foreground">{originIssue}</p>}
            <div className="flex min-w-0 items-start gap-2">
              <pre className="min-w-0 flex-1 overflow-x-auto rounded-md bg-muted px-2 py-1.5 font-mono text-xs whitespace-pre-wrap break-all" data-testid="gateway-worker-settings">
                {snippet}
              </pre>
              <CopyButton value={snippet} label="Copy the Worker settings" />
            </div>
          </div>
          <div>
            <Button variant="outline" className="text-destructive" onClick={() => setRemoving(true)} disabled={inUse || remove.isPending} data-testid="gateway-remove">
              <Trash2 aria-hidden /> Remove the gateway
            </Button>
            {inUse && <p className="mt-1 text-xs text-muted-foreground">Music streams through the gateway now. Choose another way to stream above and save before removing it.</p>}
          </div>
        </div>
      )}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title="Remove the cloud gateway?"
        description="Sonara forgets its address and stops accepting its secrets. The Worker itself keeps running in your Cloudflare account until you delete it there."
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          await remove.mutateAsync();
          setRemoving(false);
        }}
      />
    </section>
  );
}
