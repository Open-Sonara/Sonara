import type { Webhook, WebhookKind } from "@/lib/api/types";

export interface WebhookForm {
  name: string;
  kind: WebhookKind;
  url: string;
  categories: string[];
}

const DISCORD = /^https:\/\/(?:(?:canary|ptb)\.)?(?:discord|discordapp)\.com\/api\/webhooks\/\d+\/[\w-]+\/?$/i;

/**
 * Checks a webhook form before it's sent. `editing` allows an empty URL (keep the stored one). The server
 * still decides about addresses (public internet, private networks).
 */
export function validateWebhook(form: WebhookForm, editing = false): Record<string, string> {
  const errors: Record<string, string> = {};
  const name = form.name.trim();
  if (!name) errors.name = "Give the webhook a name.";
  else if (name.length > 100) errors.name = "Use at most 100 characters.";
  const url = form.url.trim();
  if (!url) {
    if (!editing) errors.url = "Paste the webhook address.";
  } else if (form.kind === "discord") {
    if (!DISCORD.test(url)) errors.url = "That isn’t a Discord webhook address. It looks like https://discord.com/api/webhooks/…";
  } else {
    let parsed: URL | null = null;
    try {
      parsed = new URL(url);
    } catch {
      parsed = null;
    }
    if (!parsed || (parsed.protocol !== "https:" && parsed.protocol !== "http:")) errors.url = "Enter a full address starting with https://";
  }
  return errors;
}

export type WebhookTone = "ok" | "warning" | "error" | "muted";

/** A plain status line from what the server reports (never guessed). */
export function webhookStatus(w: Pick<Webhook, "enabled" | "failures" | "last_status" | "last_error">): { label: string; tone: WebhookTone } {
  if (!w.enabled && w.failures >= 5) return { label: "Turned off after repeated failures", tone: "error" };
  if (!w.enabled) return { label: "Off", tone: "muted" };
  switch (w.last_status) {
    case "ok":
      return { label: "Working", tone: "ok" };
    case "retrying":
      return { label: "Retrying a delivery", tone: "warning" };
    case "failed":
      return { label: "Last delivery failed", tone: "error" };
    default:
      return { label: "Nothing sent yet", tone: "muted" };
  }
}

/** "All categories" or the chosen labels. */
export function categoriesSummary(categories: string[], labels: Record<string, string>): string {
  if (categories.length === 0) return "All categories";
  return categories.map((c) => labels[c] ?? c).join(", ");
}
