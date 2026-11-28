import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { OIDC_ERROR_MESSAGES, PASSWORD_STEP, codeError, codeOutcome, loginStep, normalizeCode, oidcErrorMessage, twoFactorChallenge } from "./login-steps";

const err = (status: number, code: string, message: string, details: Record<string, unknown> | null = null) => new ApiError({ status, code, message, details });

describe("login steps", () => {
  it("moves to the code step on a challenge, toggles recovery codes and goes back", () => {
    const challenged = loginStep(PASSWORD_STEP, { type: "challenge", challenge: "abc", methods: ["totp", "recovery"], expiresIn: 300, now: 1_000 });
    expect(challenged).toEqual({ kind: "code", challenge: "abc", methods: ["totp", "recovery"], expiresAt: 301_000, recovery: false });
    const recovery = loginStep(challenged, { type: "toggle-recovery" });
    expect(recovery).toMatchObject({ kind: "code", recovery: true });
    expect(loginStep(recovery, { type: "toggle-recovery" })).toMatchObject({ recovery: false });
    expect(loginStep(recovery, { type: "challenge-ended" })).toEqual(PASSWORD_STEP);
    expect(loginStep(recovery, { type: "back" })).toEqual(PASSWORD_STEP);
    // No recovery method offered: the toggle does nothing; on the password step neither.
    const totpOnly = loginStep(PASSWORD_STEP, { type: "challenge", challenge: "x", methods: ["totp"], expiresIn: 60, now: 0 });
    expect(loginStep(totpOnly, { type: "toggle-recovery" })).toBe(totpOnly);
    expect(loginStep(PASSWORD_STEP, { type: "toggle-recovery" })).toBe(PASSWORD_STEP);
  });

  it("reads the challenge from a two_factor_required answer only", () => {
    expect(twoFactorChallenge(err(401, "two_factor_required", "Enter your code", { challenge: "tok", methods: ["totp", "recovery"], expires_in: 300 }))).toEqual({
      challenge: "tok",
      methods: ["totp", "recovery"],
      expiresIn: 300,
    });
    expect(twoFactorChallenge(err(401, "two_factor_required", "x", { challenge: "tok" }))).toEqual({ challenge: "tok", methods: ["totp"], expiresIn: 300 });
    expect(twoFactorChallenge(err(401, "invalid_credentials", "Wrong password"))).toBeNull();
    expect(twoFactorChallenge(err(401, "two_factor_required", "x", {}))).toBeNull();
    expect(twoFactorChallenge(new Error("boom"))).toBeNull();
  });

  it("tells a wrong code from a challenge that has ended", () => {
    expect(codeOutcome(err(401, "invalid_code", "That code isn't right."))).toBe("retry");
    expect(codeOutcome(err(401, "challenge_expired", "This sign-in has expired. Enter your password again."))).toBe("restart");
    expect(codeOutcome(err(401, "challenge_expired", "Too many wrong codes. Enter your password again."))).toBe("restart");
    expect(codeOutcome(err(429, "rate_limited", "Too many attempts"))).toBe("rate_limited");
  });

  it("normalizes and checks codes", () => {
    expect(normalizeCode("123 456", false)).toBe("123456");
    expect(normalizeCode("12a34567", false)).toBe("123456");
    expect(normalizeCode("  abcd-efgh ", true)).toBe("abcd-efgh");
    expect(codeError("123456", false)).toBeNull();
    expect(codeError("12345", false)).toMatch(/6-digit/);
    expect(codeError("abcd-efgh", true)).toBeNull();
    expect(codeError("ab", true)).toMatch(/recovery/);
  });

  it("explains every documented single sign-on error code", () => {
    for (const code of ["disabled", "expired", "denied", "provider_unreachable", "provider_misconfigured", "token_rejected", "invalid_token", "not_allowed", "no_account", "already_linked", "account_disabled"]) {
      expect(OIDC_ERROR_MESSAGES[code], code).toBeTruthy();
      expect(oidcErrorMessage(code)).toBe(OIDC_ERROR_MESSAGES[code]);
    }
    expect(oidcErrorMessage("something_new")).toMatch(/didn’t work/);
    expect(oidcErrorMessage(null)).toBeNull();
  });
});
