import type { SetupStatus, SetupStepKey, User } from "@/lib/api/types";
import { hasPermission } from "./permissions";

/**
 * Pure routing decisions for the gate component. Kept free of React so the
 * rules can be unit-tested exhaustively.
 *
 * - "app":   the signed-in application (home, settings, …)
 * - "setup": the first-run wizard at /setup
 * - "auth":  /login and /register
 */
export type GateArea = "app" | "setup" | "auth";

export type GateDecision =
  | { status: "loading" }
  | { status: "allow" }
  | { status: "redirect"; to: string };

export interface GateInput {
  /** `undefined` while loading. */
  setup: SetupStatus | undefined;
  /** `undefined` while loading, `null` when signed out. */
  user: User | null | undefined;
  /** Current path + search, used to return after signing in. */
  location?: string;
  /** `?next=` value on the auth pages. */
  next?: string | null;
}

const AUTH_PATH_PREFIXES = ["/login", "/register", "/setup"];

/** Only same-origin, non-auth paths are acceptable redirect targets. */
// Control characters (U+0000–U+001F, U+007F) are stripped by URL parsers, so "/\t/evil" would become "//evil".
const CONTROL_CHARACTERS = /[\u0000-\u001f\u007f]/;

/**
 * A same-site path to return to after signing in, or null. Rejects anything that could leave the site:
 * protocol-relative and backslash forms, control characters (which URL parsers drop), absolute URLs and
 * other schemes. The result is rebuilt from the parsed URL (path, query and fragment only).
 */
export function safeNextPath(next: string | null | undefined, origin: string = typeof window !== "undefined" ? window.location.origin : "http://sonara.invalid"): string | null {
  if (!next) return null;
  if (CONTROL_CHARACTERS.test(next) || next.includes("\\")) return null;
  if (!next.startsWith("/") || next.startsWith("//")) return null;
  let url: URL;
  let base: URL;
  try {
    base = new URL(origin);
    url = new URL(next, base);
  } catch {
    return null;
  }
  if (url.origin !== base.origin) return null;
  const path = url.pathname + url.search + url.hash;
  if (AUTH_PATH_PREFIXES.some((prefix) => path === prefix || path.startsWith(`${prefix}?`) || path.startsWith(`${prefix}/`))) {
    return null;
  }
  return path;
}

export function loginPathFor(location: string | undefined): string {
  const next = safeNextPath(location);
  return next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
}

export function decideGate(area: GateArea, input: GateInput): GateDecision {
  const { setup, user } = input;
  if (!setup) return { status: "loading" };

  if (area === "setup") {
    if (setup.completed) {
      if (user === undefined) return { status: "loading" };
      return { status: "redirect", to: user ? "/" : "/login" };
    }
    return { status: "allow" };
  }

  if (!setup.completed) return { status: "redirect", to: "/setup" };
  if (user === undefined) return { status: "loading" };

  if (area === "auth") {
    if (user) return { status: "redirect", to: safeNextPath(input.next) ?? "/" };
    return { status: "allow" };
  }

  // area === "app"
  if (!user) return { status: "redirect", to: loginPathFor(input.location) };
  return { status: "allow" };
}

// ---------------------------------------------------------------------------
// Setup wizard

export const WIZARD_STEPS = ["admin", "library", "audio", "integrations", "background", "complete"] as const;
export type WizardStep = (typeof WIZARD_STEPS)[number];

/**
 * First step that still needs attention. Library roots are optional: when a
 * later step has been saved, an empty library counts as a deliberate skip.
 */
export function firstIncompleteStep(steps: Record<SetupStepKey, boolean>): WizardStep {
  const laterSaved = steps.audio || steps.integrations || steps.background;
  const done: Record<SetupStepKey, boolean> = { ...steps, library: steps.library || laterSaved };
  for (const step of ["admin", "library", "audio", "integrations", "background"] as const) {
    if (!done[step]) return step;
  }
  return "complete";
}

export type SetupView =
  | { view: "loading" }
  | { view: "done" }
  | { view: "login" }
  | { view: "forbidden" }
  | { view: "wizard"; step: WizardStep };

export function resolveSetupView(setup: SetupStatus | undefined, user: User | null | undefined): SetupView {
  if (!setup) return { view: "loading" };
  if (setup.completed) return { view: "done" };
  if (!setup.admin_exists) return { view: "wizard", step: "admin" };
  if (user === undefined) return { view: "loading" };
  if (user === null) return { view: "login" };
  if (!hasPermission(user, "system.manage")) return { view: "forbidden" };
  return { view: "wizard", step: firstIncompleteStep(setup.steps) };
}

/** Steps the user may jump back to from the progress indicator. */
export function isStepReachable(step: WizardStep, current: WizardStep, setup: SetupStatus): boolean {
  if (step === current) return true;
  if (step === "admin") return false; // the administrator can't be re-created
  const target = WIZARD_STEPS.indexOf(step);
  const furthest = WIZARD_STEPS.indexOf(firstIncompleteStep(setup.steps));
  return setup.admin_exists && target <= Math.max(furthest, WIZARD_STEPS.indexOf(current));
}
