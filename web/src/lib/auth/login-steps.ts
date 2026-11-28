import { isApiError } from "@/lib/api/errors";

/**
 * The sign-in flow: password, then (when the account has two-factor sign-in on) a code step bound to a
 * short-lived challenge. A code can be from the authenticator app or a recovery code.
 */
export type LoginStep =
  | { kind: "password" }
  | { kind: "code"; challenge: string; methods: string[]; expiresAt: number; recovery: boolean };

export type LoginEvent =
  | { type: "challenge"; challenge: string; methods: string[]; expiresIn: number; now: number }
  | { type: "toggle-recovery" }
  /** The challenge expired, was used or closed after too many wrong codes: start over. */
  | { type: "challenge-ended" }
  | { type: "back" };

export const PASSWORD_STEP: LoginStep = { kind: "password" };

export function loginStep(state: LoginStep, event: LoginEvent): LoginStep {
  switch (event.type) {
    case "challenge":
      return { kind: "code", challenge: event.challenge, methods: event.methods, expiresAt: event.now + event.expiresIn * 1000, recovery: false };
    case "toggle-recovery":
      return state.kind === "code" && state.methods.includes("recovery") ? { ...state, recovery: !state.recovery } : state;
    case "challenge-ended":
    case "back":
      return PASSWORD_STEP;
  }
}

/** The challenge from a `401 two_factor_required` login answer, or null for any other outcome. */
export function twoFactorChallenge(error: unknown): { challenge: string; methods: string[]; expiresIn: number } | null {
  if (!isApiError(error) || error.code !== "two_factor_required") return null;
  const details = (error.details ?? {}) as { challenge?: unknown; methods?: unknown; expires_in?: unknown };
  if (typeof details.challenge !== "string" || !details.challenge) return null;
  const methods = Array.isArray(details.methods) ? details.methods.filter((m): m is string => typeof m === "string") : ["totp"];
  const expiresIn = typeof details.expires_in === "number" && details.expires_in > 0 ? details.expires_in : 300;
  return { challenge: details.challenge, methods, expiresIn };
}

export type CodeOutcome = "retry" | "restart" | "rate_limited";

/**
 * What a failed code means. The server answers 401 both for a wrong code and for a challenge that is
 * gone (expired, used, or closed after five wrong codes); only the latter asks for the password again.
 */
export function codeOutcome(error: unknown): CodeOutcome {
  if (isApiError(error) && error.code === "rate_limited") return "rate_limited";
  if (isApiError(error) && error.code === "challenge_expired") return "restart";
  return "retry";
}

/** Authenticator codes are six digits (spaces typed by habit are dropped); recovery codes are kept as typed. */
export function normalizeCode(input: string, recovery: boolean): string {
  return recovery ? input.trim() : input.replace(/\D/g, "").slice(0, 6);
}

export function codeError(code: string, recovery: boolean): string | null {
  if (recovery) return code.trim().length >= 6 ? null : "Enter one of your recovery codes.";
  return /^\d{6}$/.test(code) ? null : "Enter the 6-digit code from your authenticator app.";
}

/** `/login?error=<code>` after single sign-on, in plain words. */
export const OIDC_ERROR_MESSAGES: Record<string, string> = {
  disabled: "Single sign-on isn’t turned on for this server.",
  expired: "That sign-in took too long or was started in another browser. Please try again.",
  denied: "The sign-in was cancelled at your identity provider.",
  provider_unreachable: "Sonara couldn’t reach the identity provider. Try again in a moment, or ask your administrator.",
  provider_misconfigured: "Single sign-on isn’t set up correctly. Ask your administrator to check the settings.",
  token_rejected: "The identity provider refused the sign-in. Please try again.",
  invalid_token: "The identity provider’s answer couldn’t be verified, so you weren’t signed in.",
  not_allowed: "Your account at the identity provider isn’t in a group that may use this server.",
  no_account: "There’s no Sonara account for that sign-in. Ask your administrator to create or link one.",
  already_linked: "That identity provider account is already linked to a different Sonara account.",
  account_disabled: "This Sonara account has been disabled. Ask an administrator to re-enable it.",
};

export function oidcErrorMessage(code: string | null | undefined): string | null {
  if (!code) return null;
  return OIDC_ERROR_MESSAGES[code] ?? "Single sign-on didn’t work. Please try again.";
}
