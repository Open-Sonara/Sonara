/**
 * Sonara Vault (Phase 40), W2: changes that Vault protects first (decisions §10, API.md "Protected operations").
 *
 * A purge or a restore may answer `409 protection_pending` while a Vault job backs up what it would change; the web
 * client then sends the same request again for about three minutes (`lib/api/client.ts`, `waitForProtection`). To say
 * "protecting first…" while that happens, {@link runProtected} sends the request once without waiting, and only
 * when it answers `protection_pending` tells the page and sends it again with the client's waiting turned on.
 * `409 protection_blocked` means the operation didn't run: nothing was deleted or overwritten.
 * Not desktop-synced; no `next/*` imports.
 */
import { isApiError } from "@/lib/api/errors";

/** `details.reason` of a refusal (409 `conflict` and others), or null. */
export function errorReason(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const reason = error.details?.reason;
  return typeof reason === "string" && reason ? reason : null;
}

/** A 409 `conflict` with this `details.reason`. */
export function isConflict(error: unknown, reason?: string): boolean {
  if (!isApiError(error) || error.status !== 409 || error.code !== "conflict") return false;
  return reason === undefined || errorReason(error) === reason;
}

export function isProtectionPending(error: unknown): boolean {
  return isApiError(error) && error.status === 409 && error.code === "protection_pending";
}

export function isProtectionBlocked(error: unknown): boolean {
  return isApiError(error) && error.status === 409 && error.code === "protection_blocked";
}

/** The protected operation a 409 `protection_*` answer names (shown on `/vault/operations`), or null. */
export function protectionOperationId(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const id = error.details?.operation_id;
  return typeof id === "string" && id ? id : null;
}

/**
 * Plain words for a refusal caused by protection. `protection_blocked`: the server's message (why the protection
 * couldn't be made) and that nothing changed; `protection_pending` after the client gave up waiting: still
 * protecting, try again later. Null for anything else.
 */
export function protectionText(error: unknown): string | null {
  if (isProtectionBlocked(error)) {
    const message = isApiError(error) && error.message ? error.message.replace(/\s*$/, "") : "";
    const lead = message ? (/[.!?]$/.test(message) ? message : `${message}.`) : "Sonara Vault couldn’t back it up first.";
    return `${lead} Nothing was deleted or changed.`;
  }
  if (isProtectionPending(error)) {
    return "Sonara Vault is still backing up what this changes. Nothing was deleted or changed yet; try again in a few minutes.";
  }
  return null;
}

/**
 * Sends a change that Vault may protect first. `send` is called with `waitForProtection: false`; when that answers
 * `409 protection_pending`, `onProtecting` is called and `send` runs again with `waitForProtection: true` (the client
 * then repeats it until the protection is made, for about three minutes). Other answers are returned or thrown as is.
 */
export async function runProtected<T>(send: (options: { waitForProtection: boolean }) => Promise<T>, onProtecting: () => void): Promise<T> {
  try {
    return await send({ waitForProtection: false });
  } catch (error) {
    if (!isProtectionPending(error)) throw error;
    onProtecting();
    return send({ waitForProtection: true });
  }
}
